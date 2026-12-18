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
    # Logado, ainda precisa confirmar com a própria senha (sessão esquecida não basta).
    assert post(panel, "/api/account/create", {"name": "Thomas", "password": "12345678"}, first)[0] == 403
    status, d = post(panel, "/api/account/create",
                     {"name": "Thomas", "password": "12345678", "current": "12345678"}, first)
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


def test_primeira_conta_exige_senha_antiga_do_painel(panel, app, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server.H, "_is_loopback_client", lambda self: False)   # pela rede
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
    """Ciclo 63: a própria senha só muda com a atual; quem trocou continua logado."""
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
    post(panel, "/api/account/create", {"name": "Thomas", "password": "esqueci1", "current": "12345678"}, token)
    # Redefinir a senha esquecida de outra conta pede a senha de quem está logado.
    assert post(panel, "/api/account/password", {"name": "thomas", "new": "senha-nova"}, token)[0] == 403
    status, d = post(panel, "/api/account/password",
                     {"name": "thomas", "new": "senha-nova", "current": "12345678"}, token)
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


# ---- revisão das contas (v0.8.108) ----

@pytest.mark.parametrize("content", [b'{"accounts": 5}', b'{"accounts": "x"}',
                                     b'[]', b'null', b'{"accounts": [', b'\xff\xfe lixo'])
def test_accounts_json_estragado_nao_derruba_e_guarda_copia(tmp_path, content):
    path = tmp_path / "accounts.json"
    path.write_bytes(content)
    accounts = Accounts(str(path))                           # não levanta exceção
    assert accounts.names() == [] and accounts.load_error and not accounts.read_only
    backups = list(tmp_path.glob("accounts.json.corrompido-*"))
    assert len(backups) == 1 and backups[0].read_bytes() == content
    accounts.create("Gabriel", "12345678")                   # recomeça; o original segue na cópia
    assert accounts.load_error is None and Accounts(str(path)).names() == ["Gabriel"]


def test_campo_com_tipo_errado_e_ignorado_sem_perder_contas(tmp_path):
    path = tmp_path / "accounts.json"
    accounts = Accounts(str(path))
    accounts.create("Gabriel", "12345678")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["current"], data["sessions"] = ["Gabriel"], [1]       # antes: TypeError ao abrir o programa
    path.write_text(json.dumps(data), encoding="utf-8")
    reopened = Accounts(str(path))
    assert reopened.names() == ["Gabriel"] and reopened.current() is None and reopened.load_error is None


def test_accounts_json_ilegivel_fica_so_leitura(tmp_path, monkeypatch):
    path = tmp_path / "accounts.json"
    path.mkdir()                                              # abrir dá OSError (IsADirectory/Permission)
    monkeypatch.setattr("autorip.accounts.time.sleep", lambda seconds: None)
    accounts = Accounts(str(path))
    assert accounts.read_only and "não pôde ser lido" in accounts.load_error
    from autorip.accounts import AccountsReadOnly
    with pytest.raises(AccountsReadOnly):
        accounts.create("Gabriel", "12345678")
    assert path.is_dir()                                      # nada gravado por cima


def test_falha_ao_gravar_desfaz_a_mudanca_na_memoria(tmp_path, monkeypatch):
    accounts = Accounts(str(tmp_path / "accounts.json"))
    accounts.create("Gabriel", "12345678")
    pc = accounts.login("Gabriel")
    phone = accounts.issue()

    def broken():
        raise OSError("disco cheio")

    monkeypatch.setattr(accounts, "_save", broken)
    with pytest.raises(OSError):
        accounts.logout()
    with pytest.raises(OSError):
        accounts.revoke_others(pc)
    with pytest.raises(OSError):
        accounts.set_password("Gabriel", "outra-senha")
    with pytest.raises(OSError):
        accounts.create("Thomas", "12345678")
    # memória igual ao disco: nada "valeu até reiniciar"
    assert accounts.current() == "Gabriel" and accounts.resolve(phone) == "Gabriel"
    assert accounts.verify("Gabriel", "12345678") and accounts.names() == ["Gabriel"]


