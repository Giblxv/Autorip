"""↻ Tentar de novo: a arte da pasta de erros volta para a fila, com a mesma largura."""
import json
import os
import shutil

import pytest

from tests.test_job_queue import drain, idle_app  # noqa: F401  (fixture)
from tests.test_server import panel, request  # noqa: F401  (fixture)


def _broken(app, name="quebrada.png"):
    path = os.path.join(app.processing_folder, name)
    os.makedirs(app.processing_folder, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(b"\x89PNG\r\n\x1a\nnao e uma imagem")
    return path


def test_erro_vira_tentavel_e_volta_para_a_fila(idle_app, sample_png):
    job = idle_app.enqueue(_broken(idle_app), 12.5)
    drain(idle_app)
    assert job["status"] == "erro" and job["retryable"] is True
    archived = os.path.join(idle_app.s.error_folder, "quebrada.png")
    assert os.path.isfile(archived)
    shutil.copyfile(sample_png, archived)                       # operador corrigiu a arte no lugar
    again = idle_app.retry_job(job["id"])
    assert again["id"] != job["id"] and again["status"] == "fila"
    assert not os.path.exists(archived) and "retryable" not in job
    assert idle_app.job_controls[again["id"]]["item"][2] == 12.5            # mesma largura
    with pytest.raises(ValueError):
        idle_app.retry_job(job["id"])                           # não envia duas vezes
    drain(idle_app)
    assert again["status"] == "pronto"


def test_cancelado_tambem_pode_voltar(idle_app, sample_png):
    path = os.path.join(idle_app.processing_folder, "arte.png")
    os.makedirs(idle_app.processing_folder, exist_ok=True)
    shutil.copyfile(sample_png, path)
    job = idle_app.enqueue(path, 8.0)
    idle_app.control_job(job["id"], "cancel")
    drain(idle_app)
    assert job["status"] == "cancelado" and job["retryable"]
    assert idle_app.retry_job(job["id"])["status"] == "fila"


def test_arte_removida_da_pasta_de_erros(idle_app):
    job = idle_app.enqueue(_broken(idle_app), None)
    drain(idle_app)
    os.remove(os.path.join(idle_app.s.error_folder, "quebrada.png"))
    with pytest.raises(FileNotFoundError):
        idle_app.retry_job(job["id"])
    assert "retryable" not in job


def test_trabalho_pronto_ou_desconhecido_nao_e_tentavel(idle_app, sample_png):
    with pytest.raises(ValueError):
        idle_app.retry_job("nao-existe")


def test_endpoint(panel, app):  # noqa: F811
    app.tokens.add("rt")
    assert request(panel, "/api/jobs/retry", method="POST", data=b'{"id":"x"}')[0] == 401
    status, body, _ = request(panel, "/api/jobs/retry", method="POST", data=b'{"id":"x"}', headers={"X-Token": "rt"})
    assert status == 400 and "tentado de novo" in json.loads(body)["error"]


def _fail_moves(monkeypatch, server, failing_targets):
    real = server.move_unique

    def flaky(source, folder, *args, **kwargs):
        if any(os.path.realpath(folder) == os.path.realpath(t) or os.path.basename(folder).startswith(t)
               for t in failing_targets()):
            raise OSError("disco ocupado")
        return real(source, folder, *args, **kwargs)
    monkeypatch.setattr(server, "move_unique", flaky)


def test_arquivo_na_pasta_de_recuperacao_tambem_volta(idle_app, monkeypatch, sample_png):
    from autorip import server
    _fail_moves(monkeypatch, server, lambda: [idle_app.s.error_folder])
    job = idle_app.enqueue(_broken(idle_app), 9.0)
    drain(idle_app)
    assert job["status"] == "erro" and job["retryable"]
    archived = idle_app._retry_sources[job["id"]][0]
    assert os.path.basename(os.path.dirname(archived)).startswith("archive_recovery")
    assert os.path.basename(os.path.dirname(archived)).endswith("_erros")
    again = idle_app.retry_job(job["id"])
    assert again["status"] == "fila" and idle_app.job_controls[again["id"]]["item"][2] == 9.0


def test_arquivamento_adiado_registra_quando_conclui(idle_app, monkeypatch):
    from autorip import server
    blocked = [True]
    _fail_moves(monkeypatch, server,
                lambda: [idle_app.s.error_folder, "archive_recovery"] if blocked[0] else [])
    job = idle_app.enqueue(_broken(idle_app), 7.0)
    drain(idle_app)
    assert job["status"] == "erro" and job.get("archive_pending") and "retryable" not in job
    blocked[0] = False
    with idle_app.lock:
        for path, data in list(idle_app.archive_pending.items()):
            idle_app.archive_pending[path] = data[:3] + (0.0,) + data[4:]
    idle_app._retry_archive_pending()
    assert job["retryable"] and idle_app.retry_job(job["id"])["status"] == "fila"
    assert idle_app.job_controls[[j for j in idle_app.jobs if j["status"] == "fila"][-1]["id"]]["item"][2] == 7.0
