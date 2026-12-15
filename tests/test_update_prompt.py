"""Atualização: o AutoRIP procura e baixa sozinho, mas só instala quando o operador aceita no painel."""
import hashlib
import json
import sys
from pathlib import Path

import pytest

from autorip import server, updater
from tests.test_server import panel, request  # noqa: F401  (fixture)


def _stage(home, tag="v9.9.9", body=b"instalador"):
    folder = Path(home) / "updates"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"AutoRIP_Setup-{tag}.exe"
    path.write_bytes(body)
    state = {"checked_at": 1.0, "pending": str(path), "version": tag, "sha256": hashlib.sha256(body).hexdigest()}
    (Path(home) / "update_state.json").write_text(json.dumps(state), encoding="utf-8")
    return path


def login(base):
    _, body, _ = request(base, "/api/account/create", method="POST",
                         data=json.dumps({"name": "Gabriel", "password": "12345678"}).encode())
    return json.loads(body)["token"]


def post(base, path, token=None, auth=True):
    token = token or (login(base) if auth else None)
    headers = {"X-Token": token} if token else None
    status, body, _ = request(base, path, method="POST", data=b"{}", headers=headers)
    return status, json.loads(body or b"{}")


# ---- updater ----

def test_pendente_mais_nova_e_oferecida_com_link_das_notas(tmp_path):
    path = _stage(tmp_path)
    offer = updater.pending_update(str(tmp_path), "0.8.110")
    assert offer["pending"] == str(path) and offer["version"] == "v9.9.9"
    assert offer["notes_url"] == "https://github.com/Giblxv/Autorip/releases/tag/v9.9.9"


@pytest.mark.parametrize("current", ["9.9.9", "10.0.0"])
def test_pendente_ja_instalada_e_apagada_e_esquecida(tmp_path, current):
    path = _stage(tmp_path)
    assert updater.pending_update(str(tmp_path), current) is None
    assert not path.exists()
    state = json.loads((tmp_path / "update_state.json").read_text(encoding="utf-8"))
    assert "pending" not in state and "version" not in state and state["checked_at"] == 1.0


def test_pendente_fora_da_pasta_updates_e_ignorada_e_nao_apagada(tmp_path):
    other = tmp_path / "importante.exe"
    other.write_bytes(b"x")
    state = {"pending": str(other), "version": "v0.0.1", "sha256": "a" * 64}
    (tmp_path / "update_state.json").write_text(json.dumps(state), encoding="utf-8")
    assert updater.pending_update(str(tmp_path), "0.8.110") is None
    assert other.exists()


def test_pendente_sem_arquivo_nao_e_oferecida(tmp_path):
    _stage(tmp_path).unlink()
    assert updater.pending_update(str(tmp_path), "0.8.110") is None


def test_procura_nao_baixa_de_novo_a_versao_ja_conferida(tmp_path, monkeypatch):
    _stage(tmp_path)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(updater, "_latest_release", lambda: {"tag": "v9.9.9", "version": (9, 9, 9)})
    monkeypatch.setattr(updater, "_download", lambda *a, **k: pytest.fail("baixou de novo"))
    offer = updater.stage_latest(str(tmp_path), "0.8.110", force=True)
    assert offer["version"] == "v9.9.9"


def test_falha_de_rede_mantem_a_atualizacao_ja_baixada(tmp_path, monkeypatch):
    path = _stage(tmp_path)
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    def offline():
        raise OSError("sem rede")
    monkeypatch.setattr(updater, "_latest_release", offline)
    offer = updater.stage_latest(str(tmp_path), "0.8.110", force=True)
    assert offer["pending"] == str(path) and path.exists()
    assert updater.pending_update(str(tmp_path), "0.8.110")["version"] == "v9.9.9"


def test_sem_forcar_devolve_a_pendente_sem_rede(tmp_path, monkeypatch):
    _stage(tmp_path)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(updater, "_latest_release", lambda: pytest.fail("usou a rede"))
    assert updater.stage_latest(str(tmp_path), "0.8.110")["version"] == "v9.9.9"


def test_instalador_alterado_e_apagado(tmp_path, monkeypatch):
    path = _stage(tmp_path)
    offer = updater.pending_update(str(tmp_path), "0.8.110")
    path.write_bytes(b"trocado")
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *a, **k: pytest.fail("executou"))
    assert updater.install_staged(offer, str(tmp_path)) is False
    assert not path.exists()


def test_updater_nunca_instala_sozinho():
    source = (Path(server.__file__).parent / "updater.py").read_text(encoding="utf-8")
    assert source.count("install_staged(") == 1          # só a definição
    app_source = Path(server.__file__).read_text(encoding="utf-8")
    assert app_source.count("updater.install_staged(") == 1   # só dentro de install_update


# ---- servidor ----

