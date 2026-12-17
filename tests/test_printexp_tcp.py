"""Envio experimental do PRT ao receptor TCP do PrintExp (receptor simulado em 127.0.0.1)."""
import json
import os
import socket
import struct
import threading
import time

import pytest

from autorip import printexp_network as net
from autorip import printexp_tcp as tcp
from autorip.config import Settings
from test_server import panel, request  # noqa: F401 - fixture


class Receiver:
    """Receptor TCP local: guarda tudo o que chega e responde ``reply`` no fim."""

    def __init__(self, reply=b"", close=True):
        self.reply, self.close, self.data = reply, close, b""
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.sock.settimeout(5)
        self.port = self.sock.getsockname()[1]
        self.release = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        connection, _ = self.sock.accept()
        with connection:
            connection.settimeout(5)
            while True:
                chunk = connection.recv(65536)
                if not chunk:
                    break
                self.data += chunk
            if self.reply:
                connection.sendall(self.reply)
            if not self.close:
                self.release.wait(5)

    def stop(self):
        self.release.set()
        self.thread.join(5)
        self.sock.close()


@pytest.fixture
def prt(tmp_path):
    path = tmp_path / "arte.PRT"
    path.write_bytes(bytes(range(256)) * 9000)          # ~2,3 MB: vários blocos
    return path


def test_manda_o_arquivo_inteiro_e_registra_a_resposta(prt):
    receiver = Receiver(reply=b"OK\r\n\x06")
    try:
        result = tcp.send_file(str(prt), "127.0.0.1", receiver.port)
    finally:
        receiver.stop()
    assert receiver.data == prt.read_bytes()
    assert result["bytes"] == result["size"] == prt.stat().st_size
    assert result["reply_bytes"] == 5 and result["reply_text"].startswith("OK") and result["peer_closed"]
    assert result["reply_hex"] == b"OK\r\n\x06".hex()
    line = tcp.summary("arte.PRT", result)
    assert "127.0.0.1" in line and "Confira a fila do PrintExp" in line


def test_receptor_mudo_nao_trava(prt):
    receiver = Receiver(close=False)
    try:
        result = tcp.send_file(str(prt), "127.0.0.1", receiver.port, reply_seconds=0.2)
    finally:
        receiver.stop()
    assert result["bytes"] == prt.stat().st_size and result["reply_bytes"] == 0 and not result["peer_closed"]
    assert "sem resposta" in tcp.summary("arte.PRT", result)


def test_resposta_com_dados_lentos_respeita_prazo_total(prt):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    replies = []

    def drip_reply():
        connection, _ = listener.accept()
        with connection:
            while connection.recv(65536):
                pass
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                try:
                    connection.sendall(b"x")
                    replies.append(True)
                except OSError:
                    break
                time.sleep(0.02)

    receiver = threading.Thread(target=drip_reply, daemon=True)
    receiver.start()
    started = time.monotonic()
    try:
        result = tcp.send_file(str(prt), "127.0.0.1", port, reply_seconds=0.12)
    finally:
        listener.close()
        receiver.join(2)

    assert replies
    assert result["reply_bytes"] > 0
    assert time.monotonic() - started < 0.5


def test_sem_receptor_explica_o_que_conferir(prt):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]                   # porta livre, ninguém ouvindo
    with pytest.raises(tcp.SendError, match="modo de recepção TCP"):
        tcp.send_file(str(prt), "127.0.0.1", port)


def test_arquivo_ausente_nao_conecta(tmp_path):
    called = []
    with pytest.raises(tcp.SendError, match="não existe"):
        tcp.send_file(str(tmp_path / "x.PRT"), "127.0.0.1", 9100, connect=lambda *a, **k: called.append(a))
    assert called == []


def test_envio_interrompido_avisa_para_nao_reenviar(prt):
    class Broken:
        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def settimeout(self, _): pass
        def sendall(self, _): raise ConnectionResetError()
    with pytest.raises(tcp.SendError, match="Não reenvie"):
        tcp.send_file(str(prt), "127.0.0.1", 9100, connect=lambda *a, **k: Broken())


def test_envio_parcial_informa_bytes_aceitos_antes_da_falha(prt):
    class Partial:
        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def settimeout(self, _): pass
        def send(self, data):
            if data[0] == 0:
                return 3
            raise ConnectionResetError()

    with pytest.raises(tcp.SendError, match=r"O envio parou em 3 de"):
        tcp.send_file(str(prt), "127.0.0.1", 9100, connect=lambda *a, **k: Partial())


@pytest.mark.parametrize("value", [True, 0, float("nan"), float("inf")])
def test_prazo_do_envio_e_validado(value, prt):
    with pytest.raises(ValueError):
        tcp.send_file(str(prt), "127.0.0.1", 9100, connect=lambda *a, **k: None,
                      send_seconds=value)


