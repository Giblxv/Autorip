import json
import io
import os
import socket
import sys
import time
import threading
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
import numpy as np
from autorip.paths import file_sha256, write_archive_marker
from autorip.paths import ProcessLock
from autorip.prt import PrtWriter

from autorip import server as server_module
from conftest import wait_for_job


def _source_signature(path):
    return list(server_module._signature(path))


def test_bind_host_preserva_loopback_por_padrao(monkeypatch):
    monkeypatch.delenv("AUTORIP_BIND_HOST", raising=False)
    monkeypatch.delenv("AUTORIP_ALLOWED_HOSTS", raising=False)
    assert server_module._bind_host() == "127.0.0.1"
    assert server_module._allowed_hosts("127.0.0.1") == {"127.0.0.1", "localhost"}


@pytest.mark.parametrize('path', ['/', '/api/state', '/planner.js', '/looney.css', '/brand-mark.png'])
def test_csp_limita_blob_as_imagens_sem_liberar_scripts(panel, path):
    status, _, headers = request(panel, path)
    assert status == 200
    directives = {parts[0]: parts[1:] for rule in headers['Content-Security-Policy'].split(';')
                  if (parts := rule.split())}
    assert set(directives['img-src']) == {"'self'", 'data:', 'blob:'}
    assert directives['default-src'] == ["'self'"]
    assert directives['object-src'] == ["'none'"]
    assert directives['frame-ancestors'] == ["'none'"]
    assert 'blob:' not in directives['script-src']
    assert 'data:' not in directives['script-src']
    assert "'unsafe-eval'" not in directives['script-src']


def test_bind_host_lan_exige_lista_de_hosts(monkeypatch):
    monkeypatch.setenv("AUTORIP_BIND_HOST", "0.0.0.0")
    monkeypatch.setenv("AUTORIP_ALLOWED_HOSTS", "192.168.1.50, autorip.local")
    assert server_module._bind_host() == "0.0.0.0"
    assert server_module._allowed_hosts("0.0.0.0") == {"192.168.1.50", "autorip.local"}


def test_main_headless_nao_abre_navegador(monkeypatch):
    called = []
    monkeypatch.setattr(server_module, "run_direct", lambda: called.append(True))
    monkeypatch.setattr(sys, "argv", ["AutoRIP.exe", "--headless"])
    monkeypatch.delenv("AUTORIP_NOBROWSER", raising=False)

    server_module.main()

    assert called == [True]


def test_main_direct_inicia_worker_nativo(monkeypatch):
    called = []
    monkeypatch.setattr(server_module, "run_direct", lambda: called.append(True))
    monkeypatch.setattr(sys, "argv", ["AutoRIP.exe", "--direct"])
    server_module.main()
    assert called == [True]


def test_shutdown_server_acorda_monitor_antes_de_parar_servidor(monkeypatch):
    stop_event = threading.Event()
    calls = []

    class Server:
        def shutdown(self):
            calls.append("shutdown")

    monkeypatch.setattr(server_module, "SERVER_STOP_EVENT", stop_event)
    monkeypatch.setattr(server_module, "HTTP_SERVER", Server())

    server_module.shutdown_server()

    assert stop_event.is_set()
    assert calls == ["shutdown"]


def test_servidor_principal_nao_aguarda_threads_http_no_encerramento():
    assert server_module.AutoRIPHTTPServer.daemon_threads is True
    assert server_module.AutoRIPHTTPServer.block_on_close is False


