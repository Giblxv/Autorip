"""Painel em janela nativa (pywebview/WebView2), testado com um webview falso."""
import json
import threading
import time
import types

import pytest

from autorip import native_window, server


class FakeEvent:
    def __init__(self):
        self.handlers = []
        self.flag = threading.Event()

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def fire(self):
        self.flag.set()
        for handler in self.handlers:
            handler()

    def wait(self, timeout=None):
        return self.flag.wait(timeout)


class FakeWindow:
    def __init__(self, title, url, **options):
        self.title, self.url, self.options = title, url, options
        self.events = types.SimpleNamespace(closed=FakeEvent(), loaded=FakeEvent())
        self.destroyed = threading.Event()
        self.scripts = {"document.title": "AutoRIP"}

    def evaluate_js(self, script):
        return self.scripts.get(script, True)

    def destroy(self):
        if not self.destroyed.is_set():
            self.destroyed.set()
            self.events.closed.fire()


def fake_webview(behavior):
    module = types.SimpleNamespace(settings={"ALLOW_DOWNLOADS": False, "OPEN_EXTERNAL_LINKS_IN_BROWSER": False},
                                   windows=[], started=[], __version__="teste")

    def create_window(title, url, **options):
        window = FakeWindow(title, url, **options)
        module.windows.append(window)
        return window

    def start(func=None, **options):
        module.started.append(options)
        behavior(module, func)

    module.create_window, module.start = create_window, start
    return module


class FakeHTTP:
    def __init__(self):
        self.server_address = ("127.0.0.1", 8765)
        self.stopped = threading.Event()

    def shutdown(self):
        self.stopped.set()


@pytest.fixture
def local_server(monkeypatch, tmp_path):
    """Simula serve(): publica HTTP_SERVER e bloqueia até shutdown_server()."""
    http = FakeHTTP()
    calls = []

    def serve(open_browser=False, status_callback=None):
        calls.append(open_browser)
        server.HTTP_SERVER = http
        http.stopped.wait(10)
        server.HTTP_SERVER = None

    monkeypatch.setenv("AUTORIP_HOME", str(tmp_path))  # window.json nunca na pasta real
    monkeypatch.setattr(server, "serve", serve)
    monkeypatch.setattr(server, "HTTP_SERVER", None)
    monkeypatch.setattr(server, "APP", types.SimpleNamespace(log=lambda *_: None))
    return http, calls


def test_sem_pywebview_nao_inicia_nada(monkeypatch, local_server):
    monkeypatch.setattr(native_window, "load_webview", lambda: None)
    assert native_window.run_native() is False
    assert local_server[1] == []


def test_janela_abre_painel_local_e_fechar_encerra_o_servidor(monkeypatch, local_server):
    http, calls = local_server

    def user_closes(module, func):
        threading.Thread(target=func, daemon=True).start()
        time.sleep(0.1)
        module.windows[0].destroy()   # usuário fechou a janela

    webview = fake_webview(user_closes)
    monkeypatch.setattr(native_window, "load_webview", lambda: webview)
    assert native_window.run_native() is True
    window = webview.windows[0]
    assert window.url == "http://127.0.0.1:8765/"
    assert window.title == "AutoRIP"
    assert window.options["confirm_close"] is True
    assert window.options["background_color"] == native_window.BACKGROUND
    assert webview.settings == {"ALLOW_DOWNLOADS": True, "OPEN_EXTERNAL_LINKS_IN_BROWSER": True}
    assert webview.started[0]["localization"]["global.quit"] == "Encerrar"
    assert calls == [False]  # nunca abre navegador
    assert http.stopped.wait(5)
    assert server.DIRECT_CLOSING is True


def test_botao_encerrar_do_painel_fecha_a_janela(monkeypatch, local_server):
    http, _ = local_server

    def panel_shutdown(module, func):
        worker = threading.Thread(target=func, daemon=True)
        worker.start()
        time.sleep(0.1)
        server.shutdown_server()       # /api/shutdown do painel
        worker.join(5)

    webview = fake_webview(panel_shutdown)
    monkeypatch.setattr(native_window, "load_webview", lambda: webview)
    assert native_window.run_native() is True
    assert webview.windows[0].destroyed.is_set()


def test_falha_do_webview2_abre_o_navegador_com_servidor_ativo(monkeypatch, local_server):
    http, _ = local_server
    opened = []

    def broken(module, func):
        raise RuntimeError("WebView2 Runtime não encontrado")

    def browser(url):
        opened.append(url)
        server.shutdown_server()  # encerra o teste: o servidor seguiria ativo

    monkeypatch.setattr(native_window, "load_webview", lambda: fake_webview(broken))
    monkeypatch.setattr(native_window.webbrowser, "open", browser)
    assert native_window.run_native() is True
    assert opened == ["http://127.0.0.1:8765/"]


