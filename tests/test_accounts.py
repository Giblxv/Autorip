"""Contas de operador: login salvo na pasta do programa, celular pelo QR, sair/trocar e índice."""
import json

import numpy as np
import pytest

from autorip import server
from autorip.accounts import Accounts
from autorip.config import LABEL_COLORS, Settings
from autorip.engine import Rip
from autorip.prt import read_rows
from tests.test_job_queue import drain, idle_app  # noqa: F401  (fixture)
from tests.test_server import panel, request  # noqa: F401  (fixture)


def post(base, path, payload, token=None):
    headers = {"X-Token": token} if token else None
    status, body, _ = request(base, path, method="POST", data=json.dumps(payload).encode(), headers=headers)
    return status, json.loads(body or b"{}")


def test_conta_salva_no_arquivo_sem_token_em_claro(tmp_path):
    path = tmp_path / "accounts.json"
    accounts = Accounts(str(path))
    accounts.create("  Gabriel ", "senha-forte")
    assert accounts.verify("gabriel", "senha-forte") == "Gabriel"
    assert accounts.verify("Gabriel", "errada!!") is None
    token = accounts.login("Gabriel")
    raw = path.read_text(encoding="utf-8")
    assert token not in raw and "senha-forte" not in raw
    reopened = Accounts(str(path))                     # programa reiniciado
    assert reopened.current() == "Gabriel" and reopened.resolve(token) == "Gabriel"
    assert reopened.issue() and reopened.resolve("0" * 64) is None


def test_nomes_repetidos_e_senha_curta_sao_recusados(tmp_path):
    accounts = Accounts(str(tmp_path / "accounts.json"))
    accounts.create("Thomas", "12345678")
    with pytest.raises(ValueError):
        accounts.create("THOMAS", "12345678")
    with pytest.raises(ValueError):
        accounts.create("Jhonatan", "curta")
    with pytest.raises(ValueError):
        accounts.create("   ", "12345678")


def test_trocar_de_conta_derruba_sessoes_da_anterior(tmp_path):
    accounts = Accounts(str(tmp_path / "accounts.json"))
    for name in ("Gabriel", "Thomas"):
        accounts.create(name, "12345678")
    pc = accounts.login("Gabriel")
    phone = accounts.issue()
    assert accounts.resolve(phone) == "Gabriel"
    assert accounts.logout() == "Gabriel"
    assert accounts.resolve(pc) is None and accounts.resolve(phone) is None and accounts.issue() is None
    other = accounts.login("Thomas")
    assert accounts.resolve(other) == "Thomas" and accounts.resolve(pc) is None


def test_arquivo_corrompido_nao_derruba_o_programa(tmp_path):
    path = tmp_path / "accounts.json"
    path.write_text("{nao e json", encoding="utf-8")
    accounts = Accounts(str(path))
    assert accounts.names() == [] and accounts.current() is None


def test_fluxo_completo_pelo_painel(panel, app):  # noqa: F811
    status, d = post(panel, "/api/account/auto", {})
    assert status == 401                                  # ninguém logou ainda
    status, d = post(panel, "/api/account/create", {"name": "Gabriel", "password": "12345678"})
    assert status == 200 and d["token"] and d["account"] == "Gabriel"
    first = d["token"]
    assert request(panel, "/api/settings", headers={"X-Token": first})[0] == 200
    # Sem login, ninguém cadastra a segunda conta.
    assert post(panel, "/api/account/create", {"name": "Thomas", "password": "12345678"})[0] == 401
    status, d = post(panel, "/api/account/create", {"name": "Thomas", "password": "12345678"}, first)
    assert status == 200 and d["accounts"] == ["Gabriel", "Thomas"] and "token" not in d
    # O computador reabre o programa e continua logado sem senha.
    status, d = post(panel, "/api/account/auto", {})
    assert status == 200 and d["account"] == "Gabriel"
    state = json.loads(request(panel, "/api/state", headers={"X-Token": d["token"]})[1])
    assert state["account"] == "Gabriel" and not state.get("locked")
    # Sair desloga tudo; a próxima pessoa entra com a própria conta.
    assert post(panel, "/api/account/logout", {}, first)[0] == 200
    assert request(panel, "/api/settings", headers={"X-Token": d["token"]})[0] == 401
    assert post(panel, "/api/account/auto", {})[0] == 401
    assert post(panel, "/api/account/login", {"name": "Thomas", "password": "errada!!"})[0] == 401
    status, d = post(panel, "/api/account/login", {"name": "thomas", "password": "12345678"})
    assert status == 200 and d["account"] == "Thomas"
    assert json.loads(request(panel, "/api/settings", headers={"X-Token": d["token"]})[1])["_account"] == "Thomas"