def test_limite_de_workers_rejeita_excesso_e_libera_vaga(monkeypatch):
    monkeypatch.setattr(server_module, "MAX_HTTP_WORKERS", 1)
    entered, release = threading.Event(), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            if self.path == "/slow":
                entered.set()
                assert release.wait(10)
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    http = server_module.AutoRIPHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    address = http.server_address

    def send(path):
        # Windows runners can pause briefly while starting/stopping socket workers.
        client = socket.create_connection(address, timeout=5)
        client.settimeout(5)
        client.sendall(f"GET {path} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode("ascii"))
        return client

    first = None
    try:
        first = send("/slow")
        assert entered.wait(5)
        with send("/busy") as overloaded:
            rejected = b""
            while True:
                chunk = overloaded.recv(4096)
                if not chunk:
                    break
                rejected += chunk
        assert rejected.startswith(b"HTTP/1.1 503 Service Unavailable")
        assert b"Retry-After: 1\r\n" in rejected

        release.set()
        response = b""
        while True:
            chunk = first.recv(4096)
            if not chunk:
                break
            response += chunk
        assert response.startswith(b"HTTP/1.1 200")

        # EOF can reach the client before process_request_thread executes its
        # finally block. Wait for the actual slot release before testing reuse.
        assert http._worker_slots.acquire(timeout=5), "a vaga HTTP não foi liberada"
        http._worker_slots.release()

        with send("/after") as next_request:
            response = b""
            while True:
                chunk = next_request.recv(4096)
                if not chunk:
                    break
                response += chunk
        assert response.startswith(b"HTTP/1.1 200")
    finally:
        release.set()
        if first is not None:
            first.close()
        http.shutdown()
        http.server_close()
        thread.join(timeout=5)


def test_shutdown_interrompe_polling_das_integracoes(monkeypatch):
    worker = object.__new__(server_module.App)
    worker._integration_stop_event = threading.Event()
    worker._integration_state_lock = threading.Lock()
    worker._integration_shutdown_requested_at = None
    worker._integration_stopped_at = None
    worker._integration_thread = None
    worker.settings_lock = threading.RLock()
    worker.s = SimpleNamespace(offline_mode=False, poll_seconds=60)
    worker.home = "test-home"
    worker.log = lambda _message: None
    started = threading.Event()
    calls = []

    def flush(*_args, **_kwargs):
        calls.append("flush")
        started.set()
        return 0

    monkeypatch.setattr(server_module.integrations, "outbox_flush", flush)
    monkeypatch.setattr(server_module.integrations, "pull_trello",
                        lambda *_args, **_kwargs: calls.append("trello"))
    thread = threading.Thread(target=worker._trello_loop)
    worker._integration_thread = thread
    thread.start()
    assert started.wait(2)
    worker._request_integration_shutdown()
    thread.join(2)
    assert not thread.is_alive()
    assert calls == ["flush", "trello"]
    status = worker._integration_status()
    assert status["running"] is False
    assert status["shutdown_requested"] is True
    assert status["shutdown_complete"] is True
    assert status["shutdown_latency_ms"] >= 0


def test_loop_das_integracoes_parado_nao_faz_novo_polling(monkeypatch):
    worker = object.__new__(server_module.App)
    worker._integration_stop_event = threading.Event()
    worker.settings_lock = threading.RLock()
    worker.s = SimpleNamespace(offline_mode=False, poll_seconds=60)
    worker.home = "test-home"
    worker.log = lambda _message: None
    calls = []
    monkeypatch.setattr(server_module.integrations, "outbox_flush",
                        lambda *_args, **_kwargs: calls.append("flush"))
    monkeypatch.setattr(server_module.integrations, "pull_trello",
                        lambda *_args, **_kwargs: calls.append("trello"))
    worker._integration_stop_event.set()
    worker._trello_loop()
    assert calls == []


def test_main_exe_por_padrao_abre_janela_nativa(monkeypatch):
    from autorip import native_window
    called = []
    monkeypatch.setattr(native_window, "run_native", lambda **_: called.append("nativa") or True)
    monkeypatch.setattr(server_module, "run_direct", lambda: called.append("direto"))
    monkeypatch.setattr(sys, "argv", ["AutoRIP.exe"])
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    server_module.main()
    assert called == ["nativa"]


def test_main_exe_sem_webview2_volta_para_janela_simples(monkeypatch):
    from autorip import native_window
    called = []
    monkeypatch.setattr(native_window, "run_native", lambda **_: called.append("nativa") or False)
    monkeypatch.setattr(server_module, "run_direct", lambda: called.append("direto"))
    monkeypatch.setattr(sys, "argv", ["AutoRIP.exe"])
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    server_module.main()
    assert called == ["nativa", "direto"]


@pytest.fixture
def panel(app, monkeypatch):
    monkeypatch.setattr(server_module, "APP", app)
    http = ThreadingHTTPServer(("127.0.0.1", 0), server_module.H)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{http.server_address[1]}"
    try:
        yield base
    finally:
        http.shutdown()
        http.server_close()
        thread.join(timeout=2)


def request(base, path, method="GET", data=None, headers=None):
    request_headers = dict(headers or {})
    if data is not None:
        request_headers.setdefault("Content-Type", "application/json")
    req = Request(base + path, data=data, method=method, headers=request_headers)
    try:
        with urlopen(req, timeout=10) as response:
            return response.status, response.read(), response.headers
    except HTTPError as error:
        return error.code, error.read(), error.headers


@pytest.mark.parametrize("error", [BrokenPipeError, ConnectionResetError, ConnectionAbortedError])
def test_post_desconexao_do_cliente_nao_vaza_excecao(error):
    metrics = server_module.ServerMetrics()
    original_metrics = server_module.SERVER_METRICS
    server_module.SERVER_METRICS = metrics
    handler = object.__new__(server_module.H)
    handler.headers = {"Content-Length": "0"}
    handler.rfile = io.BytesIO()
    handler.close_connection = False
    handler._do_post = lambda: (_ for _ in ()).throw(error())
    original = handler.rfile

    try:
        handler.do_POST()
    finally:
        server_module.SERVER_METRICS = original_metrics

    assert handler.close_connection is True
    assert handler.rfile is original
    snapshot = metrics.snapshot()
    assert snapshot["client_disconnects"] == 1
    assert snapshot["started"] == snapshot["completed"] == 1


@pytest.mark.parametrize("value", ["١", "２", "²", "１２３"])
def test_content_length_rejeita_digitos_unicode(value):
    assert not server_module._is_ascii_decimal(value)
    assert server_module._is_ascii_decimal("123")

    metrics = server_module.ServerMetrics()
    original_metrics = server_module.SERVER_METRICS
    server_module.SERVER_METRICS = metrics
    handler = object.__new__(server_module.H)
    handler.headers = {"Content-Length": value}
    handler.rfile = io.BytesIO()
    with pytest.raises(ValueError, match="Content-Length"):
        handler._json()
    handler.close_connection = False
    handler._do_post = lambda: handler.rfile.remaining
    original = handler.rfile

    try:
        remaining = handler.do_POST()
    finally:
        server_module.SERVER_METRICS = original_metrics

    assert remaining == 0
    assert handler.rfile is original
    snapshot = metrics.snapshot()
    assert snapshot["started"] == snapshot["completed"] == 1


def test_post_content_length_decimal_excessivo_nao_interrompe_handler():
    metrics = server_module.ServerMetrics()
    original_metrics = server_module.SERVER_METRICS
    server_module.SERVER_METRICS = metrics
    handler = object.__new__(server_module.H)
    handler.headers = {"Content-Length": "9" * 5000}
    handler.rfile = io.BytesIO()
    handler.close_connection = False
    handler._do_post = lambda: handler.rfile.remaining
    original = handler.rfile

    try:
        remaining = handler.do_POST()
    finally:
        server_module.SERVER_METRICS = original_metrics

    assert remaining == server_module.MAX_DRAIN_BYTES + 1
    assert handler.rfile is original
    snapshot = metrics.snapshot()
    assert snapshot["started"] == snapshot["completed"] == 1


def test_corpo_http_expira_mesmo_com_bytes_lentos_e_restaura_timeout(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(server_module.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(server_module, "REQUEST_BODY_GRACE_SECONDS", 2.0)
    monkeypatch.setattr(server_module, "REQUEST_BODY_MIN_RATE_BYTES_PER_SECOND", 1_000_000)

    class Connection:
        timeout = 180.0
        def gettimeout(self):
            return self.timeout
        def settimeout(self, value):
            self.timeout = value

    connection = Connection()

    class TrickleReader:
        def read(self, size):
            raise AssertionError("o leitor precisa consumir fragmentos sem reiniciar o prazo")
        def read1(self, size):
            clock[0] += 0.75
            if 0.75 > connection.gettimeout():
                raise socket.timeout("prazo expirado")
            return b"x"

    body = server_module._RequestBody(TrickleReader(), 3, connection)
    with pytest.raises(socket.timeout):
        body.read(3)

    assert body.remaining == 1
    assert body.incomplete is True
    assert body.premature_eof is False
    assert body.timed_out is True
    assert connection.gettimeout() == 180.0


def test_corpo_http_nao_consume_bytes_alem_do_limite_solicitado():
    class OverreadingReader:
        def __init__(self):
            self.calls = 0

        def read(self, _size):
            self.calls += 1
            return b"abcde" if self.calls == 1 else b""

    body = server_module._RequestBody(OverreadingReader(), 5)

    assert body.read(3) == b"abc"
    assert body.remaining == 2
    assert body.read(2) == b"de"
    assert body.remaining == 0
    assert body.read(1) == b""


def test_corpo_http_read_zero_nao_consume_nem_conclui_corpo():
    class UnexpectedReader:
        def read(self, _size):
            raise AssertionError("read(0) não deve consultar o stream subjacente")

    body = server_module._RequestBody(UnexpectedReader(), 5)

    assert body.read(0) == b""
    assert body.remaining == 5
    assert body.incomplete is False
    assert body.premature_eof is False


def test_corpo_http_read_zero_preserva_bytes_pendentes():
    class OverreadingReader:
        def read(self, _size):
            return b"abcdef"

    body = server_module._RequestBody(OverreadingReader(), 6)
    assert body.read(4) == b"abcd"
    assert body.remaining == 2

    assert body.read(0) == b""
    assert body.remaining == 2
    assert body.read() == b"ef"
    assert body.remaining == 0


def test_corpo_http_marca_eof_antes_do_content_length():
    body = server_module._RequestBody(io.BytesIO(b"abc"), 5)

    assert body.read() == b"abc"
    assert body.remaining == 2
    assert body.incomplete is True
    assert body.premature_eof is True
    assert body.timed_out is False


def test_drenagem_de_corpo_incompleto_exige_fechar_conexao():
    body = server_module._RequestBody(io.BytesIO(b"abc"), 5)

    assert body.drain(server_module.MAX_DRAIN_BYTES) is False
    assert body.remaining == 2
    assert body.incomplete is True


def test_post_conta_corpo_incompleto_uma_vez():
    metrics = server_module.ServerMetrics()
    original_metrics = server_module.SERVER_METRICS
    server_module.SERVER_METRICS = metrics
    handler = object.__new__(server_module.H)
    handler.headers = {"Content-Length": "5"}
    handler.rfile = io.BytesIO(b"abc")
    handler.close_connection = False
    handler._do_post = lambda: handler.rfile.read()
    original = handler.rfile

    try:
        assert handler.do_POST() == b"abc"
    finally:
        server_module.SERVER_METRICS = original_metrics

    assert handler.rfile is original
    snapshot = metrics.snapshot()
    assert snapshot["incomplete_bodies"] == 1
    assert snapshot["premature_eof_bodies"] == 1
    assert snapshot["body_timeouts"] == 0
    assert snapshot["started"] == snapshot["completed"] == 1


def test_post_classifica_timeout_de_corpo_sem_confundir_com_eof(monkeypatch):
    metrics = server_module.ServerMetrics()
    original_metrics = server_module.SERVER_METRICS
    server_module.SERVER_METRICS = metrics
    monkeypatch.setattr(server_module, "REQUEST_BODY_GRACE_SECONDS", 0.0)
    monkeypatch.setattr(server_module, "REQUEST_BODY_MIN_RATE_BYTES_PER_SECOND", 1)
    handler = object.__new__(server_module.H)
    handler.headers = {"Content-Length": "5"}
    handler.rfile = io.BytesIO(b"")
    handler.close_connection = False

    class TimeoutReader:
        def read(self, _size):
            raise AssertionError("o leitor deveria usar read1")

        def read1(self, _size):
            raise socket.timeout("prazo expirado")

    handler.rfile = TimeoutReader()
    handler._do_post = lambda: handler.rfile.read()
    original = handler.rfile

    try:
        handler.do_POST()
    finally:
        server_module.SERVER_METRICS = original_metrics

    assert handler.close_connection is True
    assert handler.rfile is original
    snapshot = metrics.snapshot()
    assert snapshot["incomplete_bodies"] == 1
    assert snapshot["premature_eof_bodies"] == 0
    assert snapshot["body_timeouts"] == 1
    assert snapshot["started"] == snapshot["completed"] == 1


def test_cabecalhos_http_expiram_por_prazo_total_mesmo_com_bytes_lentos(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(server_module.time, "monotonic", lambda: clock[0])

    class Connection:
        timeout = 180.0
        def gettimeout(self):
            return self.timeout
        def settimeout(self, value):
            self.timeout = value

    class TrickleReader:
        def read(self, size):
            assert size == 1
            clock[0] += 0.75
            return b"x"

    connection = Connection()
    reader = server_module._DeadlineHeaderReader(
        TrickleReader(), connection, clock[0] + 2.0)
    with pytest.raises(socket.timeout, match="cabeçalhos"):
        reader.readline()
    assert connection.gettimeout() == 180.0


def test_linha_inicial_http_expira_por_prazo_total_mesmo_com_bytes_lentos(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(server_module.time, "monotonic", lambda: clock[0])

    class Connection:
        timeout = 180.0
        def gettimeout(self):
            return self.timeout
        def settimeout(self, value):
            self.timeout = value

    connection = Connection()

    class TrickleReader:
        def read(self, _size):
            clock[0] += 0.75
            if 0.75 > connection.gettimeout():
                raise socket.timeout("prazo expirado")
            return b"G"

    metrics = server_module.ServerMetrics()
    original_metrics = server_module.SERVER_METRICS
    server_module.SERVER_METRICS = metrics
    handler = object.__new__(server_module.H)
    handler.rfile = TrickleReader()
    handler.connection = connection
    handler.close_connection = False
    try:
        handler.handle_one_request()
    finally:
        server_module.SERVER_METRICS = original_metrics

    assert handler.close_connection is True
    assert connection.gettimeout() == 180.0
    snapshot = metrics.snapshot()
    assert snapshot["header_timeouts"] == 1


def test_metricas_contam_timeouts_de_cabecalho_sem_payload():
    metrics = server_module.ServerMetrics()
    metrics.header_timeout()
    snapshot = metrics.snapshot()
    assert snapshot["header_timeouts"] == 1
    assert snapshot["incomplete_bodies"] == 0
    assert snapshot["premature_eof_bodies"] == 0
    assert snapshot["body_timeouts"] == 0
    assert "paths" not in snapshot and "payloads" not in snapshot


@pytest.mark.parametrize(
    "headers",
    [
        b"Content-Length: 0\r\nContent-Length: 0\r\n",
        b"Content-Length: 0\r\nTransfer-Encoding: chunked\r\n",
    ],
)
def test_post_rejeita_framing_ambiguo_e_fecha_conexao(panel, headers):
    porta = int(panel.rsplit(":", 1)[1])
    request_bytes = b"POST /api/state HTTP/1.1\r\nHost: localhost:%d\r\n%s\r\n" % (porta, headers)
    with socket.create_connection(("127.0.0.1", porta), timeout=5) as client:
        client.sendall(request_bytes)
        response = bytearray()
        while True:
            chunk = client.recv(4096)
            if not chunk:
                break
            response.extend(chunk)
    assert response.startswith(b"HTTP/1.0 400")
    assert b"duplicado" in response.lower() or b"transfer-encoding" in response.lower()


def test_limite_agregado_de_cabecalhos_rejeita_bloco_grande():
    headers = Message()
    for _ in range(server_module.MAX_REQUEST_HEADER_FIELDS + 1):
        headers.add_header("X-Test", "x")
    with pytest.raises(ValueError, match="cabeçalhos"):
        server_module._validate_request_headers(headers)
    headers = [("X-Test", "x" * (server_module.MAX_REQUEST_HEADER_BYTES + 1))]
    with pytest.raises(ValueError, match="cabeçalhos"):
        server_module._validate_request_headers(dict(headers))


def test_requisicao_real_com_cabecalhos_excessivos_recebe_431_e_fecha(panel):
    porta = int(panel.rsplit(":", 1)[1])
    value = b"x" * (server_module.MAX_REQUEST_HEADER_BYTES // 2)
    request_bytes = (b"GET /api/state HTTP/1.1\r\nHost: localhost:%d\r\n" % porta
                     + b"X-One: " + value + b"\r\nX-Two: " + value + b"\r\n\r\n")
    with socket.create_connection(("127.0.0.1", porta), timeout=5) as client:
        client.sendall(request_bytes)
        response = bytearray()
        while True:
            chunk = client.recv(4096)
            if not chunk:
                break
            response.extend(chunk)
    assert response.startswith(b"HTTP/1.0 431")
    assert "cabeçalhos".encode() in response.lower()


def test_painel_rejeita_host_remoto_e_porta_incorreta(panel):
    porta = int(panel.rsplit(":", 1)[1])
    for host in (f"evil.example:{porta}", f"127.0.0.1:{porta + 1}",
                 f"127.0.0.1:{porta}@evil.example"):
        status, body, _ = request(panel, "/api/state", headers={"Host": host})
        assert status == 403
        assert json.loads(body)["error"] == "host local não autorizado"
        status, _, _ = request(panel, "/api/login", "POST",
                               json.dumps({"password": "qualquer"}).encode(),
                               headers={"Host": host})
        assert status == 403

    status, _, _ = request(panel, "/api/state",
                           headers={"Host": f"localhost:{porta}"})
    assert status == 200


def _track_outbox_reads(monkeypatch, home):
    from autorip import integrations
    original = integrations.outbox_load
    target = os.path.normcase(os.path.abspath(home))
    calls = []

    def tracked(home):
        # Workers de outros aplicativos de teste podem terminar em paralelo.
        if os.path.normcase(os.path.abspath(home)) == target:
            calls.append(home)
        return original(home)

    monkeypatch.setattr(integrations, 'outbox_load', tracked)
    return calls


def test_pending_count_reuses_decode_and_detects_file_changes(panel, app, monkeypatch, tmp_path):
    from autorip import integrations
    calls = _track_outbox_reads(monkeypatch, app.home)
    other_home = tmp_path / 'other-app'
    integrations._atomic_json(integrations._outbox_path(other_home), [{}])
    assert integrations.outbox_load(other_home) == [{}]
    app.tokens.add('counter-test-token')
    headers = {'X-Token': 'counter-test-token'}
    path = integrations._outbox_path(app.home)
    integrations._atomic_json(path, [{}, {}])
    for _ in range(3):
        status, body, _ = request(panel, '/api/state', headers=headers)
        assert status == 200 and json.loads(body)['pending'] == 2
    assert len(calls) == 1
    integrations._atomic_json(path, [{}])
    assert json.loads(request(panel, '/api/state', headers=headers)[1])['pending'] == 1
    assert len(calls) == 2
    with open(path, 'w', encoding='utf-8') as target:
        target.write('{broken')
    assert json.loads(request(panel, '/api/state', headers=headers)[1])['pending'] == -1
    with open(path, encoding='utf-8') as target:
        assert target.read() == '{broken'


def test_anonymous_state_never_loads_notification_payload(panel, app, monkeypatch, tmp_path):
    from autorip import integrations
    calls = _track_outbox_reads(monkeypatch, app.home)
    other_home = tmp_path / 'other-app'
    integrations._atomic_json(integrations._outbox_path(other_home), [{}])
    assert integrations.outbox_load(other_home) == [{}]
    status, body, _ = request(panel, '/api/state')
    assert status == 200 and json.loads(body)['locked']
    assert 'pending' not in json.loads(body) and calls == []


def test_configuracoes_nao_revelam_segredos_e_resposta_tem_headers(panel, app):
    app.s.trello_token = "TOKEN-QUE-NAO-PODE-SAIR"
    app.tokens.add("sessao-teste")
    status, body, headers = request(panel, "/api/settings", headers={"X-Token": "sessao-teste"})
    result = json.loads(body)
    assert status == 200
    assert result["trello_token"] == ""
    assert result["_secret_configured"]["trello_token"] is True
    assert b"TOKEN-QUE-NAO-PODE-SAIR" not in body
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]


def test_qr_mobile_exige_login(panel, app):
    status, body, _ = request(panel, "/api/mobile/qr")
    assert status == 401
    assert json.loads(body)["error"] == "login"


def test_varios_telefones_nao_revogam_sessoes_anteriores_e_troca_de_senha_revoga_todas(panel, app, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setattr(app,"check_pass",lambda value:value=="senha-boa")
    def login(_):
        status,body,_=request(panel,"/api/login","POST",b'{"password":"senha-boa"}')
        assert status==200
        return json.loads(body)["token"]
    # Muito acima do teto anterior de 16; quantidade não vira configuração fixa.
    with ThreadPoolExecutor(max_workers=4) as pool:
        tokens=list(pool.map(login,range(80)))
    assert len(set(tokens))==80 and len(app.tokens)==80
    def authenticated(token):
        status,body,_=request(panel,"/api/state",headers={"X-Token":token})
        return status==200 and not json.loads(body).get("locked")
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(pool.map(authenticated,tokens))
    app.set_pass("outra-senha-segura")
    assert not app.tokens
    assert not authenticated(tokens[0]) and not authenticated(tokens[-1])


def test_ativar_celular_exige_login_e_origem_local(panel, app):
    payload = json.dumps({"enabled": True, "host": "192.168.1.20"}).encode()
    assert request(panel, "/api/mobile/access")[0] == 401
    assert request(panel, "/api/mobile/access", "POST", payload)[0] == 401
    app.tokens.add("sessao")
    assert request(panel, "/api/mobile/access", "POST", payload,
                   {"X-Token": "sessao", "Origin": "https://evil.example"})[0] == 403
    assert app.mobile_access is None and not app.s.mobile_enabled


def test_ativacao_listener_celular_autenticacao_qr_e_desativacao_pelo_proprio_listener(panel, app, monkeypatch):
    from http.client import HTTPConnection
    # A interface simulada usa outro loopback, mantendo um segundo listener HTTP real.
    app.tokens.add("sessao")
    auth = {"X-Token": "sessao"}
    request(panel, "/api/mobile/access", headers=auth)
    access = app.mobile_access
    access.discover = lambda: [{"address": "192.168.1.20", "interface": "Wi-Fi"}]
    access.server_factory = lambda address, handler: ThreadingHTTPServer(("127.0.0.2", address[1]), handler)
    port = int(panel.rsplit(":", 1)[1])
    url = f"http://192.168.1.20:{port}/"
    monkeypatch.delenv("AUTORIP_PUBLIC_HOST", raising=False)
    monkeypatch.setattr(server_module, "HTTP_SERVER", access.primary)
    try:
        status, body, _ = request(panel, "/api/mobile/access", "POST",
                                  json.dumps({"enabled": True, "host": "192.168.1.20"}).encode(), auth)
        assert status == 200 and json.loads(body)["url"] == url
        assert app.s.mobile_enabled and not server_module._can_close_idle_browser(app)
        status, body, _ = request(panel, "/api/mobile/qr", headers=auth)
        assert status == 200 and json.loads(body)["url"] == url
        assert "sessao" not in body.decode() and "<svg" in json.loads(body)["svg"]
        conn = HTTPConnection("127.0.0.2", port, timeout=5)
        conn.request("GET", "/api/state", headers={"Host": f"192.168.1.20:{port}"})
        response = conn.getresponse()
        assert response.status == 200 and json.loads(response.read())["locked"]
        conn.close()
        conn = HTTPConnection("127.0.0.2", port, timeout=5)
        conn.request("POST", "/api/mobile/access", json.dumps({"enabled": False}),
                     {**auth, "Host": f"192.168.1.20:{port}", "Origin": url.rstrip("/"), "Content-Type": "application/json"})
        response = conn.getresponse()
        assert response.status == 200 and not json.loads(response.read())["enabled"]
        conn.close()
        assert access.server is None and not app.s.mobile_enabled
        assert request(panel, "/api/state", headers=auth)[0] == 200
    finally:
        access.close()


def test_falha_ao_salvar_ativacao_fecha_listener_e_preserva_configuracao(panel, app, monkeypatch):
    from test_mobile_access import FakeServer
    app.tokens.add("sessao")
    auth = {"X-Token": "sessao"}
    request(panel, "/api/mobile/access", headers=auth)
    access, created = app.mobile_access, []
    access.discover = lambda: [{"address": "192.168.1.20"}]
    def factory(*args):
        server = FakeServer(*args); created.append(server); return server
    access.server_factory = factory
    def fail(*args):
        raise OSError("sem espaço para salvar")
    monkeypatch.setattr(app, "apply_settings", fail)
    status, _, _ = request(panel, "/api/mobile/access", "POST",
                           json.dumps({"enabled": True, "host": "192.168.1.20"}).encode(), auth)
    assert status == 500 and created[0].closed
    assert access.url() is None and not app.s.mobile_enabled


@pytest.mark.parametrize("path", ["/api/state", "/api/prints", "/api/hot-files"])
def test_polling_etag_sem_corpo_e_autenticacao_antes_de_304(panel, app, path):
    app.tokens.add("sessao")
    auth = {"X-Token": "sessao"}
    status, body, headers = request(panel, path, headers=auth)
    assert status == 200 and body
    tag = headers["ETag"]
    status, body, headers = request(panel, path, headers={**auth, "If-None-Match": tag})
    assert status == 304 and body == b""
    assert headers.get("Content-Length") is None
    assert headers["ETag"] == tag and headers["Cache-Control"] == "no-store"
    assert headers["Vary"] == "X-Token"
    status, body, headers = request(panel, path, headers={"If-None-Match": tag})
    assert status == (200 if path == "/api/state" else 401)
    assert headers.get("ETag") is None
    if path == "/api/state":
        assert json.loads(body)["locked"] is True


def test_polling_etag_muda_quando_fila_muda(panel, app):
    app.tokens.add("sessao")
    auth = {"X-Token": "sessao"}
    _, _, headers = request(panel, "/api/state", headers=auth)
    tag = headers["ETag"]
    with app.lock:
        app.jobs.append({"id": "novo", "name": "nova-arte.png", "status": "fila"})
    status, body, headers = request(panel, "/api/state", headers={**auth, "If-None-Match": tag})
    assert status == 200 and headers["ETag"] != tag
    assert json.loads(body)["jobs"][-1]["id"] == "novo"


def test_contas_ia_salvas_ocultas_sem_teto_e_alteracoes_atomicas(panel, app):
    app.tokens.add("sessao")
    auth = {"X-Token": "sessao"}
    accounts = [{"provider": "gemini", "key": f"segredo-{index}"} for index in range(137)]
    status, body, _ = request(panel, "/api/settings", "POST", json.dumps({"ai_accounts": accounts}).encode(), auth)
    assert status == 200
    data = json.loads(body)
    assert len(data["ai_accounts"]) == 137 and "segredo-" not in body.decode()
    assert {"manus", "gemini", "deepseek"} <= {row["id"] for row in data["_ai_catalog"]}
    saved_keys = [row["key"] for row in app.s.ai_accounts]
    status, body, _ = request(panel, "/api/settings", "POST", json.dumps({"ai_accounts": data["ai_accounts"]}).encode(), auth)
    assert status == 200 and [row["key"] for row in app.s.ai_accounts] == saved_keys
    bad = json.loads(body)["ai_accounts"]
    bad[0]["provider"] = "deepseek"
    status, _, _ = request(panel, "/api/settings", "POST", json.dumps({"ai_accounts": bad}).encode(), auth)
    assert status == 400 and app.s.ai_accounts[0]["provider"] == "gemini"
    status, body, _ = request(panel, "/api/state", headers=auth)
    assert json.loads(body)["ai_providers"] == [{"id": "gemini", "name": "Gemini / Google", "keys": 137}]
    assert "segredo-" not in body.decode()
    assert len(json.loads(Path(app.home,"autorip.json").read_text(encoding="utf-8"))["ai_accounts"]) == 137


def test_qr_mobile_contem_apenas_url_local_e_svg(panel, app, monkeypatch):
    port = int(panel.rsplit(":", 1)[1])
    monkeypatch.setenv("AUTORIP_BIND_HOST", "192.168.1.50")
    monkeypatch.delenv("AUTORIP_PUBLIC_HOST", raising=False)
    monkeypatch.setenv("AUTORIP_ALLOWED_HOSTS", "127.0.0.1,localhost,192.168.1.50")
    monkeypatch.setattr(server_module, "HTTP_SERVER", SimpleNamespace(server_address=("192.168.1.50", port)))
    app.tokens.add("TOKEN-NAO-INCLUIR-NO-QR")

    status, body, headers = request(panel, "/api/mobile/qr", headers={"X-Token": "TOKEN-NAO-INCLUIR-NO-QR"})
    result = json.loads(body)

    assert status == 200
    assert result["url"] == f"http://192.168.1.50:{port}/"
    assert result["svg"].lstrip().startswith("<?xml") or "<svg" in result["svg"]
    assert "TOKEN-NAO-INCLUIR-NO-QR" not in body.decode()
    assert headers["Cache-Control"] == "no-store"


def test_qr_mobile_nao_divulga_loopback_ou_ip_publico(panel, app, monkeypatch):
    port = int(panel.rsplit(":", 1)[1])
    monkeypatch.setenv("AUTORIP_BIND_HOST", "127.0.0.1")
    monkeypatch.setenv("AUTORIP_PUBLIC_HOST", "8.8.8.8")
    monkeypatch.setattr(server_module, "HTTP_SERVER", SimpleNamespace(server_address=("127.0.0.1", port)))
    app.tokens.add("sessao")
    status, body, _ = request(panel, "/api/mobile/qr", headers={"X-Token": "sessao"})
    assert status == 409
    assert "IPv4 do computador" in json.loads(body)["error"]


def test_qr_mobile_wildcard_exige_host_na_allowlist(monkeypatch):
    monkeypatch.setenv("AUTORIP_BIND_HOST", "0.0.0.0")
    monkeypatch.setenv("AUTORIP_PUBLIC_HOST", "192.168.1.50")
    monkeypatch.setenv("AUTORIP_ALLOWED_HOSTS", "127.0.0.1,192.168.1.50")
    monkeypatch.setattr(server_module, "HTTP_SERVER", SimpleNamespace(server_address=("0.0.0.0", 8765)))
    assert server_module._mobile_connection_url() == "http://192.168.1.50:8765/"

    monkeypatch.setenv("AUTORIP_ALLOWED_HOSTS", "127.0.0.1")
    assert server_module._mobile_connection_url() is None


def test_painel_serve_apenas_pngs_qr_permitidos(panel):
    for path in ("/mobile-android-qr.png", "/mobile-ios-guide-qr.png"):
        status, body, headers = request(panel, path)
        assert status == 200
        assert body.startswith(b"\x89PNG\r\n\x1a\n")
        assert headers.get_content_type() == "image/png"
    status, _, _ = request(panel, "/../../README.md")
    assert status == 404


def test_ativos_visuais_publicos_nao_abrem_acesso_a_outros_arquivos(panel):
    for path, mime in (("/looney.css", "text/css"), ("/brand-mark.png", "image/png")):
        status, body, headers = request(panel, path)
        assert status == 200
        assert body
        assert headers.get_content_type() == mime
        assert headers["X-Content-Type-Options"] == "nosniff"
    for path in ("/autorip.ico", "/server.py", "/ui/../server.py", "/ui/looney.css"):
        assert request(panel, path)[0] == 404


def test_endpoint_logo_nao_serve_caminho_arbitrario(panel, app, tmp_path):
    secret = tmp_path / "nao-publicar.png"
    secret.write_bytes(b"conteudo local")
    app.s.brand_logo = str(secret)
    status, body, _ = request(panel, "/api/brand-logo")
    assert status == 404 and b"conteudo local" not in body


def test_endpoint_logo_nao_carrega_arquivo_maior_que_o_orcamento(panel, app, monkeypatch):
    brand = Path(app.home) / "brand"
    brand.mkdir()
    (brand / "logo.png").write_bytes(b"12345")
    monkeypatch.setattr(server_module, "MAX_BRAND_LOGO_BYTES", 4)

    status, body, _ = request(panel, "/api/brand-logo")

    assert status == 404 and b"12345" not in body


def test_leitura_de_asset_fecha_arquivo_mesmo_com_falha(monkeypatch, tmp_path):
    opened = []

    class TrackingFile:
        def __init__(self, payload, fail=False):
            self.payload = payload
            self.fail = fail
            self.closed = False

        def __enter__(self):
            opened.append(self)
            return self

        def __exit__(self, exc_type, exc, tb):
            self.closed = True

        def read(self):
            if self.fail:
                raise OSError("falha de leitura")
            return self.payload

    successful = TrackingFile(b"asset")
    monkeypatch.setattr(server_module, "open", lambda *_args, **_kwargs: successful,
                        raising=False)
    assert server_module._read_binary_file(str(tmp_path / "asset.bin")) == b"asset"
    assert successful.closed is True

    failed = TrackingFile(b"", fail=True)
    monkeypatch.setattr(server_module, "open", lambda *_args, **_kwargs: failed,
                        raising=False)
    with pytest.raises(OSError, match="falha de leitura"):
        server_module._read_binary_file(str(tmp_path / "asset.bin"))
    assert failed.closed is True


def test_metricas_de_asset_distinguem_cache_falha_e_tamanho(monkeypatch, tmp_path):
    metrics = server_module.ServerMetrics()
    monkeypatch.setattr(server_module, "SERVER_METRICS", metrics)
    monkeypatch.setattr(server_module, "_ui_asset_cache", {})
    monkeypatch.setattr(server_module, "res_path", lambda *parts: str(tmp_path.joinpath(*parts)))
    (tmp_path / "ui").mkdir()
    (tmp_path / "ui" / "brand-mark.png").write_bytes(b"ok")

    assert server_module._ui_asset("/brand-mark.png")[0] == b"ok"
    assert server_module._ui_asset("/brand-mark.png")[0] == b"ok"
    (tmp_path / "ui" / "mobile-android-qr.png").write_bytes(b"x" * (256 * 1024 + 1))
    assert server_module._ui_asset("/mobile-android-qr.png") is False
    assert server_module._ui_asset("/mobile-ios-guide-qr.png") is False

    assert metrics.snapshot()["assets"] == {
        "requests": 4,
        "cache_hits": 1,
        "coalesced": 0,
        "read_failures": 1,
        "size_rejections": 1,
    }


def test_endpoint_thumb_nao_serve_symlink_externo(panel, app, tmp_path):
    outside = tmp_path / "segredo.jpg"
    outside.write_bytes(b"segredo")
    thumbs = os.path.join(app.home, "thumbs", "by_name")
    os.makedirs(thumbs, exist_ok=True)
    link = os.path.join(thumbs, "falso.jpg")
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlink indisponível neste sistema")
    app.tokens.add("token-thumb")
    status, body, _ = request(panel, "/api/thumb?name=falso",
                              headers={"X-Token": "token-thumb"})
    assert status == 404 and b"segredo" not in body


def test_journal_recupera_entrada_ripada_sem_duplicar(panel, app, sample_png):
    source = os.path.join(app.processing_folder, "recuperar.png")
    os.makedirs(app.processing_folder, exist_ok=True)
    with open(sample_png, "rb") as origin, open(source, "wb") as target:
        target.write(origin.read())
    output = os.path.join(app.s.output_folder, "recuperar.PRT")
    writer = PrtWriter(output, 300, 300, 1, 8)
    writer.write_block([np.zeros((1, 8), dtype=np.uint8)] * 12)
    writer.close()
    info = {"width_cm": 1.0, "height_cm": 1.0, "dpi_x": 300, "dpi_y": 300,
            "n_rows": 1, "n_dots": 8, "has_alpha": True}
    write_archive_marker(source, {"phase": "success", "target": "done", "output": "recuperar.PRT",
                                  "output_dir": app.s.output_folder, "output_sha256": file_sha256(output),
                                  "job_id": "recuperacao", "info": info,
                                  "metadata_written": False, "outbox_handled": False,
                                  "source_signature": _source_signature(source)})
    app.apply_settings({"auto_mode": False, "poll_seconds": 0.25})

    deadline = time.monotonic() + 10
    archived = os.path.join(app.s.done_folder, "recuperar.png")
    while time.monotonic() < deadline and not os.path.exists(archived):
        time.sleep(0.05)

    assert os.path.isfile(archived)
    assert not os.path.exists(source)
    assert len([name for name in os.listdir(app.s.output_folder) if name.endswith(".PRT")]) == 1


def test_journal_recupera_upload_manual_pendente(app, sample_png):
    folder = os.path.join(app.inbox, "interrompido")
    os.makedirs(folder)
    source = os.path.join(folder, "manual.png")
    with open(sample_png, "rb") as origin, open(source, "wb") as target:
        target.write(origin.read())
    output = os.path.join(app.s.output_folder, "manual.PRT")
    writer = PrtWriter(output, 300, 300, 1, 8)
    writer.write_block([np.zeros((1, 8), dtype=np.uint8)] * 12)
    writer.close()
    info = {"width_cm": 1.0, "height_cm": 1.0, "dpi_x": 300, "dpi_y": 300,
            "n_rows": 1, "n_dots": 8, "has_alpha": True}
    write_archive_marker(source, {"phase": "success", "target": "done", "output": "manual.PRT",
                                  "output_dir": app.s.output_folder, "output_sha256": file_sha256(output),
                                  "job_id": "manual", "info": info,
                                  "metadata_written": False, "outbox_handled": False,
                                  "source_signature": _source_signature(source)})

    deadline = time.monotonic() + 10
    archived = os.path.join(app.s.done_folder, "manual.png")
    # O arquivo chega ao destino antes da limpeza da pasta no watcher.
    while time.monotonic() < deadline and (
            not os.path.isfile(archived) or os.path.exists(folder)):
        time.sleep(0.05)

    assert os.path.isfile(archived)
    assert not os.path.exists(folder)
    assert app.auto is False


def test_limpeza_de_upload_manual_re_tenta_lock_temporario(app, monkeypatch):
    folder = os.path.join(app.inbox, "retry-cleanup")
    os.makedirs(folder)
    original_rmdir = os.rmdir
    attempts = {"count": 0}

    def flaky_rmdir(path):
        if path == os.path.realpath(folder) and attempts["count"] < 2:
            attempts["count"] += 1
            raise PermissionError("arquivo ainda sendo liberado")
        return original_rmdir(path)

    monkeypatch.setattr(server_module.os, "rmdir", flaky_rmdir)
    app._cleanup_manual_folder(os.path.join(folder, "arte.png"))
    assert attempts["count"] == 2
    assert not os.path.exists(folder)


def test_journal_recria_sidecar_e_outbox_apos_crash_de_publicacao(app, sample_png):
    from autorip import integrations

    folder = os.path.join(app.inbox, "crash-apos-publish")
    os.makedirs(folder)
    source = os.path.join(folder, "arte.png")
    with open(sample_png, "rb") as origin, open(source, "wb") as target:
        target.write(origin.read())
    output = os.path.join(app.s.output_folder, "arte.PRT")
    writer = PrtWriter(output, 300, 300, 1, 8)
    writer.write_block([np.zeros((1, 8), dtype=np.uint8)] * 12)
    writer.close()
    app.s.webhook_url = "https://example.test/hook"
    info = {"width_cm": 2.5, "height_cm": 1.5, "dpi_x": 300, "dpi_y": 300,
            "n_rows": 10, "n_dots": 20, "has_alpha": True}
    write_archive_marker(source, {
        "phase": "processing", "target": "done", "output": "arte.PRT",
        "output_dir": app.s.output_folder, "output_sha256": file_sha256(output),
        "job_id": "crash-job-1", "name": "arte.png", "info": info,
        "metadata_written": False, "outbox_handled": False,
        "source_signature": _source_signature(source),
    })

    assert app._recover_marked_source(source, app.s) is True
    assert os.path.isfile(os.path.join(app.s.done_folder, "arte.png"))
    with open(output + ".meta.json", encoding="utf-8") as metadata_file:
        assert json.load(metadata_file)["width_cm"] == 2.5
    outbox = integrations.outbox_load(app.home)
    assert len(outbox) == 1
    assert outbox[0]["job_id"] == "crash-job-1"
    assert outbox[0]["job"]["out"] == output


def test_journal_error_nao_associa_prt_homonimo_sem_hash(app, sample_png):
    source = os.path.join(app.processing_folder, "homonimo.png")
    os.makedirs(app.processing_folder, exist_ok=True)
    with open(sample_png, "rb") as origin, open(source, "wb") as target:
        target.write(origin.read())
    output = os.path.join(app.s.output_folder, "homonimo.PRT")
    writer = PrtWriter(output, 300, 300, 1, 8)
    writer.write_block([np.zeros((1, 8), dtype=np.uint8)] * 12)
    writer.close()
    write_archive_marker(source, {"phase": "error", "target": "error", "output": "homonimo.PRT",
                                  "output_dir": app.s.output_folder, "job_id": "falhou",
                                  "source_signature": _source_signature(source)})

    assert app._recover_marked_source(source, app.s) is True
    assert os.path.isfile(os.path.join(app.s.error_folder, "homonimo.png"))
    assert not os.path.exists(os.path.join(app.s.done_folder, "homonimo.png"))


def test_journal_processing_sem_hash_nao_associa_prt_homonimo(app, sample_png):
    source = os.path.join(app.processing_folder, "pendente.png")
    os.makedirs(app.processing_folder, exist_ok=True)
    with open(sample_png, "rb") as origin, open(source, "wb") as target:
        target.write(origin.read())
    output = os.path.join(app.s.output_folder, "pendente.PRT")
    writer = PrtWriter(output, 300, 300, 1, 8)
    writer.write_block([np.zeros((1, 8), dtype=np.uint8)] * 12)
    writer.close()
    write_archive_marker(source, {"phase": "processing", "target": "done", "output": "pendente.PRT",
                                  "output_dir": app.s.output_folder, "job_id": "interrompido",
                                  "source_signature": _source_signature(source)})

    assert app._recover_marked_source(source, app.s) is False
    assert os.path.isfile(source)
    assert os.path.isfile(output)
    assert not os.path.exists(os.path.join(app.s.done_folder, "pendente.png"))


def test_journal_nao_se_aplica_a_arquivo_substituido_no_mesmo_caminho(app, sample_png):
    source = os.path.join(app.processing_folder, "substituido.png")
    os.makedirs(app.processing_folder, exist_ok=True)
    with open(sample_png, "rb") as origin, open(source, "wb") as target:
        target.write(origin.read())
    original_signature = _source_signature(source)
    output = os.path.join(app.s.output_folder, "substituido.PRT")
    writer = PrtWriter(output, 300, 300, 1, 8)
    writer.write_block([np.zeros((1, 8), dtype=np.uint8)] * 12)
    writer.close()
    with open(source, "ab") as changed:
        changed.write(b"changed")
    write_archive_marker(source, {"phase": "success", "target": "done", "output": "substituido.PRT",
                                  "output_dir": app.s.output_folder, "output_sha256": file_sha256(output),
                                  "source_signature": original_signature})

    assert app._recover_marked_source(source, app.s) is True
    assert os.path.isfile(os.path.join(app.s.error_folder, "substituido.png"))
    assert not os.path.exists(os.path.join(app.s.done_folder, "substituido.png"))


def test_journal_success_sem_prt_do_hash_exato_vai_para_revisao(app, sample_png):
    source = os.path.join(app.processing_folder, "hash-ausente.png")
    os.makedirs(app.processing_folder, exist_ok=True)
    with open(sample_png, "rb") as origin, open(source, "wb") as target:
        target.write(origin.read())
    output = os.path.join(app.s.output_folder, "hash-ausente.PRT")
    writer = PrtWriter(output, 300, 300, 1, 8)
    writer.write_block([np.zeros((1, 8), dtype=np.uint8)] * 12)
    writer.close()
    write_archive_marker(source, {"phase": "success", "target": "done", "output": "hash-ausente.PRT",
                                  "output_dir": app.s.output_folder, "output_sha256": "f" * 64,
                                  "source_signature": _source_signature(source), "job_id": "hash-ausente",
                                  "info": {"width_cm": 1.0, "height_cm": 1.0}})

    assert app._recover_marked_source(source, app.s) is True
    assert os.path.isfile(os.path.join(app.s.error_folder, "hash-ausente.png"))
    assert not os.path.exists(os.path.join(app.s.done_folder, "hash-ausente.png"))
    assert os.path.isfile(output)


def test_lock_de_output_antigo_e_liberado_apos_job_ativo(app, tmp_path):
    old_output = app.s.output_folder
    old_lock = ProcessLock(os.path.join(old_output, ".autorip.output.lock")).acquire()
    app._output_locks.append(old_lock)
    app._active_output_key = app._output_lock_key(old_output)
    new_output = str(tmp_path / "novo-output")

    app.apply_settings({"output_folder": new_output})
    assert old_lock._file is not None
    assert len(app._output_locks) == 2

    app._finish_output_use()
    assert old_lock._file is None
    assert len(app._output_locks) == 1
    assert app._output_locks[0]._file is not None


def test_recovery_retry_sidecar_nao_fica_bloqueado_no_mesmo_processo(app, sample_png, monkeypatch):
    source = os.path.join(app.processing_folder, "retry-sidecar.png")
    os.makedirs(app.processing_folder, exist_ok=True)
    with open(sample_png, "rb") as origin, open(source, "wb") as target:
        target.write(origin.read())
    output = os.path.join(app.s.output_folder, "retry-sidecar.PRT")
    writer = PrtWriter(output, 300, 300, 1, 8)
    writer.write_block([np.zeros((1, 8), dtype=np.uint8)] * 12)
    writer.close()
    info = {"width_cm": 2.0, "height_cm": 1.0, "dpi_x": 300, "dpi_y": 300,
            "n_rows": 1, "n_dots": 8, "has_alpha": True}
    write_archive_marker(source, {"phase": "processing", "target": "done", "output": "retry-sidecar.PRT",
                                  "output_dir": app.s.output_folder, "output_sha256": file_sha256(output),
                                  "job_id": "retry-sidecar-job", "name": "retry-sidecar.png", "info": info,
                                  "metadata_written": False, "outbox_handled": False,
                                  "source_signature": _source_signature(source)})
    app.s.poll_seconds = 0.25
    original = app._write_output_metadata
    attempts = {"count": 0}

    def fail_once(path, metadata, *extra):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise OSError("temporary sidecar failure")
        return original(path, metadata, *extra)

    monkeypatch.setattr(app, "_write_output_metadata", fail_once)
    archived = os.path.join(app.s.done_folder, "retry-sidecar.png")
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not os.path.isfile(archived):
        time.sleep(0.05)

    assert os.path.isfile(archived)
    assert attempts["count"] >= 2
    assert os.path.isfile(output + ".meta.json")
    assert len([name for name in os.listdir(app.s.output_folder) if name.endswith(".PRT")]) == 1


def test_hot_folder_retry_sidecar_apos_enqueue_no_mesmo_processo(app, sample_png, monkeypatch):
    import shutil

    alias = os.path.join(os.path.dirname(app.s.hot_folder), "hot-folder-alias")
    try:
        os.symlink(app.s.hot_folder, alias, target_is_directory=True)
    except OSError:
        pytest.skip("symlink indisponível neste ambiente")
    app.apply_settings({"hot_folder": alias})
    assert app.s.hot_folder == os.path.realpath(alias)
    app.s.poll_seconds = 0.25
    app.auto = True
    source = os.path.join(app.s.hot_folder, "hot-retry.png")
    os.makedirs(app.s.hot_folder, exist_ok=True)
    shutil.copyfile(sample_png, source)
    original = app._write_output_metadata
    attempts = {"count": 0}

    def fail_once(path, metadata, *extra):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise OSError("temporary sidecar failure after publish")
        return original(path, metadata, *extra)

    monkeypatch.setattr(app, "_write_output_metadata", fail_once)
    archived = os.path.join(app.s.done_folder, "hot-retry.png")
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not os.path.isfile(archived):
        time.sleep(0.05)

    assert os.path.isfile(archived)
    assert attempts["count"] >= 2
    assert os.path.isfile(os.path.join(app.s.output_folder, "hot-retry.PRT.meta.json"))
    assert len([name for name in os.listdir(app.s.output_folder) if name.endswith(".PRT")]) == 1


def test_alias_de_caminho_nao_duplica_job_nem_recupera_journal_ativo(sample_png, monkeypatch):
    import queue

    # Sem threads: força a disputa enqueue/recovery sem depender do scheduler.
    app = server_module.App.__new__(server_module.App)
    app.lock = threading.RLock()
    app.settings_lock = threading.RLock()
    app.s = server_module.Settings()
    app.q = queue.Queue()
    app.queued_sources = set()
    app._admission_reservations = set()
    app.source_jobs = {}
    app.job_controls = {}
    app.jobs = []
    source = str(sample_png)
    alias = os.path.join(os.path.dirname(source), ".", os.path.basename(source))
    if os.name == "nt":
        alias = alias.swapcase()
    job = app.enqueue(source)
    assert app.enqueue(alias) is job
    assert app.q.qsize() == 1 and len(app.jobs) == 1

    def journal_proibido(_source):
        pytest.fail("Recovery tocou no journal de um trabalho ainda na fila")

    monkeypatch.setattr(server_module, "read_archive_marker", journal_proibido)
    assert app._recover_marked_source(alias, None) is True
    assert job["status"] == "fila"
    app._release_source(alias)
    assert not app.queued_sources and not app.source_jobs and not app.job_controls


def test_hot_folder_em_lote_nao_duplica_rip_nem_perde_metadados(app, sample_png):
    import shutil

    names = [f"lote-{i:02}" for i in range(4)]
    for name in names:
        shutil.copyfile(sample_png, os.path.join(app.s.hot_folder, name + ".png"))
    app.s.poll_seconds = .25
    app.auto = True
    deadline = time.monotonic() + 20
    # A arte chega em concluídos um instante antes de o trabalho virar "pronto"
    # (o status só muda ao liberar a fonte): espere pelas duas coisas.
    def terminou():
        return (all(os.path.isfile(os.path.join(app.s.done_folder, name + ".png")) for name in names)
                and len(app.jobs) == 4 and all(job["status"] == "pronto" for job in app.jobs))

    while time.monotonic() < deadline and not terminou():
        time.sleep(.05)
    assert all(os.path.isfile(os.path.join(app.s.done_folder, name + ".png")) for name in names)
    assert len(app.jobs) == 4 and all(job["status"] == "pronto" for job in app.jobs)
    assert sorted(name for name in os.listdir(app.s.output_folder) if name.endswith(".PRT")) == [name + ".PRT" for name in names]
    assert all(os.path.isfile(os.path.join(app.s.output_folder, name + ".PRT.meta.json")) for name in names)


def test_troca_de_senha_revoga_sessoes_anteriores(panel, app):
    origin = {"Origin": panel, "Sec-Fetch-Site": "same-origin"}
    first = json.dumps({"new": "senha-inicial-123"}).encode()
    status, body, _ = request(panel, "/api/setpass", "POST", first, origin)
    assert status == 200
    old_token = json.loads(body)["token"]
    assert old_token

    status, body, _ = request(panel, "/api/setpass", "POST",
        json.dumps({"password": "senha-inicial-123", "new": "nova-senha-456"}).encode(),
        {**origin, "X-Token": old_token})
    assert status == 200
    new_token = json.loads(body)["token"]
    assert new_token != old_token

    status, _, _ = request(panel, "/api/settings", headers={"X-Token": old_token})
    assert status == 401
    status, _, _ = request(panel, "/api/settings", headers={"X-Token": new_token})
    assert status == 200

    status, _, _ = request(panel, "/api/login", "POST",
        json.dumps({"password": "senha-inicial-123"}).encode(), origin)
    assert status == 401


def test_post_cross_site_e_operacoes_sem_sessao_sao_bloqueados(panel, app):
    body = json.dumps({"on": False}).encode()
    status, _, _ = request(panel, "/api/auto", "POST", body, {
        "Origin": "http://evil.example", "Sec-Fetch-Site": "cross-site", "X-Token": "sessao-teste"})
    assert status == 403
    origin = {"Origin": panel, "Sec-Fetch-Site": "same-origin"}
    status, _, _ = request(panel, "/api/auto", "POST", body, origin)
    assert status == 401
    app.tokens.add("sessao-teste")
    status, response, _ = request(panel, "/api/auto", "POST", body,
                                  {**origin, "X-Token": "sessao-teste"})
    assert status == 200 and json.loads(response)["auto"] is False


def test_upload_rejeita_sessao_ausente_ou_invalida(panel, app, sample_png, monkeypatch):
    raw = sample_png.read_bytes()
    called = []

    def forbidden(*args, **kwargs):
        called.append(True)
        pytest.fail("Upload sem sessão não pode chegar ao disco nem a fila")

    monkeypatch.setattr(app, "receive_upload", forbidden)
    for headers in (
        {"Content-Type": "application/octet-stream"},
        {"Content-Type": "application/octet-stream", "X-Token": "invalido"},
    ):
        status, body, _ = request(panel, "/api/upload?name=nao-autorizado.png",
                                  "POST", raw, headers)
        assert status == 401
        assert json.loads(body)["error"] == "login"
    assert called == []


@pytest.mark.parametrize(
    "body",
    [
        b'{"new":"senha-invalida","new":"senha-valida-123"}',
        b'{"new":"senha-valida-123","extra":{"mode":1,"mode":2}}',
    ],
)
def test_json_de_comando_rejeita_chaves_duplicadas_sem_aplicar_mudancas(panel, app, body):
    status, response, _ = request(
        panel,
        "/api/setpass",
        "POST",
        body,
        {"Origin": panel, "Sec-Fetch-Site": "same-origin"},
    )

    assert status == 400
    assert "duplicada" in json.loads(response)["error"].lower()
    assert not app.has_pass()


@pytest.mark.parametrize(("array_depth", "expected_status"), [(63, 200), (64, 400)])
def test_json_de_comando_limita_aninhamento_antes_de_processar(panel, app, array_depth, expected_status):
    nested = b"[" * array_depth + b"0" + b"]" * array_depth
    body = b'{"new":"senha-segura-123","extra":' + nested + b',"text":"[[{}]]"}'
    status, response, _ = request(
        panel,
        "/api/setpass",
        "POST",
        body,
        {"Origin": panel, "Sec-Fetch-Site": "same-origin"},
    )

    assert status == expected_status
    if expected_status == 400:
        assert "profundidade máxima" in json.loads(response)["error"]
        assert not app.has_pass()
    else:
        assert app.has_pass()


def test_primeiro_acesso_exige_senha_forte_e_upload_validado(panel, app, sample_png, monkeypatch):
    origin = {"Origin": panel, "Sec-Fetch-Site": "same-origin"}
    weak = json.dumps({"new": "1234"}).encode()
    status, _, _ = request(panel, "/api/setpass", "POST", weak, origin)
    assert status == 400 and not app.has_pass()
    too_long = json.dumps({"new": "x" * 129}).encode()
    status, _, _ = request(panel, "/api/setpass", "POST", too_long, origin)
    assert status == 400 and not app.has_pass()

    strong = json.dumps({"new": "senha-de-teste-123"}).encode()
    status, body, _ = request(panel, "/api/setpass", "POST", strong, origin)
    token = json.loads(body)["token"]
    assert status == 200 and app.has_pass()
    long_password = json.dumps({"password": "x" * 129}).encode()
    status, _, _ = request(panel, "/api/login", "POST", long_password, origin)
    assert status == 400

    raw = sample_png.read_bytes()
    headers = {**origin, "Content-Type": "application/octet-stream", "X-Token": token}
    status, body, _ = request(panel, "/api/upload?name=%3Cscript%3E.png&width=3", "POST", raw, headers)
    assert status == 202
    identifier = json.loads(body)["id"]
    job = next(job for job in app.jobs if job["id"] == identifier)
    wait_for_job(job)
    assert job["status"] == "pronto"
    assert job["name"] == "_script_.png"

    status, _, _ = request(panel, "/api/settings", headers={"X-Token": token})
    assert status == 200
    status, _, _ = request(panel, "/api/upload?name=evil.png", "POST", raw,
                           {"Origin": "http://evil.example", "Sec-Fetch-Site": "cross-site"})
    assert status == 403


def test_hot_folder_lista_e_enfileira_arquivo_manual(panel, app, sample_png):
    name = "arte-hot-folder.png"
    target = os.path.join(app.s.hot_folder, name)
    with open(target, "wb") as output:
        output.write(sample_png.read_bytes())
    headers = {"X-Token": "sessao-hot"}
    app.tokens.add("sessao-hot")
    status, body, _ = request(panel, "/api/hot-files", headers=headers)
    files = json.loads(body)
    assert status == 200 and files[0]["name"] == name
    status, body, _ = request(panel, "/api/hot-files/enqueue", "POST",
                              json.dumps({"name": name, "width": "3"}).encode(), headers)
    assert status == 202
    job = next(item for item in app.jobs if item["id"] == json.loads(body)["id"])
    wait_for_job(job)
    assert job["status"] == "pronto"


def test_worker_sobrevive_a_arte_removida_antes_do_processamento(app, sample_png, tmp_path):
    from conftest import wait_for_job

    missing = tmp_path / "arte-removida.png"
    missing.write_bytes(sample_png.read_bytes())
    missing.unlink()

    # A primeira falha nao pode matar o worker que processa o pedido seguinte.
    failed = app.enqueue(str(missing), width_cm=2.54, move_to_done=True)
    valid = app.enqueue(str(sample_png), width_cm=2.54, move_to_done=False)
    wait_for_job(failed, timeout=15)
    wait_for_job(valid, timeout=30)

    assert failed["status"] == "erro"
    assert valid["status"] == "pronto"
    assert valid["out"] and os.path.isfile(valid["out"])
    assert not (tmp_path / "arte-removida.png.autorip.json").exists()
    assert str(missing) not in app.archive_pending


def test_modo_automatico_persiste_entre_reinicios(panel, app):
    from autorip.config import Settings

    app.tokens.add("sessao-auto")
    headers = {"X-Token": "sessao-auto", "Origin": panel, "Sec-Fetch-Site": "same-origin"}
    for enabled in (True, False):
        status, body, _ = request(panel, "/api/auto", "POST",
                                  json.dumps({"on": enabled}).encode(), headers)
        assert status == 200
        assert json.loads(body)["auto"] is enabled
        assert app.auto is enabled
        assert app.s.auto_mode is enabled
        assert Settings.load(app.cfg_path, base=app.home).auto_mode is enabled


def test_modo_automatico_nao_ativa_se_salvar_configuracao_falhar(
        panel, app, monkeypatch):
    from autorip.config import Settings

    app.tokens.add("sessao-auto")
    previous = app.auto
    assert previous is False

    def cannot_save(self, path):
        raise OSError("disco indisponível durante a persistencia")

    monkeypatch.setattr(Settings, "save", cannot_save)
    status, _, _ = request(panel, "/api/auto", "POST",
                           json.dumps({"on": True}).encode(),
                           {"X-Token": "sessao-auto", "Origin": panel})
    assert status == 500
    assert app.auto is previous
    assert app.s.auto_mode is False
    assert json.loads(open(app.cfg_path, encoding="utf-8").read())["auto_mode"] is False

def test_estado_e_fila_nao_divulgam_artes_sem_login(panel, app):
    app.log("SEGREDO-DE-PEDIDO-PRIVADO")
    app.jobs.append({"name": "CLIENTE-PRIVADO.png", "status": "fila"})
    app.tokens.add("sessao-read")
    status, body, _ = request(panel, "/api/state")
    data = json.loads(body)
    assert status == 200 and data["locked"] is True
    assert data["has_pass"] is False
    assert data["version"]
    for key in ("jobs", "log", "hot_folder", "output_folder", "icc", "auto"):
        assert key not in data
    assert b"SEGREDO-DE-PEDIDO-PRIVADO" not in body
    assert b"CLIENTE-PRIVADO" not in body

    status, _, _ = request(panel, "/api/prints")
    assert status == 401
    status, authorized, _ = request(panel, "/api/state",
                                    headers={"X-Token": "sessao-read"})
    assert status == 200
    public = json.loads(authorized)
    assert "jobs" in public and "log" in public
    assert public["jobs"][-1]["name"] == "CLIENTE-PRIVADO.png"


def test_previa_jpeg_requer_autenticacao(panel, app):
    import pathlib

    root = pathlib.Path(app.home) / "thumbs"
    root.mkdir(exist_ok=True)
    (root / "pedido.jpg").write_bytes(b"JPEG-PRIVADO")
    status, body, _ = request(panel, "/api/thumb?id=pedido")
    assert status == 401 and b"JPEG-PRIVADO" not in body

    app.tokens.add("sessao-thumb")
    status, body, headers = request(panel, "/api/thumb?id=pedido",
                                    headers={"X-Token": "sessao-thumb"})
    assert status == 200 and body == b"JPEG-PRIVADO"
    assert headers["Content-Type"] == "image/jpeg"


def test_previa_nao_serve_raiz_de_cache_redirecionada(panel, app, tmp_path):
    outside=tmp_path/'outside-thumbnails'
    outside.mkdir()
    (outside/'pedido.jpg').write_bytes(b'fora-do-cache')
    try:
        os.symlink(outside, os.path.join(app.home,'thumbs'),target_is_directory=True)
    except (OSError,NotImplementedError):
        pytest.skip('symlink indisponível')
    app.tokens.add('thumb-boundary')
    status,body,_=request(panel,'/api/thumb?id=pedido',headers={'X-Token':'thumb-boundary'})
    assert status==404 and b'fora-do-cache' not in body


def test_tela_login_atualiza_atividade_sem_revelar_jobs(panel, app, monkeypatch):
    before = server_module.LAST_CLIENT_SEEN
    status, body, _ = request(panel, "/api/state")
    assert status == 200 and json.loads(body)["locked"] is True
    assert server_module.LAST_CLIENT_SEEN >= before

def test_excluir_prt_apaga_metadados_e_miniaturas_associadas(app):
    path = os.path.join(app.s.output_folder, "remover.PRT")
    writer = PrtWriter(path, 300, 300, 1, 8)
    writer.write_block([np.zeros((1, 8), dtype=np.uint8)] * 12)
    writer.close()
    with open(path + ".meta.json", "w", encoding="utf-8") as metadata:
        metadata.write("{}")

    root = os.path.join(app.home, "thumbs")
    by_name = os.path.join(root, "by_name")
    os.makedirs(by_name, exist_ok=True)
    named = os.path.join(by_name, "remover.jpg")
    job_preview = os.path.join(root, "job-teste.jpg")
    unrelated = os.path.join(by_name, "outra-arte.jpg")
    for thumbnail in (named, job_preview, unrelated):
        with open(thumbnail, "wb") as target:
            target.write(b"preview")

    job = {"id": "job-teste", "out": path, "thumb": "/api/thumb?id=job-teste"}
    app.jobs.append(job)
    app.delete_print("remover.PRT")
    assert not os.path.exists(path)
    assert not os.path.exists(path + ".meta.json")
    assert not os.path.exists(named)
    assert not os.path.exists(job_preview)
    assert os.path.isfile(unrelated)
    assert job["thumb"] == ""


def test_excluir_prt_nao_segue_symlink_de_thumbnail(app, tmp_path):
    path = os.path.join(app.s.output_folder, "seguro.PRT")
    writer = PrtWriter(path, 300, 300, 1, 8)
    writer.write_block([np.zeros((1, 8), dtype=np.uint8)] * 12)
    writer.close()
    outside = tmp_path / "externo.jpg"
    outside.write_bytes(b"nao remover")
    by_name = os.path.join(app.home, "thumbs", "by_name")
    os.makedirs(by_name, exist_ok=True)
    link = os.path.join(by_name, "seguro.jpg")
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks indisponiveis")
    app.delete_print("seguro.PRT")
    assert outside.read_bytes() == b"nao remover"



def test_thumbnail_so_substitui_jpeg_apos_gravacao_completa(tmp_path, monkeypatch):
    from PIL import Image

    destination = tmp_path / "preview.jpg"
    picture = Image.new("RGB", (12, 12), (10, 20, 30))
    server_module._save_thumbnail_atomic(picture, str(destination))
    with Image.open(destination) as stored:
        stored.verify()
    original = destination.read_bytes()

    def broken_save(self, target, *args, **kwargs):
        target.write(b"imagem-incompleta")
        raise OSError("falha simulada ao salvar preview")

    monkeypatch.setattr(Image.Image, "save", broken_save)
    with pytest.raises(OSError, match="falha simulada"):
        server_module._save_thumbnail_atomic(picture, str(destination))

    assert destination.read_bytes() == original
    assert not list(tmp_path.glob(".thumb.*.part"))


def test_geracao_de_preview_recusa_diretorio_symlink(app, sample_png, tmp_path):
    outside = tmp_path / "imagens-externas"
    outside.mkdir()
    link = os.path.join(app.home, "thumbs")
    try:
        os.symlink(outside, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink de diretorio indisponível")
    assert app._thumb("job-symlink", str(sample_png)) == ""
    assert not list(outside.iterdir())



def test_journal_ilegivel_bloqueia_reprocessamento_automatico(app, sample_png, tmp_path):
    import shutil

    source = tmp_path / "origem-sem-reconciliacao.png"
    shutil.copyfile(sample_png, source)
    marker = tmp_path / "origem-sem-reconciliacao.png.autorip.json"
    marker.write_text('{"version":1,"phase":"success","output":"arquivo.PRT"', encoding="utf-8")
    def warnings():
        return [item for item in app.log_lines
                if "journal inválido" in item.lower() and source.name in item]

    warnings_before = len(warnings())
    assert app._recover_marked_source(str(source), app.s) is True
    assert app._recover_marked_source(str(source), app.s) is True
    assert source.is_file()
    assert marker.is_file()
    assert len(warnings()) == warnings_before + 1

    # Remover manualmente o registro invalido libera a arte para nova analise.
    marker.unlink()
    assert app._recover_marked_source(str(source), app.s) is False


def test_journal_symlink_bloqueia_rip_e_preserva_evidencia(app, sample_png, tmp_path):
    import shutil

    source = tmp_path / "com-marcador-symlink.png"
    shutil.copyfile(sample_png, source)
    external = tmp_path / "evidencia.json"
    external.write_text("conteudo-externo", encoding="utf-8")
    marker = tmp_path / "com-marcador-symlink.png.autorip.json"
    try:
        os.symlink(external, marker)
    except (OSError, NotImplementedError):
        pytest.skip("symlink indisponível")
    assert app._recover_marked_source(str(source), app.s) is True
    assert marker.is_symlink()
    assert external.read_text(encoding="utf-8") == "conteudo-externo"
    assert source.is_file()

def _idle_monitor_fake_app():
    """Contexto isolado para evitar consumir a fila do worker real nos testes."""
    import queue
    from types import SimpleNamespace
    from autorip.config import Settings

    return SimpleNamespace(
        settings_lock=threading.RLock(), lock=threading.RLock(),
        auto=False, s=Settings(), queued_sources=set(),
        archive_pending={}, q=queue.Queue())


def test_navegador_ocioso_nao_encerra_producao_ativa():
    state = _idle_monitor_fake_app()
    assert server_module._can_close_idle_browser(state) is True

    state.auto = True
    assert server_module._can_close_idle_browser(state) is False
    state.auto = False

    state.queued_sources.add("trabalho-em-rip")
    assert server_module._can_close_idle_browser(state) is False
    state.queued_sources.clear()

    state.q.put(("pendente", "arte.png", None, True))
    assert server_module._can_close_idle_browser(state) is False
    state.q.get_nowait()

    state.archive_pending["arquivo-pendente"] = ("destino", None, "erros", 100, 0)
    assert server_module._can_close_idle_browser(state) is False
    state.archive_pending.clear()

    assert server_module._can_close_idle_browser(state) is True


def test_navegador_ocioso_nao_encerra_monitoramento_trello_ativo():
    state = _idle_monitor_fake_app()
    state.s.offline_mode = False
    state.s.trello_key = "KEY"
    state.s.trello_token = "TOKEN"
    state.s.trello_in_list = "LIST"
    assert server_module._can_close_idle_browser(state) is False

    state.s.offline_mode = True
    assert server_module._can_close_idle_browser(state) is True

@pytest.mark.parametrize("missing_tk", [False, True])
def test_modo_direto_sem_janela_inicia_servidor_sem_browser(monkeypatch, missing_tk):
    import sys
    from types import SimpleNamespace
    from autorip import server

    class DisplayUnavailable(Exception):
        pass

    def unavailable():
        raise DisplayUnavailable("no display")

    fake = None if missing_tk else SimpleNamespace(Tk=unavailable, TclError=DisplayUnavailable)
    monkeypatch.setitem(sys.modules, "tkinter", fake)
    calls = []
    monkeypatch.setattr(server, "serve", lambda **kwargs: calls.append(kwargs))
    server.run_direct()
    assert calls == [{"open_browser": False}]


def test_janela_nativa_recebe_estado_por_fila_e_abre_painel(monkeypatch):
    from types import SimpleNamespace
    main_thread = threading.get_ident()
    ready = threading.Event()
    values, buttons, browser = [], [], []

    class Root:
        def __init__(self):
            self.callbacks = []
        def title(self, *args): pass
        def geometry(self, *args): pass
        def minsize(self, *args): pass
        def configure(self, **kwargs): pass
        def iconphoto(self, *args):
            assert threading.get_ident() == main_thread
        def after(self, delay, callback):
            assert threading.get_ident() == main_thread
            self.callbacks.append(callback)
        def protocol(self, name, callback): self.close = callback
        def destroy(self): pass
        def mainloop(self):
            assert ready.wait(2)
            self.callbacks.pop(0)()
            buttons[0]()
            self.close()

    class Variable:
        def __init__(self, value): values.append(value)
        def set(self, value):
            assert threading.get_ident() == main_thread
            values.append(value)

    class Widget:
        def __init__(self, *args, **kwargs):
            if 'command' in kwargs: buttons.append(kwargs['command'])
        def pack(self, **kwargs): pass

    monkeypatch.setitem(sys.modules, 'tkinter', SimpleNamespace(
        Tk=Root, StringVar=Variable, Label=Widget, Button=Widget,
        PhotoImage=Widget, TclError=RuntimeError))
    state = SimpleNamespace(lock=threading.RLock(),settings_lock=threading.RLock(),
                            jobs=[{'status':'processando'}],auto=True,
                            s=SimpleNamespace(offline_mode=True),q=__import__('queue').Queue())
    monkeypatch.setattr(server_module, 'APP', state)
    monkeypatch.setattr(server_module, 'HTTP_SERVER', SimpleNamespace(server_address=('127.0.0.1',8765)))
    monkeypatch.setattr(server_module, 'DIRECT_CLOSING', False)
    def serve(**kwargs):
        kwargs['status_callback']('Servidor pronto')
        ready.set()
        return True
    monkeypatch.setattr(server_module,'serve',serve)
    monkeypatch.setattr(server_module,'shutdown_server',lambda:None)
    monkeypatch.setattr(server_module.webbrowser,'open',browser.append)
    server_module.run_direct()
    assert any('RIP: 1' in text and 'Offline' in text for text in values)
    assert browser == ['http://127.0.0.1:8765/']


def test_configuracoes_informam_estado_das_pastas(panel, app, tmp_path):
    app.tokens.add("sessao")
    existing = tmp_path / "existente"
    existing.mkdir()
    missing = tmp_path / "removida"
    not_directory = tmp_path / "arquivo"
    not_directory.write_text("x", encoding="utf-8")
    with app.settings_lock:
        app.s.hot_folder = str(existing)
        app.s.output_folder = str(missing)
        app.s.printed_folder = str(not_directory)
        app.s.done_folder = str(existing)
        app.s.error_folder = str(existing)
        app.s.temp_folder = ""

    status, body, _ = request(panel, "/api/settings", headers={"X-Token": "sessao"})
    assert status == 200
    data = json.loads(body)
    assert data["_folder_status"] == {
        "hot_folder": "ok",
        "output_folder": "missing",
        "printed_folder": "not_directory",
        "done_folder": "ok",
        "error_folder": "ok",
        "temp_folder": "missing",
    }
    assert not missing.exists()  # O diagnóstico não cria nem altera a pasta.


def test_status_de_pastas_nao_e_exposto_sem_autenticacao(panel):
    status, body, _ = request(panel, "/api/settings")
    assert status == 401
