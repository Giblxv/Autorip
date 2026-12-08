"""Ativação manual: segurar trabalhos novos, liberar um ou todos, parar a fila."""
import json
import os

import pytest

from autorip import server
from test_job_queue import drain, idle_app, source  # noqa: F401 - fixture
from test_server import panel, request  # noqa: F401 - fixture


def prts(app):
    return [name for name in os.listdir(app.s.output_folder) if name.endswith(".PRT")]


def test_trabalho_novo_fica_segurado_ate_liberar(idle_app, sample_png):  # noqa: F811
    idle_app.s.hold_new_jobs = True
    job = idle_app.enqueue(source(idle_app, sample_png))
    assert job["status"] == "pausado" and job["held"] and "Liberar" in job["error"]
    assert idle_app.q.empty()
    drain(idle_app)
    assert prts(idle_app) == []                       # nada processado sem liberar
    released = idle_app.control_job(job["id"], "resume")
    assert released["status"] == "fila" and "held" not in job and job["error"] == ""
    drain(idle_app)
    assert job["status"] == "pronto" and len(prts(idle_app)) == 1


def test_desligado_processa_como_antes(idle_app, sample_png):  # noqa: F811
    assert idle_app.s.hold_new_jobs is False
    job = idle_app.enqueue(source(idle_app, sample_png))
    assert job["status"] == "fila" and "held" not in job and idle_app.q.qsize() == 1


def test_liberar_tudo_e_parar_fila(idle_app, sample_png):  # noqa: F811
    idle_app.s.hold_new_jobs = True
    jobs = [idle_app.enqueue(source(idle_app, sample_png, f"a{i}.png")) for i in range(3)]
    idle_app.control_job(jobs[2]["id"], "cancel")
    assert idle_app.control_queue("resume_all") == {"action": "resume_all", "changed": 2}
    assert [job["status"] for job in jobs] == ["fila", "fila", "cancelando"]
    assert idle_app.control_queue("pause_all")["changed"] == 2
    assert [job["status"] for job in jobs[:2]] == ["pausado", "pausado"]
    assert idle_app.control_queue("pause_all")["changed"] == 0      # nada mais a parar
    drain(idle_app)
    assert prts(idle_app) == [] and jobs[2]["status"] == "cancelado"
    assert idle_app.control_queue("resume_all")["changed"] == 2
    drain(idle_app)
    assert [job["status"] for job in jobs[:2]] == ["pronto", "pronto"] and len(prts(idle_app)) == 2
    with pytest.raises(ValueError):
        idle_app.control_queue("explode")


def test_endpoint_da_fila_inteira(panel, app):  # noqa: F811
    app.tokens.add("q")
    headers = {"X-Token": "q"}
    assert request(panel, "/api/jobs/control-all", "POST", b'{"action":"pause_all"}')[0] == 401
    status, body, _ = request(panel, "/api/jobs/control-all", "POST", b'{"action":"pause_all"}', headers)
    assert status == 200 and json.loads(body) == {"action": "pause_all", "changed": 0}
    assert request(panel, "/api/jobs/control-all", "POST", b'{"action":"x"}', headers)[0] == 400


def test_configuracao_e_painel():
    from pathlib import Path
    from autorip.config import Settings
    with pytest.raises(ValueError):
        Settings(hold_new_jobs="sim").validate()
    html = (Path(__file__).resolve().parents[1] / "autorip/ui/index.html").read_text(encoding="utf-8")
    assert '"hold_new_jobs"' in html and "controlQueue('pause_all')" in html and "▶ Liberar tudo" in html
    assert 'j.held?"▶ Liberar"' in html
