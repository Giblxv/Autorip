"""Achados da revisão de código da campanha noturna (v0.8.47 → v0.8.58)."""
import json
import os
import threading
import time
import types

import pytest

from autorip import native_window, server, watcher
from autorip.config import Settings
from tests.test_native_window import fake_webview, local_server  # noqa: F401
from tests.test_server import panel, request  # noqa: F401


def test_encerrar_pelo_painel_nao_pergunta_de_novo(monkeypatch, local_server):  # noqa: F811
    """destroy() passa por FormClosing: com confirm_close ligado, o WinForms perguntaria de novo."""
    confirm_at_destroy = []

    def panel_shutdown(module, func):
        window = module.windows[0]
        original = window.destroy
        window.destroy = lambda: (confirm_at_destroy.append(window.confirm_close), original())
        window.confirm_close = window.options["confirm_close"]
        worker = threading.Thread(target=func, daemon=True)
        worker.start()
        time.sleep(0.1)
        server.shutdown_server()
        worker.join(5)

    webview = fake_webview(panel_shutdown)
    monkeypatch.setattr(native_window, "load_webview", lambda: webview)
    assert native_window.run_native() is True
    assert confirm_at_destroy == [False]


def test_panel_json_de_outra_execucao_e_ignorado(panel, app_home):  # noqa: F811
    port = int(panel.rsplit(":", 1)[1])
    (app_home / "panel.json").write_text(json.dumps({"port": port, "instance": "outra-execucao"}), encoding="utf-8")
    assert server.running_panel_url() is None
    (app_home / "panel.json").write_text(json.dumps({"port": port}), encoding="utf-8")   # formato antigo
    assert server.running_panel_url() is None
    (app_home / "panel.json").write_text(json.dumps({"port": port, "instance": server.INSTANCE_ID}), encoding="utf-8")
    assert server.running_panel_url() == f"http://127.0.0.1:{port}/"


@pytest.mark.parametrize("value", [" ", "   ", "\t"])
def test_pasta_temporaria_so_com_espacos_vira_vazia(tmp_path, value):
    names = dict(hot_folder="entrada", output_folder="saida", printed_folder="impressos",
                 done_folder="feito", error_folder="erro")
    settings = Settings(temp_folder=value, **{k: str(tmp_path / v) for k, v in names.items()})
    settings.canonicalize_folders(str(tmp_path))
    settings.validate()
    assert settings.temp_folder == ""


def test_servidor_lento_mantem_encerramento_ate_terminar(monkeypatch):
    release = threading.Event()
    states = []

    def slow_serve(**_):
        release.wait(5)
        states.append(server.DIRECT_CLOSING)   # serve() decide aqui se entra no serve_forever
        return False

    monkeypatch.setattr(server, "serve", slow_serve)
    monkeypatch.setattr(server, "HTTP_SERVER", None)
    monkeypatch.setattr(native_window, "SERVER_START_TIMEOUT", 0.2)
    monkeypatch.setattr(native_window, "load_webview", lambda: fake_webview(lambda *_: None))
    threading.Timer(0.5, release.set).start()
    assert native_window.run_native() is False
    assert states == [True]


def test_folderwake_tenta_de_novo_depois_de_falha(tmp_path, monkeypatch):
    target = tmp_path / "rede"
    wake = watcher.FolderWake()
    monkeypatch.setattr(watcher.FolderWake, "RETRY_SECONDS", 0.2)
    try:
        assert wake.watch(target) is False           # pasta ainda não existe
        assert wake.watch(target) is False           # antes do intervalo: não tenta
        target.mkdir()
        time.sleep(0.3)
        assert wake.watch(target) is True            # passou o intervalo: observa
    finally:
        wake.shutdown()
