"""Painel do AutoRIP em janela nativa do Windows, sem aba de navegador.

Usa pywebview com o WebView2 (motor do Edge, presente no Windows 10/11) para
exibir o mesmo painel servido localmente: fila, configurações e animações.
Fechar a janela encerra o AutoRIP como o botão "Encerrar"; o botão do painel
também fecha a janela. Sem pywebview ou sem WebView2, run_native() devolve
False antes de iniciar o servidor, ou abre o navegador se o WebView2 falhar
depois que o servidor já está ativo.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import webbrowser

from . import printexp_embed

WINDOW_TITLE = "AutoRIP"
BACKGROUND = "#0d071a"
LOCALIZATION = {
    "global.quitConfirmation": ("Encerrar o AutoRIP? A fila e o modo automático param "
                                "até você abrir o programa de novo."),
    "global.ok": "OK",
    "global.quit": "Encerrar",
    "global.cancel": "Cancelar",
    "global.saveFile": "Salvar arquivo",
    "windows.fileFilter.allFiles": "Todos os arquivos",
    "windows.fileFilter.otherFiles": "Outros tipos de arquivo",
}
SERVER_START_TIMEOUT = 120
SMOKE_SCRIPT_TIMEOUT = 30
PANEL_READY_JS = ("typeof doLogin === 'function' && typeof sessionResolving !== 'undefined' "
                  "&& sessionResolving === false")
GEOMETRY_FILE = "window.json"
DEFAULT_SIZE = (1280, 860)
MIN_SIZE = (420, 560)


def load_geometry(webview, home):
    """Tamanho/posição salvos, desde que ainda caibam numa tela conectada."""
    try:
        with open(os.path.join(home, GEOMETRY_FILE), encoding="utf-8") as source:
            data = json.load(source)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    result = {}
    width, height = data.get("width"), data.get("height")
    if (type(width) is int and type(height) is int
            and MIN_SIZE[0] <= width <= 16384 and MIN_SIZE[1] <= height <= 16384):
        result.update(width=width, height=height)
    x, y = data.get("x"), data.get("y")
    if type(x) is int and type(y) is int and result:
        try:
            screens = list(getattr(webview, "screens", None) or [])
        except Exception:
            screens = []
        # Monitor removido ou posição quase inacessível: sem posição a janela
        # abre centralizada. Exija sobreposição útil nos dois eixos.
        if any(x < screen.x + screen.width - 80 and x + result["width"] > screen.x + 80
               and y < screen.y + screen.height - 80
               and y + result["height"] > screen.y + 80 for screen in screens):
            result.update(x=x, y=y)
    if data.get("maximized") is True:
        result["maximized"] = True
    return result


def track_geometry(window, home, initial):
    """Acompanha a janela e grava tamanho/posição ao fechar (uma escrita só)."""
    state = {"width": initial.get("width", DEFAULT_SIZE[0]), "height": initial.get("height", DEFAULT_SIZE[1]),
             "x": initial.get("x"), "y": initial.get("y"), "maximized": bool(initial.get("maximized"))}
    # Minimizada, o WinForms ainda emite resized/moved com a janela na barra de
    # tarefas (posição -32000): esses valores não são a geometria normal.
    minimized = {"value": False}

    def resized(width, height):
        if not state["maximized"] and not minimized["value"]:
            state.update(width=int(width), height=int(height))

    def moved(x, y):
        if not state["maximized"] and not minimized["value"]:
            state.update(x=int(x), y=int(y))

    def maximized():
        minimized["value"] = False
        state["maximized"] = True

    def became_minimized():
        minimized["value"] = True

    def restored():
        was_minimized = minimized["value"]
        minimized["value"] = False
        if not was_minimized:
            state["maximized"] = False

    def save():
        from .paths import write_json_atomic
        data = {key: value for key, value in state.items() if value is not None}
        try:
            write_json_atomic(os.path.join(home, GEOMETRY_FILE), data)
        except OSError:
            pass

    events = window.events
    for name, handler in (("resized", resized), ("moved", moved), ("maximized", maximized),
                          ("minimized", became_minimized), ("restored", restored), ("closing", save)):
        event = getattr(events, name, None)
        if event is not None:
            event += handler
    return state


def load_webview():
    """Módulo pywebview, ou None quando indisponível neste sistema."""
    try:
        import webview
    except Exception:
        return None
    return webview


def _panel_url(server):
    srv = server.HTTP_SERVER
    return None if srv is None else f"http://127.0.0.1:{srv.server_address[1]}/"


def _start_server(server):
    """Inicia o servidor local numa thread; devolve (thread, falhou, erros)."""
    failed = threading.Event()
    errors = []

    def run():
        try:
            if server.serve(open_browser=False) is False:
                failed.set()
        except Exception as exc:  # o motivo vai para o log do AutoRIP
            errors.append(exc)
            failed.set()

    thread = threading.Thread(target=run, name="autorip-server", daemon=True)
    thread.start()
    return thread, failed, errors


def _wait_for_url(server, failed, timeout=None):
    deadline = time.monotonic() + (SERVER_START_TIMEOUT if timeout is None else timeout)
    while time.monotonic() < deadline:
        url = _panel_url(server)
        if url:
            return url
        if failed.is_set():
            return None
        time.sleep(0.05)
    return None


def _stop_server(server, thread, timeout=15):
    server.DIRECT_CLOSING = True
    server.shutdown_server()
    thread.join(timeout)


def run_native(smoke_report=None):
    """Abre o painel em janela nativa. False: use outro modo (nada foi iniciado)."""
    from . import server

    webview = load_webview()
    if webview is None:
        return False
    existing = None if smoke_report else server.running_panel_url()
    if existing:
        # AutoRIP já está aberto: mostre o mesmo painel; fechar esta janela
        # não encerra a instância que está trabalhando.
        try:
            webview.create_window(WINDOW_TITLE, existing, width=1280, height=860, min_size=(420, 560),
                                  background_color=BACKGROUND, text_select=True, zoomable=True)
            webview.start(**_start_options(webview, server))
        except Exception:
            webbrowser.open(existing)
        return True
    server.DIRECT_CLOSING = False
    thread, failed, errors = _start_server(server)
    url = _wait_for_url(server, failed)
    if url is None:
        # Outra instância, pastas inválidas etc.: a janela simples explica o motivo.
        # Se serve() ainda está iniciando (disco lento), DIRECT_CLOSING continua
        # ligado até ele terminar: assim não sobra um servidor invisível com os locks.
        _stop_server(server, thread, timeout=60)
        if not thread.is_alive():
            server.DIRECT_CLOSING = False
        if smoke_report:
            _write_report(smoke_report, passed=False, reason="servidor local não iniciou",
                          errors=[repr(error) for error in errors])
        return False

    report = {"passed": False, "url_is_local": url.startswith("http://127.0.0.1:"), "stage": "servidor ativo"}
    if smoke_report:
        _write_report(smoke_report, **report)
    home = server.home_dir()
    geometry = {} if smoke_report else load_geometry(webview, home)
    overlay = _printexp_overlay(home, server)
    try:
        window = webview.create_window(
            WINDOW_TITLE, url, width=geometry.get("width", DEFAULT_SIZE[0]),
            height=geometry.get("height", DEFAULT_SIZE[1]), x=geometry.get("x"), y=geometry.get("y"),
            maximized=geometry.get("maximized", False), min_size=MIN_SIZE,
            background_color=BACKGROUND, confirm_close=smoke_report is None,
            text_select=True, zoomable=True,
            **({"js_api": printexp_embed.PanelApi(overlay)} if overlay else {}))
    except Exception as exc:
        if overlay is not None:
            overlay.release()
        report["reason"] = f"WebView2 indisponível: {exc!r}"
        if smoke_report:
            _stop_server(server, thread)
            _write_report(smoke_report, **report)
            return True
        server.APP.log("Janela nativa indisponível; abrindo o painel no navegador.")
        webbrowser.open(url)
        thread.join()
        return True
    if not smoke_report:
        track_geometry(window, home, geometry)

    def on_closed():
        # PrintExp encaixado volta a ser uma janela normal (nunca é fechado).
        if overlay is not None:
            overlay.release()
        # shutdown() espera o loop HTTP; fora da thread da interface, a janela fecha na hora.
        threading.Thread(target=_stop_server, args=(server, thread, 0), daemon=True).start()

    window.events.closed += on_closed

    def follow_server():
        # Título com o andamento (visível na barra de tarefas com a janela
        # minimizada). Botão "Encerrar" do painel: o servidor para e a janela fecha.
        shown = WINDOW_TITLE
        ticks = 0
        while server.HTTP_SERVER is not None:
            time.sleep(0.25)
            ticks += 1
            if ticks % 4:
                continue
            title = window_title(server.APP)
            if title != shown:
                try:
                    window.set_title(title)
                    shown = title
                except Exception:
                    pass
        # O painel já confirmou o encerramento; destroy() passa por FormClosing e
        # repetiria a pergunta (Cancelar deixaria a janela num servidor parado).
        window.confirm_close = False
        try:
            window.destroy()
        except Exception:
            pass

    def smoke():
        try:
            if not window.events.loaded.wait(60):
                report["reason"] = "painel não carregou em 60 s"
                return
            report["title"] = window.evaluate_js("document.title")
            report["panel_found"] = bool(window.evaluate_js(
                "Boolean(document.getElementById('jobs') && document.getElementById('hotFiles'))"))
            # O HTML aparece mesmo com o script do painel quebrado (v0.8.116): só vale
            # como aberto quando o script rodou e o painel terminou de procurar a sessão.
            deadline = time.monotonic() + SMOKE_SCRIPT_TIMEOUT
            while not (ready := bool(window.evaluate_js(PANEL_READY_JS))) and time.monotonic() < deadline:
                time.sleep(0.25)
            report["panel_script"] = ready
            if not ready:
                report["reason"] = "o script do painel não rodou até o fim"
            report["passed"] = report["url_is_local"] and report["panel_found"] and ready
            report["stage"] = "painel carregado"
        except Exception as exc:
            report["reason"] = repr(exc)
        finally:
            window.destroy()

    options = _start_options(webview, server)
    if smoke_report:
        report["stage"] = "abrindo janela"
        _write_report(smoke_report, **report)
    try:
        webview.start(smoke if smoke_report else follow_server, **options)
    except Exception as exc:
        # WebView2 ausente ou quebrado: o servidor já está ativo; use o navegador.
        report["reason"] = f"WebView2 indisponível: {exc!r}"
        if smoke_report:
            _stop_server(server, thread)
            _write_report(smoke_report, **report)
            return True
        server.APP.log("Janela nativa indisponível; abrindo o painel no navegador.")
        webbrowser.open(url)
        thread.join()
        return True
    _stop_server(server, thread)
    if smoke_report:
        _write_report(smoke_report, **report)
    return True


def _printexp_overlay(home, server):
    """Encaixe do PrintExp (só no Windows); None se indisponível."""
    if os.name != "nt":
        return None
    try:
        return printexp_embed.PrintExpOverlay(home=home, settings=lambda: getattr(server.APP, "s", None))
    except Exception:
        return None


def window_title(app):
    """'AutoRIP — RIP 42% · arte.png (+2 na fila)' enquanto houver trabalho."""
    try:
        with app.lock:
            jobs = [dict(job) for job in app.jobs]
    except Exception:
        return WINDOW_TITLE
    active = next((job for job in jobs if job.get("status") == "processando"), None)
    waiting = sum(job.get("status") == "fila" for job in jobs)
    if active is None:
        return WINDOW_TITLE if not waiting else f"{WINDOW_TITLE} — {waiting} na fila"
    try:
        percent = max(0, min(100, int(float(active.get("progress") or 0) * 100)))
    except (TypeError, ValueError):
        percent = 0
    name = str(active.get("name") or "")[:60]
    eta = active.get("eta")
    remaining = ""
    if type(eta) is int and eta >= 0:
        remaining = f"~{max(1, eta)} s · " if eta < 60 else f"~{eta // 60} min · "
    title = f"{WINDOW_TITLE} — RIP {percent}% · {remaining}{name}"
    return title + (f" (+{waiting} na fila)" if waiting else "")


def _start_options(webview, server):
    for key, value in (("ALLOW_DOWNLOADS", True), ("OPEN_EXTERNAL_LINKS_IN_BROWSER", True)):
        if key in getattr(webview, "settings", {}):
            webview.settings[key] = value
    options = dict(localization=LOCALIZATION, private_mode=True)
    if sys.platform == "win32":
        options["gui"] = "edgechromium"
    # No Windows, o ícone vem do próprio .exe: o WinForms do pywebview converte o
    # arquivo em System.Drawing.Icon, e um PNG derruba o processo com exceção .NET.
    icon = server.res_path("ui", "brand-mark.png")
    if sys.platform != "win32" and os.path.isfile(icon):
        options["icon"] = icon
    return options


def _write_report(path, **data):
    try:
        import webview
        data["pywebview"] = getattr(webview, "__version__", "")
    except Exception:
        data["pywebview"] = None
    with open(path, "w", encoding="utf-8") as target:
        json.dump(data, target, ensure_ascii=False, indent=2)