def test_primeira_conta_exige_senha_antiga_do_painel(panel, app):  # noqa: F811
    app.set_pass("senha-antiga")
    payload = {"name": "Gabriel", "password": "12345678"}
    assert post(panel, "/api/account/create", payload)[0] == 401
    status, d = post(panel, "/api/account/create", dict(payload, panel_password="senha-antiga"))
    assert status == 200 and d["account"] == "Gabriel"
    # Com contas cadastradas, a senha única antiga não abre mais sessão.
    assert post(panel, "/api/login", {"password": "senha-antiga"})[0] == 401
    assert post(panel, "/api/setpass", {"password": "senha-antiga", "new": "outra-senha"})[0] == 401


def test_sessao_automatica_so_no_proprio_computador(panel, app, monkeypatch):  # noqa: F811
    app.accounts.create("Gabriel", "12345678")
    app.accounts.login("Gabriel")
    monkeypatch.setattr(server.H, "_is_loopback_client", lambda self: False)
    status, d = post(panel, "/api/account/auto", {})
    assert status == 403 and "token" not in d


def test_qr_do_celular_leva_a_sessao_da_conta_do_pc(panel, app, monkeypatch):  # noqa: F811
    app.accounts.create("Gabriel", "12345678")
    token = app.accounts.login("Gabriel")
    monkeypatch.setattr(server, "_mobile_connection_url", lambda: "http://192.168.0.10:8765/")
    captured = {}
    real = server.segno.make_qr

    def spy(content, **kwargs):
        captured["content"] = content
        return real(content, **kwargs)

    monkeypatch.setattr(server.segno, "make_qr", spy)
    status, body, _ = request(panel, "/api/mobile/qr", headers={"X-Token": token})
    d = json.loads(body)
    assert status == 200 and d["paired"] and "pair=" not in d["url"]
    pairing = captured["content"].split("#pair=", 1)[1]
    assert app.accounts.resolve(pairing) == "Gabriel"     # o celular entra sem digitar senha


def test_indice_leva_a_conta_de_quem_enviou(idle_app, sample_png, monkeypatch):  # noqa: F811
    idle_app.accounts.create("Jhonatan", "12345678")
    idle_app.accounts.login("Jhonatan")
    seen = []

    def fake_process(path, out, *args, **kwargs):
        seen.append(idle_app.rip.label_operator)
        raise RuntimeError("parar aqui")

    monkeypatch.setattr(idle_app.rip, "process", fake_process)
    job = idle_app.enqueue(str(sample_png), 3)
    assert job["operator"] == "Jhonatan"
    drain(idle_app)
    assert seen == ["Jhonatan"]


def _labels(operator=""):
    s = Settings()
    rip = Rip(s)
    rip.label_operator = operator
    top = bot = int(round(s.margin_top_in * s.dpi_y))
    return rip._make_labels("arte.png", 10.0, 5.0, 2000, top, 50, bot)


@pytest.mark.parametrize("color", sorted(LABEL_COLORS))
def test_cor_do_indice_vai_para_os_canais_certos(color, sample_png, tmp_path):
    s = Settings(label_color=color)
    out = str(tmp_path / f"indice-{color}.prt")
    Rip(s).process(str(sample_png), out, 3)
    top = int(round(s.margin_top_in * s.dpi_y))
    margin = read_rows(out, 0, top)                       # topo: só o índice, sem arte
    inked = {s.channel_order[i] for i in range(4) if margin[i].any()}
    assert inked == set(LABEL_COLORS[color])
    assert not any(margin[i].any() for i in range(4, len(margin)))   # sem branco no índice


def test_indice_com_nome_e_mais_largo():
    plain = _labels()
    named = _labels("Gabriel")
    assert named[0][2].shape[1] > plain[0][2].shape[1]


def test_cor_invalida_recusada():
    with pytest.raises(ValueError):
        Settings(label_color="roxo").validate()