@pytest.mark.parametrize("value", [True, -1, float("nan"), float("inf")])
def test_prazo_da_resposta_e_validado(value, prt):
    with pytest.raises(ValueError):
        tcp.send_file(str(prt), "127.0.0.1", 9100, connect=lambda *a, **k: None,
                      reply_seconds=value)


def test_falha_ao_sinalizar_fim_do_envio_nao_e_reportada_como_sucesso(prt):
    class CannotHalfClose:
        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def settimeout(self, _): pass
        def sendall(self, _): pass
        def shutdown(self, _): raise ConnectionResetError()

    with pytest.raises(tcp.SendError, match="fim do envio.*Não reenvie"):
        tcp.send_file(str(prt), "127.0.0.1", 9100, connect=lambda *a, **k: CannotHalfClose())


def test_receptor_tcp_reinicia_apos_receber_parte_do_prt(tmp_path):
    path = tmp_path / "grande.PRT"
    path.write_bytes(b"P" * (32 * 1024 * 1024))
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    received = threading.Event()
    received_bytes = []

    def reset_after_partial_receive():
        connection, _ = listener.accept()
        with connection:
            connection.settimeout(5)
            chunk = connection.recv(65536)
            received_bytes.append(len(chunk))
            received.set()
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))

    receiver = threading.Thread(target=reset_after_partial_receive, daemon=True)
    receiver.start()
    try:
        with pytest.raises(tcp.SendError, match="O envio parou em .*Não reenvie"):
            tcp.send_file(str(path), "127.0.0.1", port)
    finally:
        listener.close()
        receiver.join(5)

    assert received.wait(1)
    assert 0 < received_bytes[0] < path.stat().st_size


def test_detecta_prt_truncado_durante_o_envio(prt):
    class TruncatingSocket:
        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def settimeout(self, _): pass
        def sendall(self, _): prt.write_bytes(b"truncado")

    with pytest.raises(tcp.SendError, match="mudou durante o envio.*Não reenvie"):
        tcp.send_file(str(prt), "127.0.0.1", 9100, connect=lambda *a, **k: TruncatingSocket())


def test_detecta_mutacao_in_place_do_prt_com_tamanho_preservado(prt):
    original_size = prt.stat().st_size

    class MutatingSocket:
        mutated = False

        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def settimeout(self, _): pass
        def sendall(self, _):
            if self.mutated:
                return
            self.mutated = True
            stamp = prt.stat()
            with prt.open("r+b") as handle:
                handle.seek(0)
                handle.write(b"\xff")
            # Edição real posterior (o mtime do Windows anda em passos de até 15 ms).
            os.utime(prt, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000_000))

    with pytest.raises(tcp.SendError, match="mudou durante o envio.*Não reenvie"):
        tcp.send_file(str(prt), "127.0.0.1", 9100, connect=lambda *a, **k: MutatingSocket())
    assert prt.stat().st_size == original_size


def test_detecta_substituicao_do_prt_por_arquivo_do_mesmo_tamanho(prt):
    original = prt.read_bytes()
    replacement = bytes(value ^ 0xFF for value in original)

    class ReplacingSocket:
        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def settimeout(self, _): pass
        def sendall(self, _): pytest.fail("não deveria transmitir um arquivo substituído")

    def replace_before_open(*args, **kwargs):
        temporary = prt.with_name("replacement.PRT")
        temporary.write_bytes(replacement)
        temporary.replace(prt)
        assert prt.stat().st_size == len(original)
        return ReplacingSocket()

    with pytest.raises(tcp.SendError, match="mudou antes do envio começar"):
        tcp.send_file(str(prt), "127.0.0.1", 9100, connect=replace_before_open)


@pytest.mark.parametrize("host", ["127.0.0.1", "192.168.0.215", "10.1.2.3"])
def test_destino_aceita_loopback_e_lan(host):
    assert tcp.printer_endpoint(host, 9100) == (host, 9100)


@pytest.mark.parametrize("host", ["127.0.0.2", "localhost", "::1", "0.0.0.0", "8.8.8.8", "", None])
def test_destino_recusa_o_resto(host):
    with pytest.raises(ValueError):
        net.printer_endpoint(host, 9100)
    with pytest.raises(ValueError):
        net.printer_endpoint("127.0.0.1", 0)


def test_configuracao_aceita_printexp_no_mesmo_computador():
    Settings(printexp_host="127.0.0.1", printexp_port=9100, printexp_tcp_send=True).validate()
    with pytest.raises(ValueError):
        Settings(printexp_tcp_send="sim").validate()
    assert Settings().printexp_tcp_send is False           # desligado por padrão


