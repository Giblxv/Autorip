"""Aviso de pouco espaço em disco no painel, antes de um RIP falhar."""
from collections import namedtuple

from autorip import server
from tests.test_server import panel, request  # noqa: F401  (fixture)

Usage = namedtuple("Usage", "total used free")


def _fake_disk(monkeypatch, free_by_folder):
    def usage(folder):
        for key, free in free_by_folder.items():
            if key in folder:
                return Usage(10**12, 0, free)
        raise OSError("sem disco")
    monkeypatch.setattr(server.shutil, "disk_usage", usage)


def test_sem_aviso_com_espaco(app, monkeypatch):
    _fake_disk(monkeypatch, {"": server.LOW_DISK_BYTES + 1})
    assert app.disk_warning(now=1.0) is None


def test_avisa_a_pasta_mais_cheia(app, monkeypatch, tmp_path):
    app.s.temp_folder = str(tmp_path / "tmpfast")
    _fake_disk(monkeypatch, {"tmpfast": 2 * 1024 ** 3, "": 1024 ** 3 // 2})
    warning = app.disk_warning(now=1.0)
    assert warning["folder"] == "saída" and warning["free_gb"] == 0.5


def test_cache_curto_e_erro_de_leitura(app, monkeypatch):
    calls = []
    monkeypatch.setattr(server.shutil, "disk_usage",
                        lambda folder: calls.append(folder) or Usage(1, 1, 1))
    first = app.disk_warning(now=100.0)
    assert app.disk_warning(now=100.0 + server.DISK_CHECK_SECONDS - 1) == first
    assert len(calls) == 1
    monkeypatch.setattr(server.shutil, "disk_usage", lambda folder: (_ for _ in ()).throw(OSError("rede")))
    assert app.disk_warning(now=200.0) is None                 # pasta inacessível não quebra o painel


def test_estado_traz_o_aviso(panel, app, monkeypatch):  # noqa: F811
    app.tokens.add("d")
    monkeypatch.setattr(app, "disk_warning", lambda: dict(folder="saída", free_bytes=1, free_gb=0.0))
    import json
    status, body, _ = request(panel, "/api/state", headers={"X-Token": "d"})
    assert status == 200 and json.loads(body)["disk_low"]["folder"] == "saída"
    status, body, _ = request(panel, "/api/state")
    assert "disk_low" not in json.loads(body)                  # sem login não expõe nada
