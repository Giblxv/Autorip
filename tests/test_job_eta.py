"""Tempo restante estimado do RIP em andamento."""
import threading
import types

from autorip import native_window, server
from tests.test_job_queue import drain, idle_app, source  # noqa: F401


def test_eta_calculada_durante_o_rip_e_removida_ao_concluir(idle_app, sample_png, monkeypatch):  # noqa: F811
    path = source(idle_app, sample_png)
    job = idle_app.enqueue(path, move_to_done=False)
    clock = iter([100.0, 101.0, 110.0, 130.0])   # início, 1 s, 10 s, 30 s
    real_monotonic = server.time.monotonic
    worker = threading.get_ident()                # drain() roda o worker nesta thread
    # O patch vale para o módulo time inteiro: threads de fundo (integrações,
    # hot folder) não podem consumir os instantes simulados do RIP.
    monkeypatch.setattr(server.time, "monotonic",
                        lambda: next(clock, 200.0) if threading.get_ident() == worker else real_monotonic())
    original = idle_app.rip.process
    seen = []

    def with_progress(*args, progress=None, **kwargs):
        for fraction in (0.02, 0.25, 0.75):
            progress(fraction)
            seen.append(job.get("eta"))
        monkeypatch.setattr(server.time, "monotonic", __import__("time").monotonic)
        return original(*args, progress=None, **kwargs)

    monkeypatch.setattr(idle_app.rip, "process", with_progress)
    drain(idle_app)
    # 2%: cedo demais; 25% em 10 s -> 30 s restantes; 75% em 30 s -> 10 s restantes
    assert seen == [None, 30, 10]
    assert job["status"] == "pronto" and "eta" not in job


def test_titulo_inclui_tempo_restante():
    app = types.SimpleNamespace(lock=threading.Lock(), jobs=[
        {"status": "processando", "name": "arte.png", "progress": 0.5, "eta": 12}])
    assert native_window.window_title(app) == "AutoRIP — RIP 50% · ~12 s · arte.png"
    app.jobs[0]["eta"] = 150
    assert native_window.window_title(app) == "AutoRIP — RIP 50% · ~2 min · arte.png"
    app.jobs[0]["eta"] = "x"
    assert native_window.window_title(app) == "AutoRIP — RIP 50% · arte.png"