def _ready_job(app, path):
    job = dict(id="j1", name="arte.png", status="pronto", out=str(path))
    with app.lock:
        app.jobs.append(job)
    return job


def test_endpoint_envia_trabalho_pronto(panel, app, prt):  # noqa: F811
    app.tokens.add("tcp-test")
    headers = {"X-Token": "tcp-test"}
    assert request(panel, "/api/printexp/send", "POST", b'{"id":"j1"}')[0] == 401
    job = _ready_job(app, prt)
    status, body, _ = request(panel, "/api/printexp/send", "POST", b'{"id":"j1"}', headers)
    assert status == 400 and "Ative" in json.loads(body)["error"]           # desligado
    receiver = Receiver(reply=b"OK")
    try:
        app.apply_settings({"printexp_tcp_send": True, "printexp_host": "127.0.0.1", "printexp_port": receiver.port})
        status, body, _ = request(panel, "/api/printexp/send", "POST", b'{"id":"j1"}', headers)
    finally:
        receiver.stop()
    assert status == 200 and json.loads(body)["bytes"] == prt.stat().st_size
    assert receiver.data == prt.read_bytes() and job.get("printexp_sent")
    assert any("PrintExp TCP: arte.png" in line for line in app.log_lines)
    state = json.loads(request(panel, "/api/state", headers=headers)[1])
    assert state["printexp_tcp"] is True


def test_endpoint_recusa_trabalho_nao_pronto_e_envio_simultaneo(panel, app, prt):  # noqa: F811
    app.tokens.add("tcp-test")
    headers = {"X-Token": "tcp-test"}
    app.apply_settings({"printexp_tcp_send": True, "printexp_host": "127.0.0.1", "printexp_port": 9100})
    job = _ready_job(app, prt)
    job["status"] = "processando"
    status, body, _ = request(panel, "/api/printexp/send", "POST", b'{"id":"j1"}', headers)
    assert status == 400 and "prontos" in json.loads(body)["error"]
    job["status"] = "pronto"
    app.printexp_send_lock.acquire()
    try:
        assert request(panel, "/api/printexp/send", "POST", b'{"id":"j1"}', headers)[0] == 429
    finally:
        app.printexp_send_lock.release()


def test_painel_tem_o_botao_e_a_opcao():
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "autorip/ui/index.html").read_text(encoding="utf-8")
    assert '"printexp_tcp_send"' in html and "/api/printexp/send" in html and "📡 Enviar ao PrintExp" in html
    assert "imprimir duas vezes" in html


def test_ligar_envio_sem_ip_explica_no_painel(app):
    with pytest.raises(ValueError, match="127.0.0.1"):
        app.apply_settings({"printexp_tcp_send": True, "printexp_host": ""})
    assert app.s.printexp_tcp_send is False
    Settings(printexp_tcp_send=True).validate()          # arquivo antigo continua carregando


def test_falha_depois_de_passar_dados_informa_bytes_aceitos(prt):
    class Broken:
        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def settimeout(self, _): pass
        def send(self, data):
            if data[0] == 0:
                return 3
            raise ConnectionResetError()
    with pytest.raises(tcp.SendError) as caught:
        tcp.send_file(str(prt), "127.0.0.1", 9100, connect=lambda *a, **k: Broken())
    assert caught.value.sent == 3
    with pytest.raises(tcp.SendError) as refused:          # sem conexão: nada chegou ao PrintExp
        tcp.send_file(str(prt), "127.0.0.1", 9, connect=lambda *a, **k: (_ for _ in ()).throw(OSError()))
    assert refused.value.sent == 0


def test_reenvio_so_com_confirmacao_vale_para_qualquer_aparelho(panel, app, prt):  # noqa: F811
    """Outro aparelho (ou uma tela desatualizada) não pode imprimir duas vezes sem perguntar."""
    app.tokens.add("tcp-test")
    headers = {"X-Token": "tcp-test"}
    job = _ready_job(app, prt)
    first = Receiver(reply=b"OK")
    try:
        app.apply_settings({"printexp_tcp_send": True, "printexp_host": "127.0.0.1", "printexp_port": first.port})
        assert request(panel, "/api/printexp/send", "POST", b'{"id":"j1"}', headers)[0] == 200
    finally:
        first.stop()
    sent_at = job["printexp_sent"]
    # Painel de outro aparelho, que ainda não sabe do envio: o servidor recusa e explica.
    status, body, _ = request(panel, "/api/printexp/send", "POST", b'{"id":"j1"}', headers)
    reply = json.loads(body)
    assert status == 409 and reply["code"] == "already_sent" and sent_at in reply["error"]
    assert "duas vezes" in reply["error"]
    assert reply["previous"] == sent_at
    assert request(panel, "/api/printexp/send", "POST", b'{"id":"j1","again":true}', headers)[0] == 400
    # Confirmado pelo operador (devolvendo o horário que viu): envia de novo e registra.
    second = Receiver(reply=b"OK")
    try:
        app.apply_settings({"printexp_port": second.port})
        body = json.dumps({"id": "j1", "again": sent_at}).encode()
        status, _, _ = request(panel, "/api/printexp/send", "POST", body, headers)
    finally:
        second.stop()
    assert status == 200 and second.data == prt.read_bytes()
    assert any("reenvio confirmado de arte.png" in line for line in app.log_lines)


