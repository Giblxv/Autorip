"""Contas de operador: login salvo na pasta do programa, celular pelo QR, sair/trocar e índice."""
import json
import os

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


def test_conta_vai_para_o_relatorio_do_rip_e_do_impresso(idle_app, sample_png):  # noqa: F811
    """Ciclo 61: coluna Conta no CSV: quem enviou (RIP) e quem marcou impresso."""
    import csv
    import io
    import time as clock
    from autorip import report
    idle_app.accounts.create("Gabriel", "12345678")
    idle_app.accounts.create("Thomas", "12345678")
    idle_app.accounts.login("Gabriel")
    job = idle_app.enqueue(str(sample_png), 3)
    drain(idle_app)
    assert job["status"] == "pronto"
    idle_app.accounts.login("Thomas")                     # Thomas confere e marca impresso
    idle_app.mark_printed(os.path.basename(job["out"]))
    text = report.day_csv(idle_app.home, clock.strftime("%Y-%m-%d"))
    header, *rows = list(csv.reader(io.StringIO(text.lstrip("﻿")), delimiter=";"))
    assert header[-1] == "Conta"
    by_event = {row[1]: row[-1] for row in rows}
    assert by_event["RIP"] == "Gabriel" and by_event["Impresso"] == "Thomas"


def test_sem_conta_a_coluna_fica_vazia(tmp_path):
    from autorip import report
    report.record(str(tmp_path), "RIP", "a.png", now=0)
    text = report.day_csv(str(tmp_path), __import__("time").strftime("%Y-%m-%d", __import__("time").localtime(0)))
    assert text.splitlines()[1].endswith(";;")


def test_conta_vai_para_webhook_cartao_e_outbox(monkeypatch, tmp_path):
    from autorip import integrations
    sent = []
    monkeypatch.setattr(integrations, "_req", lambda url, payload=None, *a, **k: sent.append((url, payload)))
    settings = Settings(offline_mode=False, webhook_url="https://example.invalid/hook",
                        notion_token="N", notion_db="db", notion_base="https://example.invalid/notion")
    job = {"id": "j1", "name": "b.png", "out": "/x/b.PRT", "operator": "Jhonatan"}
    integrations.notify_done(settings, job, {"width_cm": 10, "height_cm": 5}, log=lambda m: None)
    hook = next(p for u, p in sent if u.endswith("/hook"))
    assert hook["operator"] == "Jhonatan"
    notion = next(p for u, p in sent if u.endswith("/pages"))
    assert "Conta: Jhonatan" in json.dumps(notion, ensure_ascii=False)
    integrations.outbox_add(str(tmp_path), job, {})
    assert integrations.outbox_load(str(tmp_path))[0]["job"]["operator"] == "Jhonatan"


def test_cartao_do_trabalho_mostra_a_conta():
    from pathlib import Path
    html = (Path(server.__file__).parent / "ui" / "index.html").read_text(encoding="utf-8")
    assert 'who.className="job-operator"' in html and '"👤 "+j.operator' in html


def test_trocar_a_propria_senha_exige_a_atual(panel, app):  # noqa: F811
    """Ciclo 63: a própria senha só muda com a atual; a sessão aberta continua valendo."""
    status, d = post(panel, "/api/account/create", {"name": "Gabriel", "password": "12345678"})
    token = d["token"]
    assert post(panel, "/api/account/password", {"new": "nova-senha"})[0] == 401          # sem login
    status, d = post(panel, "/api/account/password", {"current": "errada!!", "new": "nova-senha"}, token)
    assert status == 403                                   # 401 trancaria o painel de quem errou a senha
    assert post(panel, "/api/account/password", {"current": "12345678", "new": "curta"}, token)[0] == 400
    status, d = post(panel, "/api/account/password", {"current": "12345678", "new": "nova-senha"}, token)
    assert status == 200 and d["account"] == "Gabriel"
    assert app.accounts.verify("Gabriel", "12345678") is None and app.accounts.verify("Gabriel", "nova-senha")
    assert request(panel, "/api/settings", headers={"X-Token": token})[0] == 200


