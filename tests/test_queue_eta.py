"""Tempo estimado para esvaziar a fila de RIP."""
from collections import deque

from autorip import server
from tests.test_job_queue import idle_app  # noqa: F401  (fixture)


def _samples(app, values):
    app._rip_seconds = deque(values, maxlen=server.RIP_TIME_SAMPLES)


def test_sem_amostras_suficientes_nao_estima(idle_app):
    _samples(idle_app, [10, 10])
    with idle_app.lock:
        assert idle_app._queue_eta([], 5) is None


def test_mediana_ignora_um_rip_fora_da_curva(idle_app):
    _samples(idle_app, [10, 12, 11, 600])                       # mediana 11,5
    with idle_app.lock:
        assert idle_app._queue_eta([], 4) == 46
        processing = [{"status": "processando", "eta": 7}, {"status": "fila"}]
        assert idle_app._queue_eta(processing, 2) == 7 + 23
        assert idle_app._queue_eta([{"status": "processando"}], 0) == 12   # sem eta: usa a mediana
        assert idle_app._queue_eta([], 0) is None


def test_estado_traz_a_estimativa(idle_app, sample_png):
    import os, shutil
    _samples(idle_app, [20, 20, 20])
    for name in ("a.png", "b.png"):
        path = os.path.join(idle_app.processing_folder, name)
        shutil.copyfile(sample_png, path)
        idle_app.enqueue(path)
    with idle_app.lock:
        waiting = len(idle_app._waiting_items())
        assert waiting == 2 and idle_app._queue_eta(list(idle_app.jobs), waiting) == 40
