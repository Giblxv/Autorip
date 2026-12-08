"""Pasta de erros no painel: listar e devolver à fila (sobrevive a reinício)."""
import json
import os
import shutil

import pytest

from tests.test_job_queue import idle_app  # noqa: F401  (fixture)
from tests.test_server import panel, request  # noqa: F401  (fixture)


def test_lista_e_devolve_com_largura(idle_app, sample_png):
    os.makedirs(idle_app.s.error_folder, exist_ok=True)
    shutil.copyfile(sample_png, os.path.join(idle_app.s.error_folder, "falhou.png"))
    with open(os.path.join(idle_app.s.error_folder, "notas.txt"), "w") as other:
        other.write("x")
    assert [f["name"] for f in idle_app.list_error_files()] == ["falhou.png"]
    job = idle_app.enqueue_error_file("falhou.png", "15")
    assert job["status"] == "fila" and idle_app.job_controls[job["id"]]["item"][2] == 15.0
    assert idle_app.list_error_files() == []
    assert os.path.isfile(os.path.join(idle_app.processing_folder, "falhou.png"))


@pytest.mark.parametrize("name", ["../segredo.png", "nao-existe.png", "notas.txt"])
def test_recusa_nomes_invalidos(idle_app, name):
    os.makedirs(idle_app.s.error_folder, exist_ok=True)
    with open(os.path.join(idle_app.s.error_folder, "notas.txt"), "w") as other:
        other.write("x")
    with pytest.raises(FileNotFoundError):
        idle_app.enqueue_error_file(name)


def test_endpoints(panel, app, sample_png):  # noqa: F811
    app.tokens.add("ef")
    assert request(panel, "/api/error-files")[0] == 401
    os.makedirs(app.s.error_folder, exist_ok=True)
    shutil.copyfile(sample_png, os.path.join(app.s.error_folder, "e.png"))
    status, body, _ = request(panel, "/api/error-files", headers={"X-Token": "ef"})
    assert status == 200 and [f["name"] for f in json.loads(body)] == ["e.png"]
    status, _, _ = request(panel, "/api/error-files/enqueue", method="POST",
                           data=b'{"name":"sumiu.png"}', headers={"X-Token": "ef"})
    assert status == 404
    status, body, _ = request(panel, "/api/error-files/enqueue", method="POST",
                              data=b'{"name":"e.png","width":"10"}', headers={"X-Token": "ef"})
    assert status == 202 and json.loads(body)["name"] == "e.png"