def test_redefinir_senha_esquecida_de_outra_conta(panel, app):  # noqa: F811
    status, d = post(panel, "/api/account/create", {"name": "Gabriel", "password": "12345678"})
    token = d["token"]
    post(panel, "/api/account/create", {"name": "Thomas", "password": "esqueci1"}, token)
    status, d = post(panel, "/api/account/password", {"name": "thomas", "new": "senha-nova"}, token)
    assert status == 200 and d["account"] == "Thomas"
    status, d = post(panel, "/api/account/login", {"name": "Thomas", "password": "senha-nova"})
    assert status == 200
    assert request(panel, "/api/settings", headers={"X-Token": token})[0] == 401   # Gabriel saiu ao Thomas entrar
    assert post(panel, "/api/account/password", {"name": "Ninguem", "new": "senha-nova"}, d["token"])[0] == 400


def test_set_password_grava_no_arquivo(tmp_path):
    path = tmp_path / "accounts.json"
    accounts = Accounts(str(path))
    accounts.create("Jhonatan", "12345678")
    accounts.set_password("jhonatan", "abcdefgh")
    raw = path.read_text(encoding="utf-8")
    assert "abcdefgh" not in raw
    assert Accounts(str(path)).verify("Jhonatan", "abcdefgh") == "Jhonatan"


def test_conta_acompanha_o_prt_ate_o_historico_de_impressos(idle_app, sample_png):  # noqa: F811
    """Ciclo 64: o .meta.json leva a conta de quem enviou; o histórico mostra e a busca encontra."""
    idle_app.accounts.create("Thomas", "12345678")
    idle_app.accounts.login("Thomas")
    job = idle_app.enqueue(str(sample_png), 3)
    drain(idle_app)
    assert job["status"] == "pronto"
    meta = json.loads(open(job["out"] + ".meta.json", encoding="utf-8").read())
    assert meta["operator"] == "Thomas"
    idle_app.mark_printed(os.path.basename(job["out"]))
    [row] = idle_app.list_printed()
    assert row["operator"] == "Thomas"


def test_sem_conta_o_historico_nao_ganha_campo(idle_app, sample_png):  # noqa: F811
    job = idle_app.enqueue(str(sample_png), 3)
    drain(idle_app)
    assert "operator" not in json.loads(open(job["out"] + ".meta.json", encoding="utf-8").read())
    idle_app.mark_printed(os.path.basename(job["out"]))
    assert "operator" not in idle_app.list_printed()[0]


def test_conta_invalida_no_meta_json_e_ignorada(tmp_path):
    prt = tmp_path / "a.PRT"
    for raw in ('{"operator": 5}', '{"operator": "' + "x" * 80 + '"}', "nao é json", '{"operator": "  "}'):
        (tmp_path / "a.PRT.meta.json").write_text(raw, encoding="utf-8")
        assert server.App._read_output_operator(str(prt)) == ""
    (tmp_path / "a.PRT.meta.json").write_text('{"operator": " Jhonatan  Silva "}', encoding="utf-8")
    assert server.App._read_output_operator(str(prt)) == "Jhonatan Silva"


def test_marcador_de_recuperacao_leva_a_conta():
    assert server._marker_operator({"operator": "Gabriel"}) == "Gabriel"
    assert server._marker_operator({"operator": 7}) == ""
    assert server._marker_operator({}) == ""


def test_historico_mostra_e_busca_pela_conta():
    from pathlib import Path
    html = (Path(server.__file__).parent / "ui" / "index.html").read_text(encoding="utf-8")
    assert '${item.operator?` · 👤 ${item.operator}`:""}' in html
    assert '(item.name+" "+(item.note||"")+" "+(item.operator||"")).toLowerCase()' in html


