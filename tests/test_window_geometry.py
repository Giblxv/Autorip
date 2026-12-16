"""Janela nativa lembra tamanho/posição, sem abrir fora de um monitor conectado."""
import json
import types

import pytest

from autorip import native_window
from tests.test_native_window import FakeEvent, fake_webview, local_server  # noqa: F401


def _screens(*rects):
    return [types.SimpleNamespace(x=x, y=y, width=w, height=h) for x, y, w, h in rects]


def _save(home, **data):
    (home / native_window.GEOMETRY_FILE).write_text(json.dumps(data), encoding="utf-8")


def test_sem_arquivo_usa_padrao(tmp_path):
    assert native_window.load_geometry(types.SimpleNamespace(screens=_screens((0, 0, 1920, 1080))), tmp_path) == {}


def test_restaura_tamanho_posicao_e_maximizado(tmp_path):
    _save(tmp_path, width=1500, height=900, x=1950, y=40, maximized=True)
    webview = types.SimpleNamespace(screens=_screens((0, 0, 1920, 1080), (1920, 0, 2560, 1440)))
    assert native_window.load_geometry(webview, tmp_path) == dict(width=1500, height=900, x=1950, y=40, maximized=True)


def test_monitor_removido_descarta_so_a_posicao(tmp_path):
    _save(tmp_path, width=1500, height=900, x=3000, y=40)
    webview = types.SimpleNamespace(screens=_screens((0, 0, 1920, 1080)))
    assert native_window.load_geometry(webview, tmp_path) == dict(width=1500, height=900)


@pytest.mark.parametrize("y", [-850, 1041])
def test_posicao_com_sobreposicao_vertical_insuficiente_e_descartada(tmp_path, y):
    _save(tmp_path, width=1500, height=900, x=100, y=y)
    webview = types.SimpleNamespace(screens=_screens((0, 0, 1920, 1080)))
    assert native_window.load_geometry(webview, tmp_path) == dict(width=1500, height=900)


@pytest.mark.parametrize("y", [-819, 999])
def test_posicao_com_sobreposicao_vertical_util_e_restaurada(tmp_path, y):
    _save(tmp_path, width=1500, height=900, x=100, y=y)
    webview = types.SimpleNamespace(screens=_screens((0, 0, 1920, 1080)))
    assert native_window.load_geometry(webview, tmp_path) == dict(width=1500, height=900, x=100, y=y)


def test_valores_invalidos_sao_ignorados(tmp_path):
    for data in ({"width": 100, "height": 50}, {"width": "1200", "height": 800}, {"width": True, "height": 800}):
        _save(tmp_path, **data)
        assert native_window.load_geometry(types.SimpleNamespace(screens=[]), tmp_path) == {}
    (tmp_path / native_window.GEOMETRY_FILE).write_text("[1, 2]", encoding="utf-8")
    assert native_window.load_geometry(types.SimpleNamespace(screens=[]), tmp_path) == {}


def test_acompanha_e_grava_ao_fechar(tmp_path):
    events = types.SimpleNamespace(**{name: FakeEvent() for name in
                                      ("resized", "moved", "maximized", "restored", "closing")})
    window = types.SimpleNamespace(events=events)
    native_window.track_geometry(window, tmp_path, {})
    for handler in events.resized.handlers:
        handler(1400, 950)
    for handler in events.moved.handlers:
        handler(120, 80)
    for handler in events.maximized.handlers:
        handler()
    for handler in events.resized.handlers:   # maximizada: não sobrescreve o tamanho normal
        handler(2560, 1400)
    events.closing.fire()
    saved = json.loads((tmp_path / native_window.GEOMETRY_FILE).read_text(encoding="utf-8"))
    assert saved == dict(width=1400, height=950, x=120, y=80, maximized=True)


def test_run_native_abre_com_geometria_salva(monkeypatch, local_server, tmp_path):  # noqa: F811
    _save(tmp_path, width=1500, height=900, x=10, y=20)
    webview = fake_webview(lambda module, func: module.windows[0].destroy())
    webview.screens = _screens((0, 0, 1920, 1080))
    monkeypatch.setattr(native_window, "load_webview", lambda: webview)
    assert native_window.run_native() is True
    options = webview.windows[0].options
    assert (options["width"], options["height"], options["x"], options["y"]) == (1500, 900, 10, 20)
    assert options["maximized"] is False


def test_minimizada_nao_sobrescreve_tamanho_nem_posicao(tmp_path):
    """WinForms: minimizar dispara 'minimized' e depois 'resized'/'moved' com a janela na barra."""
    events = types.SimpleNamespace(**{name: FakeEvent() for name in
                                      ("resized", "moved", "maximized", "minimized", "restored", "closing")})
    window = types.SimpleNamespace(events=events)
    native_window.track_geometry(window, tmp_path, {"width": 1400, "height": 950, "x": 100, "y": 60})
    for handler in events.minimized.handlers:
        handler()
    for handler in events.resized.handlers:
        handler(160, 28)
    for handler in events.moved.handlers:
        handler(-32000, -32000)
    events.closing.fire()   # fechada pela barra de tarefas, ainda minimizada
    saved = json.loads((tmp_path / native_window.GEOMETRY_FILE).read_text(encoding="utf-8"))
    assert saved == dict(width=1400, height=950, x=100, y=60, maximized=False)
    for handler in events.restored.handlers:   # restaurada: volta a acompanhar
        handler()
    for handler in events.resized.handlers:
        handler(1500, 1000)
    events.closing.fire()
    saved = json.loads((tmp_path / native_window.GEOMETRY_FILE).read_text(encoding="utf-8"))
    assert (saved["width"], saved["height"]) == (1500, 1000)


def test_restaurar_janela_maximizada_apos_minimizar_preserva_maximizado(tmp_path):
    events = types.SimpleNamespace(**{name: FakeEvent() for name in
                                      ("resized", "moved", "maximized", "minimized", "restored", "closing")})
    window = types.SimpleNamespace(events=events)
    native_window.track_geometry(window, tmp_path, {"width": 1400, "height": 950, "x": 100, "y": 60})

    events.maximized.fire()
    events.minimized.fire()
    events.restored.fire()
    for handler in events.resized.handlers:
        handler(2560, 1400)
    for handler in events.moved.handlers:
        handler(-32000, 0)
    events.closing.fire()

    saved = json.loads((tmp_path / native_window.GEOMETRY_FILE).read_text(encoding="utf-8"))
    assert saved == dict(width=1400, height=950, x=100, y=60, maximized=True)
