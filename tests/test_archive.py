import os
import time

from autorip import server as server_module
from conftest import wait_for_job


def test_arquivo_pendente_retentado_sem_reexecutar_o_rip(app, sample_png, monkeypatch):
    original = server_module.move_unique
    failures = {"count": 0}
    recovery = os.path.join(app.home, "archive_recovery")

    def fail_twice(source, folder, name=None):
        if folder in (app.s.done_folder, recovery) and failures["count"] < 2:
            failures["count"] += 1
            raise OSError("falha temporaria de arquivamento")
        return original(source, folder, name)

    monkeypatch.setattr(server_module, "move_unique", fail_twice)
    job = app.enqueue(str(sample_png), 3)
    wait_for_job(job)
    deadline = time.monotonic() + 8
    archived = os.path.join(app.s.done_folder, sample_png.name)
    while time.monotonic() < deadline and (not os.path.exists(archived) or job.get("archive_pending")):
        time.sleep(0.05)

    assert failures["count"] == 2
    assert os.path.isfile(archived)
    assert job["status"] == "pronto" and job.get("archive_pending") is False
    assert "Arquivamento recuperado" in job["error"]
    assert len([name for name in os.listdir(app.s.output_folder) if name.lower().endswith(".prt")]) == 1


def test_fonte_pendente_desaparecida_libera_estado_do_job(app, sample_png, monkeypatch):
    job = {"id": "job-arquivo-ausente", "status": "pronto", "error": ""}
    source = str(sample_png)

    def fail_archive(*_args, **_kwargs):
        raise OSError("destino temporariamente indisponivel")

    monkeypatch.setattr(server_module, "move_unique", fail_archive)
    assert app._archive_input(source, app.s.done_folder, job, "pasta de concluidos") is None
    assert job["archive_pending"] is True

    with app.lock:
        folder, pending_job, label, _deadline, attempt = app.archive_pending[source]
        app.archive_pending[source] = (folder, pending_job, label, 0.0, attempt)
    os.unlink(source)
    app._retry_archive_pending()

    assert source not in app.archive_pending
    assert job["archive_pending"] is False
    assert "Entrada pendente de arquivamento não encontrada" in job["error"]
