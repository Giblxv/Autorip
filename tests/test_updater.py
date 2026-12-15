import hashlib
import os
import sys

import pytest

from autorip import updater


def test_updater_restringe_hosts_de_download():
    assert updater._allowed_download_url("https://github.com/Giblxv/Autorip/releases/download/v1/AutoRIP_Setup.exe")
    assert updater._allowed_download_url("https://release-assets.githubusercontent.com/file")
    assert not updater._allowed_download_url("http://github.com/file")
    assert not updater._allowed_download_url("https://evil.example/file")
    assert not updater._allowed_download_url("https://github.com@evil.example/file")


@pytest.mark.parametrize("url", [
    "https://github.com/Giblxv/Autorip/releases/download/v1/AutoRIP_Setup.exe",
    "https://release-assets.githubusercontent.com/file",
])
def test_redirecionamento_de_download_mantem_caminho_seguro(url):
    assert updater._allowed_download_redirect_url(url)


@pytest.mark.parametrize("url", [
    "https://github.com/Giblxv/Autorip/archive/main.zip",
    "https://github.com/Giblxv/Autorip/releases/latest",
    "https://github.com/Giblxv/Autorip/releases/download/v1/file?token=1",
])
def test_redirecionamento_de_download_recusa_caminho_github_generico(url):
    assert not updater._allowed_download_redirect_url(url)


def test_manifest_hash_exige_sha256_valido():
    raw = b"abc123  outro.exe\n" + b"a" * 64 + b"  AutoRIP_Setup.exe\n"
    assert updater._manifest_hash(raw, "AutoRIP_Setup.exe") == "a" * 64
    assert updater._manifest_hash(b"not-a-hash  AutoRIP_Setup.exe\n", "AutoRIP_Setup.exe") is None


@pytest.mark.parametrize("value, expected", [
    ("sha256:" + "A" * 64, "a" * 64),
    ("sha256:" + "a" * 63, None),
    ("md5:" + "a" * 32, None),
    (None, None),
])
def test_digest_do_github_exige_sha256_hexadecimal(value, expected):
    assert updater._asset_digest({"digest": value}) == expected


def test_stage_nao_faz_rede_em_offline_ou_codigo_fonte(tmp_path, monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert updater.stage_latest(str(tmp_path), "0.8.4", offline=True) is None
    assert updater.stage_latest(str(tmp_path), "0.8.4", offline=False) is None


def test_install_staged_rejeita_hash_incorreto(tmp_path, monkeypatch):
    path = tmp_path / "updates" / "AutoRIP_Setup-v1.2.3.exe"
    path.parent.mkdir()
    path.write_bytes(b"installer")
    calls = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *args, **kwargs: calls.append(args))
    state = {"pending": str(path), "version": "v1.2.3",
             "sha256": hashlib.sha256(b"outro").hexdigest()}
    assert updater.install_staged(state, tmp_path) is False
    assert calls == []


def test_stage_registra_falha_de_rede_sem_lancar_erro_secundario(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(updater, "_latest_release", lambda: (_ for _ in ()).throw(OSError("sem rede")))
    assert updater.stage_latest(str(tmp_path), "0.8.5", force=True) is None
    assert (tmp_path / "update_state.json").is_file()


def test_install_staged_executa_somente_hash_conferente(tmp_path, monkeypatch):
    path = tmp_path / "updates" / "AutoRIP_Setup-v1.2.3.exe"
    path.parent.mkdir()
    path.write_bytes(b"installer")
    calls = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *args, **kwargs: calls.append((args, kwargs)))
    state = {"pending": str(path), "version": "v1.2.3",
             "sha256": hashlib.sha256(b"installer").hexdigest()}
    assert updater.install_staged(state, tmp_path) is True
    assert calls and calls[0][0][0] == [str(path), "/VERYSILENT", "/NORESTART", "/RELAUNCH=1"]


@pytest.mark.parametrize("state_change", [
    {"version": "v1.2.3", "pending": "{root}/other.exe"},
    {"version": "../v1.2.3"},
    {"version": "v1.2.3", "sha256": "not-a-sha256"},
])
def test_install_staged_rejeita_estado_de_artefato_adulterado(tmp_path, monkeypatch, state_change):
    path = tmp_path / "updates" / "AutoRIP_Setup-v1.2.3.exe"
    path.parent.mkdir()
    path.write_bytes(b"installer")
    calls = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *args, **kwargs: calls.append(args))
    state = {"pending": str(path), "version": "v1.2.3",
             "sha256": hashlib.sha256(b"installer").hexdigest()}
    state.update({key: value.format(root=str(tmp_path)) if isinstance(value, str) else value
                  for key, value in state_change.items()})
    assert updater.install_staged(state, tmp_path) is False
    assert calls == []