def test_contas_corrompidas_primeiro_acesso_so_no_pc(panel, app, monkeypatch, tmp_path):  # noqa: F811
    broken = tmp_path / "accounts.json"
    broken.write_text("{quebrado", encoding="utf-8")
    app.accounts = Accounts(str(broken))
    status, body, _ = request(panel, "/api/state")
    assert json.loads(body)["accounts_error"]
    assert post(panel, "/api/login", {"password": "qualquer"})[0] == 401     # senha antiga não volta a valer
    monkeypatch.setattr(server.H, "_is_loopback_client", lambda self: False)
    assert post(panel, "/api/account/create", {"name": "Intruso", "password": "12345678"})[0] == 403
    monkeypatch.setattr(server.H, "_is_loopback_client", lambda self: True)
    status, d = post(panel, "/api/account/create", {"name": "Gabriel", "password": "12345678"})
    assert status == 200 and d["token"]


def test_contas_so_leitura_respondem_503(panel, app, monkeypatch, tmp_path):  # noqa: F811
    folder = tmp_path / "accounts.json"
    folder.mkdir()
    monkeypatch.setattr("autorip.accounts.time.sleep", lambda seconds: None)
    app.accounts = Accounts(str(folder))
    status, d = post(panel, "/api/account/create", {"name": "Gabriel", "password": "12345678"})
    assert status == 503 and "Feche e abra o AutoRIP" in d["error"]


def test_nome_com_caractere_invisivel_nao_pula_a_senha_atual(panel, app):  # noqa: F811
    status, d = post(panel, "/api/account/create", {"name": "Gabriel", "password": "12345678"})
    token = d["token"]
    for disguised in ("Gabriel​", " gabriel ", "GABRIEL\t"):
        status, _ = post(panel, "/api/account/password", {"name": disguised, "new": "senha-nova"}, token)
        assert status == 403
    assert app.accounts.verify("Gabriel", "12345678")
    assert post(panel, "/api/account/password", {"name": "Ninguém", "new": "senha-nova"}, token)[0] == 400


def test_qr_vale_dez_minutos_ate_ser_usado(tmp_path):
    now = [1000.0]
    accounts = Accounts(str(tmp_path / "accounts.json"), clock=lambda: now[0])
    accounts.create("Gabriel", "12345678")
    accounts.login("Gabriel")
    forgotten, used = accounts.issue(pending=True), accounts.issue(pending=True)
    now[0] += 5 * 60
    assert accounts.resolve(used) == "Gabriel"               # escaneado a tempo: vira sessão normal
    now[0] += 6 * 60
    assert accounts.resolve(forgotten) is None               # foto velha do QR não entra
    now[0] += 20 * 24 * 3600
    assert accounts.resolve(used) == "Gabriel"               # o celular pareado continua logado
    reopened = Accounts(str(tmp_path / "accounts.json"), clock=lambda: now[0])
    assert reopened.resolve(used) == "Gabriel" and reopened.session_count() == 2


def test_limite_de_sessoes_tira_a_menos_usada(tmp_path):
    from autorip.accounts import MAX_SESSIONS
    now = [1000.0]
    accounts = Accounts(str(tmp_path / "accounts.json"), clock=lambda: now[0])
    accounts.create("Gabriel", "12345678")
    pc = accounts.login("Gabriel", pc=True)
    for _ in range(MAX_SESSIONS):
        now[0] += 1
        accounts.resolve(pc)                                 # o painel do PC segue em uso
        accounts.issue(pending=True)                         # QRs abertos e nunca escaneados
    assert accounts.resolve(pc) == "Gabriel" and accounts.session_count() == MAX_SESSIONS


def test_recarregar_o_pc_conta_como_um_aparelho(tmp_path):
    accounts = Accounts(str(tmp_path / "accounts.json"))
    accounts.create("Gabriel", "12345678")
    accounts.login("Gabriel", pc=True)
    accounts.issue(pc=True)                                  # recarga da página no PC
    assert accounts.active_count() == 1
    accounts.issue()                                         # um celular
    assert accounts.active_count() == 2 and accounts.session_count() == 3