def test_estado_traz_a_oferta_sem_caminho_nem_hash(panel, app):  # noqa: F811
    headers = {"X-Token": login(panel)}
    status, body, _ = request(panel, "/api/state", headers=headers)
    assert status == 200 and json.loads(body)["update"] is None
    app.update_offer = {"pending": "C:/x.exe", "sha256": "a" * 64, "version": "v9.9.9", "notes_url": "https://n"}
    d = json.loads(request(panel, "/api/state", headers=headers)[1])
    assert d["update"] == {"version": "v9.9.9", "notes_url": "https://n"}


def test_atualizacao_exige_login(panel, app):  # noqa: F811
    login(panel)
    assert post(panel, "/api/update/install", auth=False)[0] == 401
    assert post(panel, "/api/update/check", auth=False)[0] == 401


def test_instalar_sem_oferta_responde_404(panel, app):  # noqa: F811
    assert post(panel, "/api/update/install")[0] == 404


def test_instalar_recusa_durante_rip(panel, app, monkeypatch):  # noqa: F811
    app.update_offer = {"pending": "x", "sha256": "a" * 64, "version": "v9.9.9"}
    app.jobs.append({"id": "1", "status": "processando"})
    monkeypatch.setattr(updater, "install_staged", lambda *a, **k: pytest.fail("instalou no meio do RIP"))
    status, d = post(panel, "/api/update/install")
    assert status == 409 and "RIP em andamento" in d["error"]


def test_instalar_roda_o_instalador_e_encerra(panel, app, monkeypatch):  # noqa: F811
    app.update_offer = {"pending": "x", "sha256": "a" * 64, "version": "v9.9.9"}
    app.jobs.append({"id": "1", "status": "pronto"})
    calls, closed = [], []
    monkeypatch.setattr(updater, "install_staged", lambda offer, home, log=None: calls.append(offer) or True)
    monkeypatch.setattr(server, "_close_for_update", lambda: closed.append(True))
    status, d = post(panel, "/api/update/install")
    assert status == 202 and d["version"] == "v9.9.9" and calls == [app.update_offer]
    for _ in range(50):
        if closed:
            break
        __import__("time").sleep(0.02)
    assert closed == [True]


def test_instalador_que_nao_confere_some_da_oferta(panel, app, monkeypatch):  # noqa: F811
    app.update_offer = {"pending": "x", "sha256": "a" * 64, "version": "v9.9.9"}
    monkeypatch.setattr(updater, "install_staged", lambda *a, **k: False)
    monkeypatch.setattr(server, "_close_for_update", lambda: pytest.fail("encerrou"))
    assert post(panel, "/api/update/install")[0] == 500
    assert app.update_offer is None


def test_procura_manual_ignora_aviso_desligado_mas_respeita_offline(app, monkeypatch):
    calls = []
    monkeypatch.setattr(updater, "stage_latest", lambda *a, **k: calls.append(k) or {"version": "v9.9.9"})
    app.s.auto_update, app.s.offline_mode = False, False
    assert app.check_for_update() is None and calls == []
    assert app.check_for_update(manual=True)["version"] == "v9.9.9" and len(calls) == 1
    app.update_offer = None
    app.s.offline_mode = True
    assert app.check_for_update(manual=True) is None and len(calls) == 1


def test_procura_automatica_registra_versao_nova_uma_vez(app, monkeypatch):
    logs = []
    monkeypatch.setattr(app, "log", logs.append)
    monkeypatch.setattr(updater, "stage_latest", lambda *a, **k: {"version": "v9.9.9"})
    app.s.auto_update, app.s.offline_mode = True, False
    app.check_for_update(); app.check_for_update()
    assert sum("Atualização disponível" in line for line in logs) == 1


def test_procura_pelo_painel_em_codigo_fonte_explica_o_git_pull(panel, app):  # noqa: F811
    status, d = post(panel, "/api/update/check")
    assert status == 200 and "git pull" in d["message"]


def test_painel_mostra_aviso_e_pede_confirmacao():
    html = (Path(server.__file__).parent / "ui" / "index.html").read_text(encoding="utf-8")
    assert 'id="updateBar"' in html and "showUpdate(d.update)" in html
    assert 'api("/api/update/install"' in html and "confirm(`Instalar o AutoRIP" in html
    assert 'api("/api/update/check"' in html


def test_instalador_silencioso_reabre_o_app_e_nao_abre_o_printexp():
    iss = (Path(server.__file__).parent.parent / "installer.iss").read_text(encoding="utf-8")
    assert 'Flags: nowait runasoriginaluser; Check: RelaunchRequested' in iss
    # Só a atualização pedida pelo painel reabre; a instalação silenciosa do CI não pode deixar o app aberto.
    assert "WizardSilent() and (ExpandConstant('{param:RELAUNCH|0}') = '1')" in iss
    assert "Check: WizardSilent\n" not in iss
    printexp = next(line for line in iss.splitlines() if "PrintExpSetup.exe\"; Description" in line)
    assert "skipifsilent" in printexp