def test_revoke_others_mantem_so_quem_clicou(tmp_path):
    """Ciclo 65: celular perdido — os outros aparelhos saem, quem clicou fica."""
    path = tmp_path / "accounts.json"
    accounts = Accounts(str(path))
    accounts.create("Gabriel", "12345678")
    pc = accounts.login("Gabriel")
    phones = [accounts.issue() for _ in range(3)]
    assert accounts.revoke_others(pc) == 3
    assert accounts.resolve(pc) == "Gabriel" and all(accounts.resolve(p) is None for p in phones)
    assert Accounts(str(path)).session_count() == 1          # gravado no arquivo
    assert accounts.revoke_others(pc) == 0 and accounts.current() == "Gabriel"


def test_session_tokens_keep_only():
    tokens = server.SessionTokens()
    for name in ("a", "b", "c"):
        tokens.add(name)
    assert tokens.keep_only("b") == 2 and "b" in tokens and "a" not in tokens
    assert tokens.keep_only("x") == 1 and len(tokens) == 0


def test_desconectar_outros_aparelhos_pelo_painel(panel, app):  # noqa: F811
    status, d = post(panel, "/api/account/create", {"name": "Gabriel", "password": "12345678"})
    pc = d["token"]
    phone = app.accounts.issue()
    assert post(panel, "/api/account/disconnect-others", {})[0] == 401
    status, d = post(panel, "/api/account/disconnect-others", {}, pc)
    assert status == 200 and d["removed"] == 1
    assert request(panel, "/api/settings", headers={"X-Token": phone})[0] == 401
    status, body, _ = request(panel, "/api/settings", headers={"X-Token": pc})
    assert status == 200 and json.loads(body)["_account"] == "Gabriel" and app.accounts.current() == "Gabriel"


def test_botao_desconectar_outros_so_com_mais_de_um_aparelho():
    from pathlib import Path
    html = (Path(server.__file__).parent / "ui" / "index.html").read_text(encoding="utf-8")
    assert '$("dropOthers").style.display=d._sessions>1?"":"none"' in html
    assert 'api("/api/account/disconnect-others"' in html


def test_aparelhos_ativos_nao_contam_sessoes_antigas_do_pc(tmp_path):
    """Ciclo 66: cada abertura do PC cria uma sessão; só as usadas há pouco contam como conectadas."""
    now = [1000.0]
    accounts = Accounts(str(tmp_path / "accounts.json"), clock=lambda: now[0])
    accounts.create("Gabriel", "12345678")
    old_pcs = [accounts.login("Gabriel")] + [accounts.issue() for _ in range(4)]   # 5 aberturas antigas
    now[0] += 3600
    pc, phone = accounts.issue(), accounts.issue()
    assert accounts.session_count() == 7 and accounts.active_count() == 2
    now[0] += 9 * 60
    accounts.resolve(phone)                                  # celular segue consultando o estado
    now[0] += 2 * 60
    assert accounts.active_count() == 1                      # o PC parou há 11 min
    accounts.resolve(old_pcs[0])                             # sessão antiga reaberta volta a contar
    assert accounts.active_count() == 2
    accounts.revoke_others(phone)
    assert accounts.active_count() == 1 and accounts.session_count() == 1
    reopened = Accounts(str(tmp_path / "accounts.json"), clock=lambda: now[0])
    assert reopened.active_count() == 0 and reopened.session_count() == 1   # atividade é só em memória


def test_configuracoes_mostram_ativos_e_salvas(panel, app):  # noqa: F811
    status, d = post(panel, "/api/account/create", {"name": "Gabriel", "password": "12345678"})
    for _ in range(3):
        app.accounts.issue()
    app.accounts._seen.clear()
    status, body, _ = request(panel, "/api/settings", headers={"X-Token": d["token"]})
    data = json.loads(body)
    assert status == 200 and data["_sessions"] == 4 and data["_active"] == 1


def test_texto_de_aparelhos_no_painel():
    from pathlib import Path
    html = (Path(server.__file__).parent / "ui" / "index.html").read_text(encoding="utf-8")
    assert "sessionText(d._active??d._sessions,d._sessions)" in html
    assert 'sessão salva":"sessões salvas"' in html
