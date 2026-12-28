"""Regras do journal comuns aos três caminhos de RIP e login exigido por padrão nas rotas."""
import os

import pytest

from autorip import journal, server
from tests.test_job_queue import drain, idle_app, source  # noqa: F401


@pytest.mark.parametrize("move", [True, False])
def test_painel_nao_publica_prt_se_a_arte_mudar_durante_o_rip(idle_app, sample_png, monkeypatch, move):  # noqa: F811
    path = source(idle_app, sample_png)
    render = idle_app.rip._render

    def altered(*args, **kwargs):
        result = render(*args, **kwargs)
        with open(path, "ab") as target:
            target.write(b"alteracao durante o RIP")
        return result

    monkeypatch.setattr(idle_app.rip, "_render", altered)
    job = idle_app.enqueue(path, 2.54, move_to_done=move)
    drain(idle_app)
    assert job["status"] == "erro"
    assert "mudou durante o RIP" in job["error"]
    assert not [name for name in os.listdir(idle_app.s.output_folder) if name.lower().endswith(".prt")]


@pytest.mark.parametrize("phase, digest, output, expected, changed", [
    ("processing", "a" * 64, "x.PRT", "success", True),
    ("processing", "a" * 64, None, "error", True),
    ("error", "a" * 64, "x.PRT", "success", True),
    ("error", None, None, "error", False),
    ("success", "a" * 64, "x.PRT", "success", False),
    ("success", "a" * 64, None, "error", True),
])
def test_reconcile_decide_pelo_prt_do_journal(phase, digest, output, expected, changed):
    marker = {"phase": phase, "output_sha256": digest}
    assert journal.reconcile(marker, output) is changed
    assert marker["phase"] == expected


def test_rotas_sem_login_sao_somente_as_que_abrem_sessao_ou_identificam_o_painel():
    assert server.H.PUBLIC_GET == {"/api/state", "/api/brand-logo"}
    assert server.H.PUBLIC_POST == {"/api/account/auto", "/api/account/login", "/api/account/create",
                                    "/api/login", "/api/setpass"}
