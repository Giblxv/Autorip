import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

from autorip import integrations
from autorip.config import Settings
from conftest import wait_for_job


def test_trello_download_e_integracoes_de_saida_nao_expoem_tokens(app, sample_png):
    received = []
    png = sample_png.read_bytes()
    port_holder = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _reply(self, value, content_type="application/json", status=200):
            body = value if isinstance(value, bytes) else json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            received.append(("GET", self.path, self.headers.get("Authorization", "")))
            if self.path.startswith("/1/lists/L_IN/cards"):
                return self._reply([{"name": "Pedido 42", "attachments": [
                    {"id": "a1", "name": "pedido42.png", "url": f"http://127.0.0.1:{port_holder['port']}/file/pedido42.png"},
                    {"id": "a2", "name": "nota.pdf", "url": f"http://127.0.0.1:{port_holder['port']}/file/nota.pdf"},
                ]}])
            if self.path.startswith("/file/pedido42.png"):
                return self._reply(png, "image/png")
            self._reply({})

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            received.append(("POST", self.path, self.headers.get("Authorization", ""), body[:200]))
            self._reply({"id": "x"})

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port_holder["port"] = http.server_address[1]
    base = f"http://127.0.0.1:{http.server_address[1]}"
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    try:
        settings = app.s
        settings.trello_base = base + "/1"
        settings.trello_key, settings.trello_token = "KEY_PRIVATE", "TOKEN_PRIVATE"
        settings.trello_in_list, settings.trello_out_list = "L_IN", "L_OUT"
        settings.notion_base, settings.notion_token, settings.notion_db = base + "/notion", "NOTION_PRIVATE", "DB"
        settings.jira_url, settings.jira_email, settings.jira_token, settings.jira_project = base, "a@example.test", "JIRA_PRIVATE", "RIP"
        settings.webhook_url = base + "/hook"
        settings.offline_mode = False

        downloaded = integrations.pull_trello(settings, set(), app.log)
        artifact = os.path.join(settings.hot_folder, "pedido42.png")
        assert downloaded == 1 and os.path.isfile(artifact)
        assert integrations._allowed_attachment_url("http://example.invalid/file.png") is False
        assert received[0][2].startswith("OAuth ")
        assert "key=" not in received[0][1] and "token=" not in received[0][1]

        # Testa o envio de rede independentemente do timing do RIP/worker.
        settings.trello_in_list = ""
        job = {"name": "pedido42.png", "out": os.path.join(settings.output_folder, "pedido42.PRT")}
        info = {"width_cm": 3.0, "height_cm": 2.0, "n_dots": 300, "n_rows": 200}
        results = integrations.notify_done(settings, job, info, app.log)
        assert results == {"webhook": True, "Trello": True, "Notion": True, "Jira": True}

        posts = [(urlsplit(row[1]).path, row[2]) for row in received if row[0] == "POST"]
        paths = {path for path, _ in posts}
        assert {"/hook", "/1/cards", "/notion/pages", "/rest/api/3/issue"}.issubset(paths)
        assert any(auth.startswith("OAuth ") for path, auth in posts if path == "/1/cards")
        assert any(auth.startswith("Basic ") for path, auth in posts if path.endswith("/issue"))
        assert all("key=" not in row[1] and "token=" not in row[1] for row in received)
    finally:
        http.shutdown()
        http.server_close()


@pytest.mark.parametrize("url", [
    "https://user:secret@trello.com/file.png",
    "https://trello.com:porta/file.png",
    "https://trello.com:99999/file.png",
    "https://[trello.com/file.png",
    "https://[2001:db8::1/file.png",
])
def test_url_de_anexo_malformada_ou_com_credenciais_e_rejeitada_sem_excecao(url):
    assert integrations._allowed_attachment_url(url) is False