def test_falha_ao_criar_janela_abre_o_navegador_e_mantem_servidor(monkeypatch, local_server):
    http, _ = local_server
    opened = []
    webview = fake_webview(lambda *_: None)

    def fail_create(*_args, **_kwargs):
        raise RuntimeError("WebView2 não pôde criar a janela")

    webview.create_window = fail_create

    def browser(url):
        opened.append(url)
        server.shutdown_server()

    monkeypatch.setattr(native_window, "load_webview", lambda: webview)
    monkeypatch.setattr(native_window.webbrowser, "open", browser)
    assert native_window.run_native() is True
    assert opened == ["http://127.0.0.1:8765/"]
    assert http.stopped.wait(5)


def test_servidor_que_nao_inicia_devolve_false(monkeypatch):
    monkeypatch.setattr(server, "serve", lambda **_: False)
    monkeypatch.setattr(server, "HTTP_SERVER", None)
    monkeypatch.setattr(native_window, "load_webview", lambda: fake_webview(lambda *_: None))
    assert native_window.run_native() is False


def test_smoke_registra_painel_carregado(monkeypatch, local_server, tmp_path):
    def loads(module, func):
        window = module.windows[0]
        window.events.loaded.fire()
        func()

    webview = fake_webview(loads)
    monkeypatch.setattr(native_window, "load_webview", lambda: webview)
    report = tmp_path / "native.json"
    assert native_window.run_native(smoke_report=str(report)) is True
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["passed"] is True and data["panel_found"] is True and data["title"] == "AutoRIP"
    assert webview.windows[0].options["confirm_close"] is False


def test_smoke_reprova_painel_com_script_quebrado(monkeypatch, local_server, tmp_path):
    """v0.8.116: o HTML carregava, mas um erro de sintaxe impedia todo o script do painel."""
    def loads(module, func):
        window = module.windows[0]
        window.scripts[native_window.PANEL_READY_JS] = False
        window.events.loaded.fire()
        func()

    monkeypatch.setattr(native_window, "load_webview", lambda: fake_webview(loads))
    monkeypatch.setattr(native_window, "SMOKE_SCRIPT_TIMEOUT", 0)
    report = tmp_path / "native.json"
    assert native_window.run_native(smoke_report=str(report)) is True
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["panel_found"] is True and data["panel_script"] is False and data["passed"] is False


def test_windows_nao_recebe_icone_png(monkeypatch, local_server):
    """System.Drawing.Icon não aceita PNG: no WinForms isso derruba o processo."""
    def user_closes(module, func):
        module.windows[0].destroy()

    webview = fake_webview(user_closes)
    monkeypatch.setattr(native_window, "load_webview", lambda: webview)
    monkeypatch.setattr(native_window.sys, "platform", "win32")
    assert native_window.run_native() is True
    assert "icon" not in webview.started[0]
    assert webview.started[0]["gui"] == "edgechromium"


def test_titulo_mostra_andamento_do_rip():
    lock = threading.Lock()
    app = types.SimpleNamespace(lock=lock, jobs=[])
    assert native_window.window_title(app) == "AutoRIP"
    app.jobs = [{"status": "fila", "name": "b.png"}]
    assert native_window.window_title(app) == "AutoRIP — 1 na fila"
    app.jobs = [{"status": "processando", "name": "arte.png", "progress": 0.426},
                {"status": "fila", "name": "b.png"}, {"status": "pronto", "name": "c.png"}]
    assert native_window.window_title(app) == "AutoRIP — RIP 42% · arte.png (+1 na fila)"
    app.jobs = [{"status": "processando", "name": "x" * 200, "progress": "inválido"}]
    assert native_window.window_title(app) == "AutoRIP — RIP 0% · " + "x" * 60


def test_janela_atualiza_titulo_durante_o_rip(monkeypatch, local_server):
    http, _ = local_server
    titles = []
    jobs = [{"status": "processando", "name": "arte.png", "progress": 0.5}]
    monkeypatch.setattr(server, "APP", types.SimpleNamespace(lock=threading.Lock(), jobs=jobs, log=lambda *_: None))

    def runs(module, func):
        window = module.windows[0]
        window.set_title = titles.append
        worker = threading.Thread(target=func, daemon=True)
        worker.start()
        deadline = time.monotonic() + 5
        while not titles and time.monotonic() < deadline:
            time.sleep(0.05)
        server.shutdown_server()
        worker.join(5)

    webview = fake_webview(runs)
    monkeypatch.setattr(native_window, "load_webview", lambda: webview)
    assert native_window.run_native() is True
    assert titles == ["AutoRIP — RIP 50% · arte.png"]
