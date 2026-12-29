"""Perfil ICC e pastas escolhidos na tela, sem digitar caminhos."""
import json
import os
import threading
import time
import urllib.parse
from pathlib import Path

from PIL import ImageCms
import pytest

from autorip import folder_browser, icc_profiles, server
from autorip.config import Settings
from tests.test_server import panel, request                     # noqa: F401

CMYK = Path(__file__).resolve().parents[1] / "Sublinks_DTF_E602 LM720x2400 8Pass .icc"
RGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def test_describe_accepts_only_a_whole_cmyk_profile():
    data = CMYK.read_bytes()
    assert icc_profiles.describe(data)
    for bad, words in ((b"", "não é um perfil"), (b"\x89PNG" * 100, "não é um perfil"), (data[:400], "danificado"),
                       (RGB, "RGB, de monitor")):
        with pytest.raises(ValueError, match=words):
            icc_profiles.describe(bad)


def test_store_keeps_one_copy_and_never_leaves_the_folder(tmp_path):
    data = CMYK.read_bytes()
    home = str(tmp_path)
    first, name = icc_profiles.store(home, "..\\..\\Minha tinta?.ICM", data)
    assert os.path.dirname(first) == icc_profiles.folder(home)
    assert os.path.basename(first) == "Minha tinta_.icm" and name
    assert icc_profiles.store(home, "Minha tinta_.icm", data)[0] == first
    other = icc_profiles.store(home, "Minha tinta_.icm", data + b"\0\0\0\0")[0]
    assert os.path.basename(other) == "Minha tinta_ (2).icm"
    assert os.path.basename(icc_profiles.store(home, "", data)[0]) == "perfil.icc"
    with pytest.raises(ValueError):
        icc_profiles.store(home, "monitor.icc", RGB)
    assert len(os.listdir(icc_profiles.folder(home))) == 3
    (tmp_path / "icc" / "monitor.icc").write_bytes(RGB)
    listed = icc_profiles.available(home, current=str(CMYK), folders=[str(tmp_path / "icc"), str(tmp_path / "nada")])
    assert [item["file"] for item in listed] == [CMYK.name, "Minha tinta_ (2).icm", "Minha tinta_.icm", "perfil.icc"]


def test_folder_browser_climbs_to_what_exists(tmp_path):
    for name in ("b", "A", ".oculta", "$RECYCLE.BIN"):
        (tmp_path / name).mkdir()
    (tmp_path / "arquivo.txt").write_text("x")
    listing = folder_browser.listing(str(tmp_path / "sumiu" / "mais"))
    assert listing["path"] == str(tmp_path) and [item["name"] for item in listing["folders"]] == ["A", "b"]
    assert listing["parent"] == str(tmp_path.parent) and listing["shortcuts"]
    made = folder_browser.create(str(tmp_path), " Entrada ")
    assert os.path.isdir(made) and folder_browser.create(str(tmp_path), "Entrada") == made
    for bad in ("", "..", "a/b", "a\\b", "a:b", "x" * 121, "arquivo.txt"):
        with pytest.raises(ValueError):
            folder_browser.create(str(tmp_path), bad)
    with pytest.raises(ValueError):
        folder_browser.create(None, "ok")


def test_factory_values_are_valid_and_leave_the_shop_alone():
    values = {key: getattr(Settings(), key) for key in server.FACTORY_KEYS}
    assert not any("folder" in key or "price" in key or key in ("icc_path", "print_mode") for key in values)
    assert json.loads(json.dumps(values)) == values


def ask(base, path, token="", data=None, method=None):
    body = data if data is None or isinstance(data, bytes) else json.dumps(data).encode()
    headers = {"X-Token": token} if token else {}
    status, answer, _ = request(base, path, method or ("GET" if data is None else "POST"), body, headers)
    return status, json.loads(answer)


def test_panel_routes_store_the_profile_and_explain_the_problem(panel):                     # noqa: F811
    token = "sessao-do-teste"
    server.APP.tokens.add(token)

    def send(name, data):
        return ask(panel, "/api/icc?name=" + urllib.parse.quote(name), token, data)

    status, saved = send("Tinta nova.icc", CMYK.read_bytes())
    assert status == 200 and os.path.isfile(saved["path"])
    status, wrong = send("monitor.icc", RGB)
    assert status == 400 and "CMYK da impressora" in wrong["error"]
    assert request(panel, "/api/icc")[0] == 401 and request(panel, "/api/folders")[0] == 401
    assert ask(panel, "/api/settings", token, {"icc_path": saved["path"]})[0] == 200
    settings = ask(panel, "/api/settings", token)[1]
    assert settings["icc_path"] == saved["path"] and settings["_icc_problem"] == "" and settings["_local"] is True
    assert settings["_defaults"]["ink_limit"] == Settings().ink_limit
    assert ask(panel, "/api/icc", token)[1]["profiles"][0]["path"] == saved["path"]
    os.remove(saved["path"])
    assert "Escolha o arquivo de novo" in ask(panel, "/api/settings", token)[1]["_icc_problem"]
    status, refused = ask(panel, "/api/settings", token, {"icc_path": saved["path"], "white_density": .5})
    assert status == 400 and "Escolha o arquivo de novo" in refused["error"]


def test_only_this_computer_browses_folders(panel, monkeypatch):                            # noqa: F811
    token = "sessao-do-teste"
    server.APP.tokens.add(token)
    assert ask(panel, "/api/folders", token)[0] == 200
    monkeypatch.setattr(server.H, "_is_loopback_client", lambda self: False)
    assert ask(panel, "/api/folders", token)[0] == 403
    assert ask(panel, "/api/folders", token, {"parent": "/", "name": "x"})[0] == 403


def test_the_same_profile_sent_twice_at_once_is_one_file(tmp_path):
    data, results = CMYK.read_bytes(), []
    threads = [threading.Thread(target=lambda: results.append(icc_profiles.store(str(tmp_path), "a.icc", data)[0]))
               for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert set(results) == {str(tmp_path / "icc" / "a.icc")} and os.listdir(tmp_path / "icc") == ["a.icc"]


def test_a_profile_still_being_written_is_not_mistaken_for_another(tmp_path, monkeypatch):
    """No Windows, ler o arquivo que o outro envio está gravando dá "acesso negado": isso criava "a (2).icc"."""
    busy, replace, read = threading.Event(), os.replace, icc_profiles._read

    def slow_replace(source, target):
        replace(source, target)
        busy.set()
        time.sleep(1.5)
        busy.clear()

    def windows_read(path):
        if busy.is_set():
            raise PermissionError(13, "acesso negado")
        return read(path)

    monkeypatch.setattr(icc_profiles.os, "replace", slow_replace)
    monkeypatch.setattr(icc_profiles, "_read", windows_read)
    data = CMYK.read_bytes()
    first = threading.Thread(target=icc_profiles.store, args=(str(tmp_path), "a.icc", data))
    first.start()
    assert busy.wait(10)
    assert icc_profiles.store(str(tmp_path), "a.icc", data)[0] == str(tmp_path / "icc" / "a.icc")
    first.join()
    assert os.listdir(tmp_path / "icc") == ["a.icc"]