@pytest.mark.skipif(os.name == "nt", reason="symlink exige privilégio no Windows")
def test_install_staged_rejeita_instalador_simbolico(tmp_path, monkeypatch):
    target = tmp_path / "real.exe"
    target.write_bytes(b"installer")
    updates = tmp_path / "updates"
    updates.mkdir()
    path = updates / "AutoRIP_Setup-v1.2.3.exe"
    path.symlink_to(target)
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("não deve executar link"))
    state = {"pending": str(path), "version": "v1.2.3",
             "sha256": hashlib.sha256(b"installer").hexdigest()}
    assert updater.install_staged(state, tmp_path) is False


def test_install_staged_rejeita_updates_fora_da_instalacao(tmp_path, monkeypatch):
    home = tmp_path / "instalacao"
    path = tmp_path / "externo" / "updates" / "AutoRIP_Setup-v1.2.3.exe"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"installer")
    calls = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *args, **kwargs: calls.append(args))
    state = {"pending": str(path), "version": "v1.2.3",
             "sha256": hashlib.sha256(b"installer").hexdigest()}
    assert updater.install_staged(state, home) is False
    assert calls == []


@pytest.mark.skipif(os.name == "nt", reason="symlink exige privilégio no Windows")
def test_install_staged_rejeita_updates_apontando_para_fora_da_instalacao(tmp_path, monkeypatch):
    home = tmp_path / "instalacao"
    external = tmp_path / "externo"
    home.mkdir()
    external.mkdir()
    try:
        (home / "updates").symlink_to(external, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink indisponível")
    path = external / "AutoRIP_Setup-v1.2.3.exe"
    path.write_bytes(b"installer")
    calls = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *args, **kwargs: calls.append(args))
    state = {"pending": str(path), "version": "v1.2.3",
             "sha256": hashlib.sha256(b"installer").hexdigest()}
    assert updater.install_staged(state, home) is False
    assert calls == []


@pytest.mark.parametrize("previous", [[], None, "invalido", 42,
    {"checked_at": 10**400}, {"checked_at": 2000}])
def test_cache_invalido_ou_futuro_nao_bloqueia_consulta(tmp_path, monkeypatch, previous):
    import json
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(updater.time, "time", lambda: 1000)
    (tmp_path / "update_state.json").write_text(json.dumps(previous))
    calls = []

    def latest():
        calls.append(True)
        return None

    monkeypatch.setattr(updater, "_latest_release", latest)
    assert updater.stage_latest(str(tmp_path), "0.8.4") is None
    assert calls == [True]
    assert json.loads((tmp_path / "update_state.json").read_text())["checked_at"] == 1000


