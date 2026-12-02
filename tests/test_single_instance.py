"""Segunda abertura do AutoRIP mostra o painel da instância já ativa."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from autorip import native_window, server
from tests.test_native_window import fake_webview


def _wait(predicate, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_servidor_publica_e_remove_panel_json(app_home, monkeypatch):
    monkeypatch.setattr(server, "APP", None)
    monkeypatch.setattr(server, "HTTP_SERVER", None)
    monkeypatch.setattr(server, "DIRECT_CLOSING", False)
    worker = threading.Thread(target=server.serve, kwargs=dict(port=0, open_browser=False), daemon=True)
    worker.start()
    try:
        assert _wait(lambda: server.HTTP_SERVER is not None)
        info = json.loads((app_home / "panel.json").read_text(encoding="utf-8"))
        assert info["port"] == server.HTTP_SERVER.server_address[1]
        assert info["version"] == server.__version__
        assert server.running_panel_url() == f"http://127.0.0.1:{info['port']}/"
    finally:
        server.shutdown_server()
        worker.join(20)
    assert not (app_home / "panel.json").exists()
    assert server.running_panel_url() is None


def test_arquivo_antigo_ou_outro_programa_na_porta_sao_ignorados(app_home):
    assert server.running_panel_url() is None  # sem arquivo
    (app_home / "panel.json").write_text(json.dumps({"port": 1}), encoding="utf-8")
    assert server.running_panel_url(timeout=0.5) is None  # porta fechada

    class Other(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"status": "ok"}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    other = ThreadingHTTPServer(("127.0.0.1", 0), Other)
    threading.Thread(target=other.serve_forever, daemon=True).start()
    try:
        (app_home / "panel.json").write_text(json.dumps({"port": other.server_address[1]}), encoding="utf-8")
        assert server.running_panel_url() is None
    finally:
        other.shutdown()
        other.server_close()
    (app_home / "panel.json").write_text("não é json", encoding="utf-8")
    assert server.running_panel_url() is None


def test_segunda_abertura_mostra_painel_existente_sem_novo_servidor(monkeypatch):
    started = []
    monkeypatch.setattr(server, "running_panel_url", lambda: "http://127.0.0.1:9999/")
    monkeypatch.setattr(server, "serve", lambda **_: started.append(True))
    webview = fake_webview(lambda module, func: module.windows[0].destroy())
    monkeypatch.setattr(native_window, "load_webview", lambda: webview)
    assert native_window.run_native() is True
    assert started == []
    window = webview.windows[0]
    assert window.url == "http://127.0.0.1:9999/"
    assert not window.options.get("confirm_close")   # fechar não encerra a instância ativa
    assert window.events.closed.handlers == []