def test_remover_conta_pelo_painel(panel, app):  # noqa: F811
    status, d = post(panel, "/api/account/create", {"name": "Gabriel", "password": "12345678"})
    token = d["token"]
    post(panel, "/api/account/create", {"name": "Thomas", "password": "12345678", "current": "12345678"}, token)
    assert post(panel, "/api/account/remove", {"name": "Thomas"})[0] == 401
    assert post(panel, "/api/account/remove", {"name": "Thomas"}, token)[0] == 403     # falta a senha atual
    mine = {"current": "12345678"}
    assert post(panel, "/api/account/remove", dict(mine, name="Gabriel"), token)[0] == 400   # a logada fica
    assert request(panel, "/api/settings", headers={"X-Token": token})[0] == 200
    status, d = post(panel, "/api/account/remove", dict(mine, name="thomas"), token)
    assert status == 200 and d["accounts"] == ["Gabriel"]
    assert post(panel, "/api/account/login", {"name": "Thomas", "password": "12345678"})[0] == 401
    assert Accounts(app.accounts.path).names() == ["Gabriel"]


def test_login_de_conta_tem_limite_de_tentativas(panel, app):  # noqa: F811
    app.accounts.create("Gabriel", "12345678")
    codes = [post(panel, "/api/account/login", {"name": "Gabriel", "password": "errada!!"})[0] for _ in range(5)]
    assert codes == [401] * 5
    status, d = post(panel, "/api/account/login", {"name": "Gabriel", "password": "12345678"})
    assert status == 429 and "token" not in d                # nem a senha certa passa durante o bloqueio


def test_entrar_e_sair_derrubam_sessoes_da_senha_antiga(panel, app):  # noqa: F811
    app.accounts.create("Gabriel", "12345678")
    with app.lock:
        app.tokens.add("a" * 64)
    status, d = post(panel, "/api/account/login", {"name": "Gabriel", "password": "12345678"})
    assert request(panel, "/api/settings", headers={"X-Token": "a" * 64})[0] == 401
    with app.lock:
        app.tokens.add("b" * 64)
    assert post(panel, "/api/account/logout", {}, d["token"])[0] == 200
    assert request(panel, "/api/settings", headers={"X-Token": "b" * 64})[0] == 401


def test_qr_sem_conta_nao_leva_sessao(panel, app, monkeypatch):  # noqa: F811
    with app.lock:
        app.tokens.add("c" * 64)
    monkeypatch.setattr(server, "_mobile_connection_url", lambda: "http://192.168.0.10:8765/")
    captured = {}
    real = server.segno.make_qr

    def spy(content, **kwargs):
        captured["content"] = content
        return real(content, **kwargs)

    monkeypatch.setattr(server.segno, "make_qr", spy)
    status, body, _ = request(panel, "/api/mobile/qr", headers={"X-Token": "c" * 64})
    assert status == 200 and json.loads(body)["paired"] is False
    assert "#pair=" not in captured["content"] and app.accounts.session_count() == 0


def test_celular_nao_perde_o_pareamento_por_falha_de_rede():
    from pathlib import Path
    html = (Path(server.__file__).parent / "ui" / "index.html").read_text(encoding="utf-8")
    assert "(!r.ok&&r.status!==401&&!r.stale)){rememberSession(candidate)" in html
    assert "accountsError=d.accounts_error||\"\"" in html