def test_cache_recente_valido_mantem_intervalo_de_consultas(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(updater.time, "time", lambda: 1000)
    (tmp_path / "update_state.json").write_text(json.dumps({"checked_at": 990}))

    def forbidden():
        pytest.fail("Cache recente nao deve disparar consulta de rede")

    monkeypatch.setattr(updater, "_latest_release", forbidden)
    assert updater.stage_latest(str(tmp_path), "0.8.4") is None


def test_stage_retorna_instalador_pendente_verificado_apos_reinicio(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(updater.time, "time", lambda: 1000)
    path = tmp_path / "updates" / "AutoRIP_Setup-v1.2.3.exe"
    path.parent.mkdir()
    path.write_bytes(b"installer")
    state = {"checked_at": 999, "pending": str(path), "version": "v1.2.3",
             "sha256": hashlib.sha256(b"installer").hexdigest()}
    (tmp_path / "update_state.json").write_text(json.dumps(state))
    monkeypatch.setattr(updater, "_latest_release",
                        lambda: pytest.fail("estado pendente verificado deve ser retomado"))
    # v0.8.110: o estado retomado vira a oferta do painel (com o link das notas), não é instalado.
    offer = updater.stage_latest(str(tmp_path), "0.8.4")
    assert {key: offer[key] for key in ("pending", "version", "sha256")} == {
        key: state[key] for key in ("pending", "version", "sha256")}
    assert offer["notes_url"].endswith("/releases/tag/v1.2.3")


def test_stage_estado_pendente_invalido_nao_e_retido_pelo_cache(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(updater.time, "time", lambda: 1000)
    state = {"checked_at": 999,
             "pending": str(tmp_path / "updates" / "outro.exe"),
             "version": "v1.2.3", "sha256": "a" * 64}
    (tmp_path / "update_state.json").write_text(json.dumps(state))
    calls = []
    monkeypatch.setattr(updater, "_latest_release", lambda: calls.append(True) or None)
    assert updater.stage_latest(str(tmp_path), "0.8.4") is None
    assert calls == [True]


@pytest.mark.parametrize("tag", ["0.8.7", "v1.2.3", "v1.2.3-rc.1", "1.2.3+build.4"])
def test_tag_semver_segura_e_aceita(tag):
    assert updater._safe_release_tag(tag)


@pytest.mark.parametrize("tag", [
    "../v1.2.3", "v1.2.3/path", r"v1.2.3\\..\\evil", "v1.2.3\x00",
    "v1.2.3/../../install", "v1.2.3" + "a" * 100, "v1.2.3 ext", "",
])
def test_tag_de_release_insegura_e_rejeitada(tag):
    assert not updater._safe_release_tag(tag)


def test_stage_nao_baixa_release_com_tag_insegura(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(updater, "_latest_release", lambda: {
        "tag": "v999.0.0/caminho", "version": (999, 0, 0),
        "installer_url": "https://github.com/file", "manifest_url": "https://github.com/manifest",
    })
    def forbidden(*args, **kwargs):
        pytest.fail("Release com tag insegura nao pode baixar arquivos")
    monkeypatch.setattr(updater, "_download", forbidden)
    assert updater.stage_latest(str(tmp_path), "0.8.7", force=True) is None
    assert not (tmp_path / "updates").exists()

@pytest.mark.parametrize("url", [
    "https://github.com/Giblxv/Outro/releases/download/v0.8.7/AutoRIP_Setup.exe",
    "https://github.com/atacante/repo/releases/download/v0.8.7/AutoRIP_Setup.exe",
    "https://github.com/Giblxv/Autorip/releases/download/v0.8.6/AutoRIP_Setup.exe",
    "https://github.com/Giblxv/Autorip/releases/download/v0.8.7/SHA256SUMS.txt",
    "https://release-assets.githubusercontent.com/download/AutoRIP_Setup.exe",
    "https://github.com/Giblxv/Autorip/releases/download/v0.8.7/AutoRIP_Setup.exe?token=1",
    "https://github.com:444/Giblxv/Autorip/releases/download/v0.8.7/AutoRIP_Setup.exe",
])
def test_release_nao_aceita_assets_de_outro_repositorio(url):
    assert not updater._release_asset_url(url, "v0.8.7", "AutoRIP_Setup.exe")


def test_release_aceita_asset_do_proprio_repositorio():
    tag = "v0.8.7"
    assert updater._release_asset_url(
        f"https://github.com/Giblxv/Autorip/releases/download/{tag}/AutoRIP_Setup.exe",
        tag, "AutoRIP_Setup.exe")
    assert updater._release_asset_url(
        f"https://github.com/Giblxv/Autorip/releases/download/{tag}/SHA256SUMS.txt",
        tag, "SHA256SUMS.txt")


def test_api_de_release_nao_aceita_instalador_de_outro_repositorio(monkeypatch):
    import io
    import json

    release = {
        "tag_name": "v0.8.7",
        "draft": False,
        "prerelease": False,
        "assets": [
            {"name": "AutoRIP_Setup.exe", "browser_download_url":
             "https://github.com/atacante/repo/releases/download/v0.8.7/AutoRIP_Setup.exe",
             "digest": "sha256:" + "a" * 64},
            {"name": "SHA256SUMS.txt", "browser_download_url":
             "https://github.com/Giblxv/Autorip/releases/download/v0.8.7/SHA256SUMS.txt"},
        ],
    }

    class FakeResponse(io.BytesIO):
        headers = {}

    class FakeOpener:
        def open(self, request, timeout):
            return FakeResponse(json.dumps(release).encode())

    monkeypatch.setattr(updater.urllib.request, "build_opener", lambda *_args: FakeOpener())
    assert updater._latest_release() is None


def test_stage_falha_de_rede_preserva_aplicacao_e_registra_erro(tmp_path, monkeypatch):
    import json
    import urllib.error
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    def unavailable():
        raise urllib.error.URLError("rede indisponivel")

    monkeypatch.setattr(updater, "_latest_release", unavailable)
    logs = []
    assert updater.stage_latest(str(tmp_path), "0.8.4", log=logs.append) is None
    state = json.loads((tmp_path / "update_state.json").read_text())
    assert state["error"] == "URLError"
    assert any("indisponível" in line for line in logs)
    assert not (tmp_path / "updates").exists()


@pytest.mark.parametrize("failure", ["manifest", "installer"])
def test_stage_remove_download_parcial_apos_falha(tmp_path, monkeypatch, failure):
    from pathlib import Path
    import urllib.error
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(updater, "_latest_release", lambda: {
        "tag": "v1.0.0", "version": (1, 0, 0),
        "manifest_url": "manifest", "installer_url": "installer"})

    def download(url, path, limit):
        if url == failure:
            Path(path).write_bytes(b"download interrompido")
            raise urllib.error.URLError("interrompido")
        Path(path).write_bytes(b"a" * 64 + b"  AutoRIP_Setup.exe\n")

    monkeypatch.setattr(updater, "_download", download)
    assert updater.stage_latest(str(tmp_path), "0.8.4") is None
    assert list((tmp_path / "updates").iterdir()) == []


def _fake_release(tag, *, assets=True, **extra):
    base = f"https://github.com/Giblxv/Autorip/releases/download/{tag}/"
    data = {"tag_name": tag, "draft": False, "prerelease": False, "assets": []}
    if assets:
        data["assets"] = [
            {"name": "AutoRIP_Setup.exe", "browser_download_url": base + "AutoRIP_Setup.exe",
             "digest": "sha256:" + "a" * 64},
            {"name": "SHA256SUMS.txt", "browser_download_url": base + "SHA256SUMS.txt"},
        ]
    data.update(extra)
    return data


def _serve_releases(monkeypatch, releases):
    import io
    import json

    class FakeResponse(io.BytesIO):
        headers = {}

    class FakeOpener:
        def open(self, request, timeout):
            assert request.full_url == updater.API_URL
            return FakeResponse(json.dumps(releases).encode())

    monkeypatch.setattr(updater.urllib.request, "build_opener", lambda *_args: FakeOpener())


def test_release_recente_sem_instalador_nao_trava_atualizacao(monkeypatch):
    # Caso real: v0.8.46 publicada sem artefatos após falha do build.
    _serve_releases(monkeypatch, [_fake_release("v0.8.46", assets=False),
                                  _fake_release("v0.8.45"), _fake_release("v0.8.44")])
    release = updater._latest_release()
    assert release["tag"] == "v0.8.45" and release["version"] == (0, 8, 45)


def test_lista_ignora_rascunho_e_prerelease_e_escolhe_maior_versao(monkeypatch):
    _serve_releases(monkeypatch, [_fake_release("v0.9.0", draft=True),
                                  _fake_release("v0.8.50-beta", prerelease=True),
                                  _fake_release("v0.8.44"), _fake_release("v0.8.47")])
    assert updater._latest_release()["tag"] == "v0.8.47"


def test_lista_sem_release_valida_retorna_none(monkeypatch):
    _serve_releases(monkeypatch, [_fake_release("v0.8.46", assets=False), {"tag_name": "../x"}])
    assert updater._latest_release() is None


def test_api_de_release_exige_digest_nativo_do_instalador(monkeypatch):
    release = _fake_release("v0.8.7")
    del release["assets"][0]["digest"]
    _serve_releases(monkeypatch, [release])
    assert updater._latest_release() is None


def test_api_de_release_expoe_digest_nativo_no_candidato(monkeypatch):
    _serve_releases(monkeypatch, [_fake_release("v0.8.7")])
    release = updater._latest_release()
    assert release["github_sha256"] == "a" * 64


def test_limite_aceita_o_instalador_publicado_atualmente():
    # AutoRIP_Setup.exe da v0.8.45 tem 120.580.229 bytes.
    assert updater.MAX_INSTALLER_BYTES >= 2 * 120_580_229