@pytest.mark.parametrize("url, expected", [
    ("https://trello.com:443/file.png", True),
    ("https://[2001:db8::1]:443/file.png", False),
])
def test_url_de_anexo_com_porta_valida_preserva_allowlist(url, expected):
    assert integrations._allowed_attachment_url(url) is expected


def test_outbox_retem_servico_falho_sem_reenviar_o_confirmado(tmp_path):
    counts = {"webhook": 0, "trello": 0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if self.path.startswith("/1/cards"):
                counts["trello"] += 1
                status = 500 if counts["trello"] == 1 else 200
            else:
                counts["webhook"] += 1
                status = 200
            body = b"{}"
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{http.server_address[1]}"
        settings = Settings(offline_mode=False, webhook_url=base + "/hook",
                            trello_base=base + "/1", trello_key="K", trello_token="T",
                            trello_out_list="OUT")
        integrations.outbox_add(str(tmp_path), {"name": "a.png", "out": "/private/a.PRT"},
                                {"width_cm": 3, "height_cm": 2})
        assert integrations.outbox_flush(settings, str(tmp_path), lambda _msg: None) == 0
        pending = integrations.outbox_load(str(tmp_path))
        assert pending[0]["sent"] == ["webhook"]
        assert integrations.outbox_flush(settings, str(tmp_path), lambda _msg: None) == 1
        assert counts == {"webhook": 1, "trello": 2}
        assert integrations.outbox_load(str(tmp_path)) == []
    finally:
        http.shutdown()
        http.server_close()


def test_outbox_nao_descarta_aviso_se_todos_os_canais_forem_desativados(tmp_path):
    settings = Settings(offline_mode=False)
    integrations.outbox_add(str(tmp_path), {"name": "a.png", "out": "a.PRT"}, {"width_cm": 3})
    assert integrations.outbox_flush(settings, str(tmp_path), lambda _message: None) == 0
    assert len(integrations.outbox_load(str(tmp_path))) == 1


def test_outbox_rejeita_arquivo_grande_antes_de_carregar_json(tmp_path):
    path = tmp_path / "outbox.json"
    with path.open("wb") as target:
        target.truncate(integrations.MAX_OUTBOX_BYTES + 1)
    with pytest.raises(ValueError, match="excede o limite"):
        integrations.outbox_load(str(tmp_path))
    assert path.stat().st_size == integrations.MAX_OUTBOX_BYTES + 1


def test_outbox_rejeita_fila_acima_do_limite_sem_reescrever(tmp_path):
    path = tmp_path / "outbox.json"
    items = [{"id": str(index), "sent": [], "required": []}
             for index in range(integrations.MAX_OUTBOX_ITEMS + 1)]
    path.write_text(json.dumps(items), encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="outbox inválido"):
        integrations.outbox_load(str(tmp_path))
    assert path.read_bytes() == before


def test_outbox_add_rejeita_nova_entrada_cheia_sem_alterar_arquivo(tmp_path):
    items = [{"id": str(index), "sent": [], "required": []}
             for index in range(integrations.MAX_OUTBOX_ITEMS)]
    path = tmp_path / "outbox.json"
    path.write_text(json.dumps(items), encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="atingiu o limite"):
        integrations.outbox_add(str(tmp_path), {"name": "novo.png"}, {})
    assert path.read_bytes() == before


def test_outbox_repara_ids_duplicados_sem_perder_aviso_pendente(tmp_path, monkeypatch):
    path = tmp_path / "outbox.json"
    path.write_text(json.dumps([
        {"id": "mesmo", "job": {"name": "confirmado.png"}, "info": {},
         "required": ["webhook"], "sent": []},
        {"id": "mesmo", "job": {"name": "pendente.png"}, "info": {},
         "required": ["webhook"], "sent": []},
    ]), encoding="utf-8")
    settings = Settings(offline_mode=False, webhook_url="https://example.test/hook")

    def notify(_settings, job, _info, _log, **_kwargs):
        return {"webhook": job["name"] == "confirmado.png"}

    monkeypatch.setattr(integrations, "notify_done", notify)
    assert integrations.outbox_flush(settings, str(tmp_path), lambda _message: None) == 1
    pending = integrations.outbox_load(str(tmp_path))
    assert len(pending) == 1
    assert pending[0]["job"]["name"] == "pendente.png"
    assert pending[0]["id"] != "mesmo"


def test_outbox_add_e_idempotente_por_job_id(tmp_path):
    job = {"id": "rip-123", "name": "a.png", "out": "a.PRT"}
    info = {"width_cm": 3, "height_cm": 2}
    assert integrations.outbox_add(str(tmp_path), job, info) is True
    assert integrations.outbox_add(str(tmp_path), job, info) is False
    assert len(integrations.outbox_load(str(tmp_path))) == 1
    assert integrations.outbox_load(str(tmp_path))[0]["job_id"] == "rip-123"


def test_outbox_sincroniza_diretorio_depois_de_publicar(tmp_path, monkeypatch):
    calls = []

    def sync_after_replace(directory):
        calls.append((directory, os.path.exists(os.path.join(directory, "outbox.json"))))

    monkeypatch.setattr(integrations, "sync_directory", sync_after_replace)
    integrations.outbox_add(str(tmp_path), {"id": "persisted"}, {})
    assert calls == [(str(tmp_path), True)]


def test_trello_nao_duplica_anexo_apos_reinicio(tmp_path, sample_png, monkeypatch):
    import shutil

    home = tmp_path / "home"
    home.mkdir()
    hot = tmp_path / "hot"
    hot.mkdir()
    settings = Settings(offline_mode=False, hot_folder=str(hot), trello_key="K",
                        trello_token="T", trello_in_list="L", trello_base="https://api.trello.com/1")
    card = [{"name": "Pedido 1", "attachments": [{
        "id": "trello-attachment-001", "name": "arte.png",
        "url": "https://trello.com/1/cards/arte.png"}]}]
    calls = []
    monkeypatch.setattr(integrations, "_req", lambda *_a, **_kw: card)

    def download(url, path, headers, **kwargs):
        calls.append(url)
        shutil.copyfile(sample_png, path)
        return os.path.getsize(path)

    monkeypatch.setattr(integrations, "_download_attachment", download)
    assert integrations.pull_trello(settings, set(), lambda _: None, seen_home=str(home)) == 1
    assert json.loads((home / "trello_seen.json").read_text()) == ["trello-attachment-001"]
    (hot / "arte.png").unlink()  # a hot-folder ja consumiu a arte

    # Simula reinicializacao: novo set(), mesmo home e mesmo cartao no Trello.
    assert integrations.pull_trello(settings, set(), lambda _: None, seen_home=str(home)) == 0
    assert calls == ["https://trello.com/1/cards/arte.png"]
    assert list(hot.iterdir()) == []


def test_trello_recibo_corrompido_suspende_download_sem_apagar_registro(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    hot = tmp_path / "hot"
    hot.mkdir()
    ledger = home / "trello_seen.json"
    ledger.write_text('{"corrompido": true}', encoding="utf-8")
    settings = Settings(offline_mode=False, hot_folder=str(hot), trello_key="K",
                        trello_token="T", trello_in_list="L")

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Registro inválido não pode consultar ou importar Trello")

    monkeypatch.setattr(integrations, "_req", forbidden)
    with pytest.raises(ValueError, match="Registro de anexos Trello inválido"):
        integrations.pull_trello(settings, set(), seen_home=str(home))
    assert ledger.read_text(encoding="utf-8") == '{"corrompido": true}'


def test_trello_recibo_acima_do_limite_e_preservado_sem_carregar_json(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    ledger = home / "trello_seen.json"
    ledger.write_bytes(b" " * (integrations.MAX_TRELLO_SEEN_BYTES + 1))

    with pytest.raises(ValueError, match="excede o limite de 8 MiB"):
        integrations._load_trello_seen(str(home))

    assert ledger.stat().st_size == integrations.MAX_TRELLO_SEEN_BYTES + 1


def test_trello_falha_ao_persistir_nao_marca_id_como_confirmado(
        tmp_path, sample_png, monkeypatch):
    import shutil

    home = tmp_path / "home"
    home.mkdir()
    hot = tmp_path / "hot"
    hot.mkdir()
    settings = Settings(offline_mode=False, hot_folder=str(hot), trello_key="K",
                        trello_token="T", trello_in_list="L")
    card = [{"name": "Pedido", "attachments": [{
        "id": "trello-attachment-002", "name": "pedido.png",
        "url": "https://trello.com/1/file.png"}]}]
    monkeypatch.setattr(integrations, "_req", lambda *_a, **_kw: card)
    monkeypatch.setattr(integrations, "_download_attachment",
                        lambda url, path, headers, **kw: shutil.copyfile(sample_png, path))

    def save_fails(*_args, **_kwargs):
        raise OSError("falha de disco ao registrar recibo")

    monkeypatch.setattr(integrations, "_atomic_json", save_fails)
    seen = set()
    with pytest.raises(OSError, match="registrar recibo"):
        integrations.pull_trello(settings, seen, seen_home=str(home))

    assert not seen
    assert not (home / "trello_seen.json").exists()
    # A arte foi publicada; em caso de queda no meio, o operador consegue
    # identificar e reconciliar o trabalho antes de retomar a importacao.
    assert (hot / "pedido.png").exists()

def test_trello_anexo_invalido_nao_bloqueia_proximo_do_mesmo_lote(
        tmp_path, sample_png, monkeypatch):
    import shutil

    hot = tmp_path / "hot"
    hot.mkdir()
    settings = Settings(offline_mode=False, hot_folder=str(hot), trello_key="K",
                        trello_token="T", trello_in_list="L")
    cards = [{"name": "Pedidos", "attachments": [
        {"id": "ruim", "name": "corrompida.png",
         "url": "https://trello.com/1/bad.png?private=nao-expor"},
        {"id": "bom", "name": "valida.png",
         "url": "https://trello.com/1/good.png"},
    ]}]
    monkeypatch.setattr(integrations, "_req", lambda *_a, **_kw: cards)
    attempts, logs = [], []

    def download(url, path, headers, **kwargs):
        attempts.append(url)
        if "bad.png" in url:
            raise ValueError("URL confidencial: private=nao-expor")
        shutil.copyfile(sample_png, path)

    monkeypatch.setattr(integrations, "_download_attachment", download)
    seen = set()
    assert integrations.pull_trello(settings, seen, logs.append) == 1
    assert seen == {"bom"}
    assert (hot / "valida.png").is_file()
    assert not (hot / "corrompida.png").exists()
    assert not list(hot.glob(".trello.*.part"))
    assert len(attempts) == 2
    assert any("ValueError" in log for log in logs)
    assert all("private=nao-expor" not in log for log in logs)


def test_trello_payload_malformado_nao_interrompe_anexo_valido(
        tmp_path, sample_png, monkeypatch):
    import shutil

    hot = tmp_path / "hot"
    hot.mkdir()
    settings = Settings(offline_mode=False, hot_folder=str(hot), trello_key="K",
                        trello_token="T", trello_in_list="L")
    cards = [
        "erro de proxy",
        {"attachments": {"id": "nao-lista"}},
        {"attachments": [None, {"id": 7, "name": "invalida.png", "url": "https://trello.com/x"},
                           {"id": "bom", "name": "valida.png",
                            "url": "https://trello.com/1/good.png"}]},
    ]
    monkeypatch.setattr(integrations, "_req", lambda *_args, **_kwargs: cards)
    monkeypatch.setattr(integrations, "_download_attachment",
                        lambda url, path, headers, **kwargs: shutil.copyfile(sample_png, path))
    logs = []

    assert integrations.pull_trello(settings, set(), logs.append) == 1
    assert (hot / "valida.png").is_file()
    assert not list(hot.glob(".trello.*.part"))
    assert any("formato inválido" in line for line in logs)
    assert any("campos inválidos" in line for line in logs)


def test_trello_metrica_conta_uma_resposta_malformada_por_lote(
        tmp_path, sample_png, monkeypatch):
    import shutil

    hot = tmp_path / "hot"
    hot.mkdir()
    settings = Settings(offline_mode=False, hot_folder=str(hot), trello_key="K",
                        trello_token="T", trello_in_list="L")
    cards = ["erro", {"attachments": {"id": "nao-lista"}},
             {"attachments": [None, {"id": "bom", "name": "valida.png",
                                      "url": "https://trello.com/1/good.png"}]}]
    monkeypatch.setattr(integrations, "_req", lambda *_args, **_kwargs: cards)
    monkeypatch.setattr(integrations, "_download_attachment",
                        lambda url, path, headers, **kwargs: shutil.copyfile(sample_png, path))
    metric = integrations.TrelloMetrics()
    monkeypatch.setattr(integrations, "TRELLO_METRICS", metric)

    assert integrations.pull_trello(settings, set(), lambda _message: None) == 1
    assert metric.snapshot() == {"invalid_payloads": 1, "api_failures": 0,
                                 "attachment_download_failures": 0}


def test_trello_metrica_recupera_entre_resposta_invalida_e_valida(
        tmp_path, monkeypatch):
    hot = tmp_path / "hot"
    hot.mkdir()
    settings = Settings(offline_mode=False, hot_folder=str(hot), trello_key="K",
                        trello_token="T", trello_in_list="L")
    responses = iter([{"unexpected": True}, []])
    monkeypatch.setattr(integrations, "_req", lambda *_args, **_kwargs: next(responses))
    metric = integrations.TrelloMetrics()
    monkeypatch.setattr(integrations, "TRELLO_METRICS", metric)

    assert integrations.pull_trello(settings, set(), lambda _message: None) == 0
    assert integrations.pull_trello(settings, set(), lambda _message: None) == 0
    assert metric.snapshot() == {"invalid_payloads": 1, "api_failures": 0,
                                 "attachment_download_failures": 0}


def test_trello_metrica_separa_falha_http_da_api(tmp_path, monkeypatch):
    settings = Settings(offline_mode=False, hot_folder=str(tmp_path),
                        trello_key="K", trello_token="T", trello_in_list="L")
    metric = integrations.TrelloMetrics()
    monkeypatch.setattr(integrations, "TRELLO_METRICS", metric)

    def fail(*_args, **_kwargs):
        raise integrations.urllib.error.HTTPError(
            "https://trello.com/1/lists/L/cards", 429, "rate limit", {}, None)

    monkeypatch.setattr(integrations, "_req", fail)
    with pytest.raises(integrations.urllib.error.HTTPError):
        integrations.pull_trello(settings, set(), lambda _message: None)
    assert metric.snapshot() == {"invalid_payloads": 0, "api_failures": 1,
                                 "attachment_download_failures": 0}


def test_trello_metrica_separa_falha_de_download(tmp_path, monkeypatch):
    settings = Settings(offline_mode=False, hot_folder=str(tmp_path),
                        trello_key="K", trello_token="T", trello_in_list="L")
    metric = integrations.TrelloMetrics()
    monkeypatch.setattr(integrations, "TRELLO_METRICS", metric)
    cards = [{"name": "Pedido", "attachments": [{
        "id": "bad", "name": "pedido.png", "url": "https://trello.com/1/file.png"}]}]
    monkeypatch.setattr(integrations, "_req", lambda *_args, **_kwargs: cards)
    monkeypatch.setattr(integrations, "_download_attachment",
                        lambda *_args, **_kwargs: (_ for _ in ()).throw(
                            ValueError("arquivo inválido")))

    assert integrations.pull_trello(settings, set(), lambda _message: None) == 0
    assert metric.snapshot() == {"invalid_payloads": 0, "api_failures": 0,
                                 "attachment_download_failures": 1}


def test_req_reconhece_json_com_whitespace(monkeypatch):
    import io

    class Response(io.BytesIO):
        headers = {}

        def geturl(self):
            return "https://example.invalid/"

    class Opener:
        def open(self, request, timeout):
            return Response(b" \n [{\"id\": \"card\"}]")

    monkeypatch.setattr(integrations.urllib.request, "build_opener", lambda *_args: Opener())
    assert integrations._req("https://example.invalid/") == [{"id": "card"}]


@pytest.mark.parametrize("value", ["١", "２", "²", "12.0", "-1", "1, 1"])
def test_content_length_de_integracao_exige_decimal_ascii(value):
    with pytest.raises(ValueError, match="Content-Length"):
        integrations._content_length(value, integrations.MAX_API_RESPONSE_BYTES)


def test_content_length_de_integracao_nao_converte_inteiro_gigante():
    value = "9" * 10000
    assert integrations._content_length(value, integrations.MAX_API_RESPONSE_BYTES) == integrations.MAX_API_RESPONSE_BYTES + 1


def test_req_rejeita_content_length_malformado_antes_de_ler_corpo(monkeypatch):
    import io

    class Response(io.BytesIO):
        headers = {"Content-Length": "１２３"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    class Opener:
        def open(self, request, timeout):
            return Response(b"{}")

    monkeypatch.setattr(integrations.urllib.request, "build_opener", lambda *_args: Opener())
    with pytest.raises(ValueError, match="Content-Length"):
        integrations._req("https://example.invalid/")


def test_trello_falha_de_publicacao_nao_registra_anexo_como_baixado(
        tmp_path, sample_png, monkeypatch):
    import shutil

    hot = tmp_path / "hot"
    hot.mkdir()
    settings = Settings(offline_mode=False, hot_folder=str(hot), trello_key="K",
                        trello_token="T", trello_in_list="L")
    cards = [{"name": "Pedido", "attachments": [
        {"id": "pendente", "name": "pedido.png",
         "url": "https://trello.com/1/file.png"}]}]
    monkeypatch.setattr(integrations, "_req", lambda *_a, **_kw: cards)
    monkeypatch.setattr(integrations, "_download_attachment",
                        lambda url, path, headers, **kw: shutil.copyfile(sample_png, path))

    def cannot_publish(*args):
        raise OSError("disco cheio ao publicar")

    monkeypatch.setattr(integrations, "publish_unique_file", cannot_publish)
    seen = set()
    with pytest.raises(OSError, match="disco cheio"):
        integrations.pull_trello(settings, seen)
    assert not seen
    assert not list(hot.glob(".trello.*.part"))


def test_trello_integrado_recupera_falha_e_nao_redispara_anexo_valido(
        tmp_path, sample_png, monkeypatch):
    import shutil

    home = tmp_path / "home"
    home.mkdir()
    hot = tmp_path / "hot"
    hot.mkdir()
    settings = Settings(offline_mode=False, hot_folder=str(hot), trello_key="K",
                        trello_token="T", trello_in_list="L")
    cards = [{"name": "Pedidos", "attachments": [
        {"id": "erro", "name": "falha.png",
         "url": "https://trello.com/1/falha.png"},
        {"id": "sucesso", "name": "ok.png",
         "url": "https://trello.com/1/ok.png"}]}]
    monkeypatch.setattr(integrations, "_req", lambda *_a, **_kw: cards)
    calls = []

    def download(url, path, headers, **kwargs):
        calls.append(url)
        if url.endswith("falha.png"):
            raise ValueError("imagem inválida")
        shutil.copyfile(sample_png, path)

    monkeypatch.setattr(integrations, "_download_attachment", download)
    assert integrations.pull_trello(settings, set(), seen_home=str(home)) == 1
    assert json.loads((home / "trello_seen.json").read_text()) == ["sucesso"]
    (hot / "ok.png").unlink()  # consumo pelo watcher antes do reinicio

    assert integrations.pull_trello(settings, set(), seen_home=str(home)) == 0
    assert calls == ["https://trello.com/1/falha.png", "https://trello.com/1/ok.png",
                     "https://trello.com/1/falha.png"]
    assert not (hot / "ok.png").exists()

def test_outbox_preserva_canal_pendente_apos_desativacao_parcial(tmp_path, monkeypatch):
    settings = Settings(offline_mode=False, webhook_url="https://example.invalid/hook",
                        trello_key="K", trello_token="T", trello_out_list="OUT")
    integrations.outbox_add(str(tmp_path), {"id": "pending", "name": "arte.png"}, {})
    calls = []

    def notify(s, job, info, log, offline_check=None, already_sent=(), **_):
        missing = set(integrations.enabled_services(s)) - set(already_sent)
        calls.append(missing)
        return {name: name == "webhook" for name in missing}

    monkeypatch.setattr(integrations, "notify_done", notify)
    assert integrations.outbox_flush(settings, str(tmp_path)) == 0
    settings.trello_token = ""
    assert integrations.outbox_flush(settings, str(tmp_path)) == 0
    pending = integrations.outbox_load(str(tmp_path))
    assert len(pending) == 1 and pending[0]["sent"] == ["webhook"]
    settings.trello_token = "T"
    monkeypatch.setattr(integrations, "notify_done",
                        lambda s, job, info, log, **kwargs: {"Trello": True})
    assert integrations.outbox_flush(settings, str(tmp_path)) == 1
    assert integrations.outbox_load(str(tmp_path)) == []
    assert calls[0] == {"webhook", "Trello"}



def test_outbox_registra_destinos_ainda_em_modo_offline(tmp_path, monkeypatch):
    integrations.outbox_add(str(tmp_path), {"id": "offline"}, {},
                            services={"webhook", "Trello"})
    settings = Settings(offline_mode=False, webhook_url="https://example.invalid/hook")
    monkeypatch.setattr(integrations, "notify_done", lambda *args, **kwargs: {"webhook": True})
    assert integrations.outbox_flush(settings, str(tmp_path)) == 0
    item = integrations.outbox_load(str(tmp_path))[0]
    assert item["required"] == ["Trello", "webhook"]
    assert item["sent"] == ["webhook"]


def test_aviso_de_arte_repetida_vai_para_webhook_e_descricao(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(integrations, "_req", lambda url, payload=None, *a, **k: sent.append((url, payload)))
    settings = Settings(offline_mode=False, webhook_url="https://example.invalid/hook",
                        notion_token="N", notion_db="db", notion_base="https://example.invalid/notion")
    job = {"name": "b.png", "out": "/x/b.PRT", "repeated_of": "a.png"}
    results = integrations.notify_done(settings, job, {"width_cm": 10, "height_cm": 5}, log=lambda m: None)
    assert results["webhook"] and results["Notion"]
    hook = next(p for u, p in sent if u.endswith("/hook"))
    assert hook["repeated_of"] == "a.png" and hook["event"] == "rip_done"
    notion = next(p for u, p in sent if u.endswith("/pages"))
    assert "mesma arte e largura de a.png" in json.dumps(notion, ensure_ascii=False)
    plain = []
    monkeypatch.setattr(integrations, "_req", lambda url, payload=None, *a, **k: plain.append(payload))
    integrations.notify_done(Settings(offline_mode=False, webhook_url="https://example.invalid/hook"),
                             {"name": "c.png", "out": "c.PRT"}, {}, log=lambda m: None)
    assert "repeated_of" not in plain[0]
    integrations.outbox_add(str(tmp_path), dict(job, id="j1"), {})
    assert integrations.outbox_load(str(tmp_path))[0]["job"]["repeated_of"] == "a.png"