def test_sessao_esquecida_nao_toma_as_outras_contas(panel, app):  # noqa: F811
    """Celular esquecido logado como Gabriel: sem a senha dele, não troca a senha do Thomas
    (o que permitiria entrar como Thomas e depois trocar a do Gabriel)."""
    status, d = post(panel, "/api/account/create", {"name": "Gabriel", "password": "12345678"})
    pc = d["token"]
    post(panel, "/api/account/create", {"name": "Thomas", "password": "thomas-01", "current": "12345678"}, pc)
    phone = app.accounts.issue()
    for payload in ({"name": "Thomas", "new": "invasor-1"},
                    {"name": "Thomas", "new": "invasor-1", "current": "chute-123"},
                    {"name": "Invasor", "password": "invasor-1"},
                    {"name": "Invasor", "password": "invasor-1", "current": ""}):
        path = "/api/account/password" if "new" in payload else "/api/account/create"
        assert post(panel, path, payload, phone)[0] == 403
    assert post(panel, "/api/account/remove", {"name": "Thomas"}, phone)[0] == 403
    assert app.accounts.verify("Thomas", "thomas-01") == "Thomas"
    assert app.accounts.names() == ["Gabriel", "Thomas"]
    assert request(panel, "/api/settings", headers={"X-Token": phone})[0] == 200   # 403 não tranca o painel


def test_trocar_a_propria_senha_desconecta_os_outros_aparelhos(panel, app):  # noqa: F811
    status, d = post(panel, "/api/account/create", {"name": "Gabriel", "password": "12345678"})
    pc = d["token"]
    phone = app.accounts.issue()
    with app.lock:
        app.tokens.add("d" * 64)                              # sessão da senha antiga do painel
    status, d = post(panel, "/api/account/password", {"current": "12345678", "new": "nova-senha"}, pc)
    assert status == 200 and d["removed"] == 2
    assert request(panel, "/api/settings", headers={"X-Token": phone})[0] == 401
    assert request(panel, "/api/settings", headers={"X-Token": "d" * 64})[0] == 401
    assert request(panel, "/api/settings", headers={"X-Token": pc})[0] == 200
    assert Accounts(app.accounts.path).session_count() == 1   # gravado no arquivo


def test_redefinir_senha_de_outra_conta_nao_derruba_os_aparelhos(panel, app):  # noqa: F811
    status, d = post(panel, "/api/account/create", {"name": "Gabriel", "password": "12345678"})
    pc = d["token"]
    post(panel, "/api/account/create", {"name": "Thomas", "password": "esqueci1", "current": "12345678"}, pc)
    phone = app.accounts.issue()
    status, d = post(panel, "/api/account/password",
                     {"name": "Thomas", "new": "senha-nova", "current": "12345678"}, pc)
    assert status == 200 and d["removed"] == 0
    assert request(panel, "/api/settings", headers={"X-Token": phone})[0] == 200


def test_sessao_sem_uso_por_30_dias_expira(tmp_path):
    from autorip.accounts import IDLE_SECONDS
    now = [1000.0]
    path = str(tmp_path / "accounts.json")
    accounts = Accounts(path, clock=lambda: now[0])
    accounts.create("Gabriel", "12345678")
    pc = accounts.login("Gabriel", pc=True)
    forgotten = accounts.issue()
    for _ in range(40):                                       # o PC usa todo dia; o celular ficou na gaveta
        now[0] += 24 * 3600
        assert accounts.resolve(pc) == "Gabriel"
    assert accounts.resolve(forgotten) is None
    assert accounts.session_count() == 1                      # a sessão vencida sai do arquivo
    # O último uso vai para o arquivo: reabrir o programa não zera o prazo.
    now[0] += IDLE_SECONDS - 3600
    reopened = Accounts(path, clock=lambda: now[0])
    assert reopened.resolve(pc) == "Gabriel"
    now[0] += IDLE_SECONDS + 1
    assert Accounts(path, clock=lambda: now[0]).resolve(pc) is None


def test_sessao_antiga_sem_ultimo_uso_conta_desde_a_criacao(tmp_path):
    """accounts.json gravado por versões anteriores não tem "last": vale a criação."""
    from autorip.accounts import IDLE_SECONDS, _token_digest
    path = tmp_path / "accounts.json"
    accounts = Accounts(str(path), clock=lambda: 1000.0)
    accounts.create("Gabriel", "12345678")
    token = accounts.login("Gabriel")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert "last" not in data["sessions"][_token_digest(token)]
    data["sessions"][_token_digest(token)]["last"] = "texto"   # campo estragado é ignorado
    path.write_text(json.dumps(data), encoding="utf-8")
    later = Accounts(str(path), clock=lambda: 1000.0 + IDLE_SECONDS + 1)
    assert later.resolve(token) is None


