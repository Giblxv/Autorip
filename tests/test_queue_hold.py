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
    assert 'j.held?"▶ Liberar"' in html and '"aguardando liberação"' in html


def test_reordenar_muda_a_ordem_do_rip(idle_app, sample_png, monkeypatch):  # noqa: F811
    jobs = [idle_app.enqueue(source(idle_app, sample_png, f"o{i}.png")) for i in range(4)]
    assert idle_app.move_job(jobs[3]["id"], "top")["position"] == 1
    assert idle_app.move_job(jobs[0]["id"], "down")["position"] == 3
    assert idle_app.move_job(jobs[2]["id"], "up")["position"] == 3      # [3, 1, 2, 0]
    assert idle_app.move_job(jobs[3]["id"], "up")["position"] == 1       # já no topo
    assert idle_app.move_job(jobs[0]["id"], "down")["position"] == 4     # já no fim
    expected = [jobs[3], jobs[1], jobs[2], jobs[0]]
    assert [job["id"] for job in idle_app.jobs] == [job["id"] for job in expected]
    order = []
    original = idle_app.rip.process
    monkeypatch.setattr(idle_app.rip, "process",
                        lambda path, *a, **k: (order.append(os.path.basename(path)), original(path, *a, **k))[1])
    drain(idle_app)
    assert order == ["o3.png", "o1.png", "o2.png", "o0.png"]


def test_reordenar_ignora_pausados_e_itens_obsoletos(idle_app, sample_png):  # noqa: F811
    jobs = [idle_app.enqueue(source(idle_app, sample_png, f"p{i}.png")) for i in range(3)]
    idle_app.control_job(jobs[0]["id"], "pause")          # item continua no deque, sem valer
    with pytest.raises(ValueError, match="aguardando"):
        idle_app.move_job(jobs[0]["id"], "top")
    moved = idle_app.move_job(jobs[2]["id"], "top")
    assert moved["position"] == 1 and moved["waiting"] == 2
    assert idle_app.q.qsize() == 3                         # obsoleto preservado no lugar
    with pytest.raises(ValueError):
        idle_app.move_job(jobs[1]["id"], "sideways")
    drain(idle_app)
    assert [job["status"] for job in jobs] == ["pausado", "pronto", "pronto"]


def test_endpoint_de_mover(panel, app):  # noqa: F811
    app.tokens.add("m")
    assert request(panel, "/api/jobs/move", "POST", b'{"id":"x","where":"top"}')[0] == 401
    status, body, _ = request(panel, "/api/jobs/move", "POST", b'{"id":"x","where":"top"}', {"X-Token": "m"})
    assert status == 400 and "aguardando" in json.loads(body)["error"]


def test_estado_mostra_posicao_na_espera(panel, app, sample_png, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app, "_schedule_job", lambda control: control.update(queued=True) or app.q.put(control["item"]))
    with app.lock:
        app.q = __import__("queue").Queue()                       # worker real não consome esta fila
    jobs = [app.enqueue(os.path.join(app.processing_folder, f"s{i}.png")) for i in range(3)]
    app.move_job(jobs[2]["id"], "top")
    app.tokens.add("s")
    state = json.loads(request(panel, "/api/state", headers={"X-Token": "s"})[1])
    positions = {job["name"]: job.get("position") for job in state["jobs"]}
    assert positions == {"s2.png": 1, "s0.png": 2, "s1.png": 3}


def _at(day, hhmm):
    import time
    hour, minute = map(int, hhmm.split(":"))
    return time.localtime(time.mktime((2026, 12, day, hour, minute, 0, 0, 0, -1)))


def test_liberacao_programada(idle_app, sample_png):  # noqa: F811
    idle_app.s.hold_new_jobs = True
    idle_app.s.hold_release_time = "22:30"
    held = idle_app.enqueue(source(idle_app, sample_png, "h1.png"))
    manual = idle_app.enqueue(source(idle_app, sample_png, "h2.png"))
    manual.pop("held")                                         # pausa manual: não libera
    assert idle_app._scheduled_release(_at(8, "23:00")) == 0   # primeira verificação: nada
    assert idle_app._scheduled_release(_at(8, "23:05")) == 0   # já passou: não repete
    assert idle_app._scheduled_release(_at(9, "22:29")) == 0
    assert idle_app._scheduled_release(_at(9, "22:30")) == 1   # cruzou o horário
    assert held["status"] == "fila" and manual["status"] == "pausado"
    assert idle_app._scheduled_release(_at(9, "22:31")) == 0
    third = idle_app.enqueue(source(idle_app, sample_png, "h3.png"))
    assert idle_app._scheduled_release(_at(10, "22:40")) == 1  # passou de madrugada → hoje 22:40
    assert third["status"] == "fila"
    idle_app.s.hold_release_time = ""
    assert idle_app._scheduled_release(_at(11, "22:30")) == 0


def test_horario_validado():
    from autorip.config import Settings
    for bad in ("24:00", "7:30", "22h30", 2230):
        with pytest.raises(ValueError):
            Settings(hold_release_time=bad).validate()


def test_mover_trabalho_que_o_worker_acabou_de_pegar(idle_app, sample_png):  # noqa: F811
    job = idle_app.enqueue(source(idle_app, sample_png, "r.png"))
    idle_app.q.get_nowait()                     # worker pegou, ainda sem marcar "processando"
    with pytest.raises(ValueError, match="começando"):
        idle_app.move_job(job["id"], "top")
