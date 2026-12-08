"""Refazer uma arte concluída em outro tamanho: copia (o arquivo arquivado fica) e põe na fila."""
import json
import os
import shutil
import time

import pytest

from autorip import server
from tests.test_job_queue import drain, idle_app  # noqa: F401  (fixture)
from tests.test_server import panel, request  # noqa: F401  (fixture)


def _done(app, sample_png, name, age=0):
    os.makedirs(app.s.done_folder, exist_ok=True)
    path = os.path.join(app.s.done_folder, name)
    shutil.copyfile(sample_png, path)
    stamp = time.time() - age
    os.utime(path, (stamp, stamp))
    return path


def test_lista_mais_recentes_primeiro_e_com_limite(idle_app, sample_png, monkeypatch):
    _done(idle_app, sample_png, "velha.png", age=100)
    _done(idle_app, sample_png, "nova.png", age=1)
    assert [f["name"] for f in idle_app.list_done_files()] == ["nova.png", "velha.png"]
    assert [f["name"] for f in idle_app.list_done_files(limit=1)] == ["nova.png"]


def test_refaz_copiando_com_a_largura_nova(idle_app, sample_png):
    archived = _done(idle_app, sample_png, "logo.png")
    job = idle_app.redo_done_file("logo.png", "25")
    assert os.path.isfile(archived)                                  # o concluído continua lá
    assert job["status"] == "fila" and idle_app.job_controls[job["id"]]["item"][2] == 25.0
    staged = idle_app.job_controls[job["id"]]["item"][1]
    assert os.path.dirname(staged) == idle_app.processing_folder
    assert not [n for n in os.listdir(idle_app.processing_folder) if n.endswith(".part")]
    second = idle_app.redo_done_file("logo.png", "25")              # de novo: nome livre, sem sobrescrever
    assert idle_app.job_controls[second["id"]]["item"][1] != staged
    drain(idle_app)
    assert job["status"] == "pronto" and second["status"] == "pronto"


@pytest.mark.parametrize("name", ["../x.png", "nao-existe.png", "notas.txt"])
def test_recusa_nomes_invalidos(idle_app, name):
    os.makedirs(idle_app.s.done_folder, exist_ok=True)
    with open(os.path.join(idle_app.s.done_folder, "notas.txt"), "w") as other:
        other.write("x")
    with pytest.raises(FileNotFoundError):
        idle_app.redo_done_file(name)


def test_fila_cheia_nao_deixa_copia_para_tras(idle_app, sample_png, monkeypatch):
    _done(idle_app, sample_png, "a.png")
    monkeypatch.setattr(server, "MAX_PENDING_JOBS", 0)
    with pytest.raises(server.QueueFullError):
        idle_app.redo_done_file("a.png")
    assert not os.path.exists(idle_app.processing_folder) or not os.listdir(idle_app.processing_folder)


def test_endpoints(panel, app, sample_png):  # noqa: F811
    app.tokens.add("dn")
    assert request(panel, "/api/done-files")[0] == 401
    _done(app, sample_png, "d.png")
    status, body, _ = request(panel, "/api/done-files", headers={"X-Token": "dn"})
    assert status == 200 and [f["name"] for f in json.loads(body)] == ["d.png"]
    assert request(panel, "/api/done-files/redo", method="POST", data=b'{"name":"zz.png"}',
                   headers={"X-Token": "dn"})[0] == 404
    status, body, _ = request(panel, "/api/done-files/redo", method="POST", data=b'{"name":"d.png","width":"12"}',
                              headers={"X-Token": "dn"})
    assert status == 202


@pytest.mark.skipif(os.name == "nt", reason="o Windows não aceita ':' em nomes")
def test_refaz_pelo_nome_real(idle_app, sample_png):
    _done(idle_app, sample_png, "logo:v2.png")
    [item] = idle_app.list_done_files()
    assert item == {**item, "name": "logo_v2.png", "file": "logo:v2.png"}
    with pytest.raises(FileNotFoundError):
        idle_app.redo_done_file("logo_v2.png")
    assert idle_app.redo_done_file("logo:v2.png")["status"] == "fila"


def test_concluido_ordena_pela_hora_do_arquivamento(idle_app, sample_png):
    """Codex #151: uma arte antiga recém-processada aparece no topo, não perdida no fim da lista."""
    _done(idle_app, sample_png, "recente.png", age=10)
    old = os.path.join(idle_app.s.hot_folder, "antiga.png")
    shutil.copyfile(sample_png, old)
    os.utime(old, (1_000_000, 1_000_000))
    job = idle_app.enqueue(old, 3)
    drain(idle_app)
    assert job["status"] == "pronto"
    assert idle_app.list_done_files()[0]["name"] == "antiga.png"