def test_painel_pede_a_senha_atual_para_mudar_contas():
    from pathlib import Path
    body = (Path(server.__file__).parent / "ui" / "index.html").read_text(encoding="utf-8")
    assert 'body:JSON.stringify({name,password,current})' in body
    assert 'body:JSON.stringify({name,current})' in body
    assert "não precisa da atual" not in body
    script = (Path(server.__file__).parent / "ui" / "mobile-connect.js").read_text(encoding="utf-8")
    assert "não compartilhe a imagem" in script and "tokens continuam fora do QR" not in script


def test_senha_antiga_do_painel_e_opcional_no_proprio_pc(panel, app):  # noqa: F811
    """17/12: no computador do AutoRIP o primeiro acesso não pede a senha antiga do painel."""
    app.set_pass("senha-antiga")
    status, d = post(panel, "/api/account/create", {"name": "Gabriel", "password": ""})
    assert status == 200 and d["account"] == "Gabriel"


def test_conta_sem_senha(tmp_path):
    accounts = Accounts(str(tmp_path / "accounts.json"))
    accounts.create("Gabriel", "")
    accounts.create("Thomas", None)
    assert not accounts.has_password("gabriel") and not accounts.has_password("Thomas")
    assert accounts.verify("Gabriel", "") == "Gabriel" and accounts.verify("Gabriel", "qualquer1") is None
    with pytest.raises(ValueError):
        accounts.create("Jhonatan", "curta")             # com senha, ainda pelo menos 8
    accounts.set_password("Gabriel", "12345678")
    assert accounts.has_password("Gabriel") and accounts.verify("Gabriel", "") is None
    accounts.set_password("Gabriel", "")                 # em branco tira a senha
    reloaded = Accounts(str(tmp_path / "accounts.json"))
    assert reloaded.names() == ["Gabriel", "Thomas"] and reloaded.verify("Gabriel", "") == "Gabriel"
    assert reloaded.has_password("Ninguem")


def test_conta_sem_senha_entra_so_no_pc(panel, app, monkeypatch):  # noqa: F811
    status, d = post(panel, "/api/account/create", {"name": "Gabriel", "password": ""})
    assert status == 200
    post(panel, "/api/account/logout", {}, d["token"])
    status, d = post(panel, "/api/account/login", {"name": "Gabriel", "password": ""})
    assert status == 200 and d["token"]
    monkeypatch.setattr(server.H, "_is_loopback_client", lambda self: False)
    status, d = post(panel, "/api/account/login", {"name": "Gabriel", "password": ""})
    assert status == 403 and "token" not in d


def test_conta_sem_senha_muda_contas_so_no_pc(panel, app, monkeypatch):  # noqa: F811
    status, d = post(panel, "/api/account/create", {"name": "Gabriel", "password": ""})
    token = d["token"]
    status, d = post(panel, "/api/account/create", {"name": "Thomas", "password": "", "current": ""}, token)
    assert status == 200 and d["accounts"] == ["Gabriel", "Thomas"]
    monkeypatch.setattr(server.H, "_is_loopback_client", lambda self: False)   # sessão vinda da rede
    status, d = post(panel, "/api/account/password", {"name": "Thomas", "new": "12345678", "current": ""}, token)
    assert status == 403 and "computador" in d["error"]
    assert post(panel, "/api/account/remove", {"name": "Thomas", "current": ""}, token)[0] == 403
    assert app.accounts.names() == ["Gabriel", "Thomas"]


def test_painel_aceita_senha_em_branco():
    from pathlib import Path
    html = (Path(server.__file__).parent / "ui" / "index.html").read_text(encoding="utf-8")
    assert "A senha é opcional" in html and "function onThisPC()" in html
    assert "hasPass&&!onThisPC()" in html          # senha antiga do painel só pela rede