def test_confirmacao_de_um_envio_antigo_nao_reenvia_depois_de_um_mais_novo(app, prt, monkeypatch):
    """Dois aparelhos confirmam o envio das 10:00; o segundo não sabe que o primeiro reenviou."""
    from autorip.server import AlreadySent
    app.apply_settings({"printexp_tcp_send": True, "printexp_host": "127.0.0.1", "printexp_port": 9100})
    job = _ready_job(app, prt)
    job["printexp_sent"] = "10:00:00"
    sends = []
    monkeypatch.setattr(tcp, "send_file", lambda *a, **k: sends.append(a) or dict(
        host="127.0.0.1", port=9100, bytes=1, size=1, seconds=0.0, peer_closed=True,
        reply_bytes=0, reply_hex="", reply_text=""))
    monkeypatch.setattr("autorip.server.time.strftime", lambda *a: "10:05:00")
    app.send_to_printexp("j1", again="10:00:00")                 # aparelho A
    assert job["printexp_sent"] == "10:05:00" and len(sends) == 1
    with pytest.raises(AlreadySent) as caught:                   # aparelho B, confirmou as 10:00
        app.send_to_printexp("j1", again="10:00:00")
    assert caught.value.previous == "10:05:00" and "10:05:00" in str(caught.value) and len(sends) == 1


def test_reenvio_interrompido_mostra_a_tentativa_mais_recente(app, prt, monkeypatch):
    app.apply_settings({"printexp_tcp_send": True, "printexp_host": "127.0.0.1", "printexp_port": 9100})
    job = _ready_job(app, prt)
    job["printexp_sent"] = "10:00:00"

    def broken(*args, **kwargs):
        raise tcp.SendError("O envio parou em 10 de 20 bytes.", sent=10)
    monkeypatch.setattr(tcp, "send_file", broken)
    monkeypatch.setattr("autorip.server.time.strftime", lambda *a: "10:30:00")
    with pytest.raises(ValueError, match="parou em 10"):
        app.send_to_printexp("j1", again="10:00:00")
    assert job.get("printexp_unconfirmed") == "10:30:00" and "printexp_sent" not in job
    from autorip.server import AlreadySent
    with pytest.raises(AlreadySent, match="envio interrompido ao PrintExp às 10:30:00"):
        app.send_to_printexp("j1", again="10:00:00")


def test_envio_interrompido_com_dados_tambem_pede_confirmacao(app, prt, monkeypatch):
    app.apply_settings({"printexp_tcp_send": True, "printexp_host": "127.0.0.1", "printexp_port": 9100})
    job = _ready_job(app, prt)

    def broken(*args, **kwargs):
        raise tcp.SendError("O envio parou em 10 de 20 bytes. Não reenvie sem conferir a fila do PrintExp.", sent=10)
    monkeypatch.setattr(tcp, "send_file", broken)
    with pytest.raises(ValueError, match="parou em 10"):
        app.send_to_printexp("j1")
    assert job.get("printexp_unconfirmed") and not job.get("printexp_sent")
    from autorip.server import AlreadySent
    with pytest.raises(AlreadySent, match="envio interrompido"):
        app.send_to_printexp("j1")

    def refused(*args, **kwargs):                       # nada passou: não marca nada
        raise tcp.SendError("Sem conexão com 127.0.0.1:9100.")
    monkeypatch.setattr(tcp, "send_file", refused)
    job.pop("printexp_unconfirmed")
    with pytest.raises(ValueError, match="Sem conexão"):
        app.send_to_printexp("j1")
    assert not job.get("printexp_unconfirmed")
    with pytest.raises(ValueError, match="Sem conexão"):  # pode tentar de novo sem confirmação
        app.send_to_printexp("j1")


def test_painel_confirma_quando_o_servidor_recusa_reenvio():
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "autorip/ui/index.html").read_text(encoding="utf-8")
    assert 'r.d.code==="already_sent"' in html and "again:r.d.previous" in html
    assert "printexp_unconfirmed" in html and "Envio interrompido" in html
