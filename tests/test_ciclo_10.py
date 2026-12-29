"""Tirar o fundo já no envio, prévia sem reabrir a arte e avisos que não se repetem."""
import io
import os
import threading
import time

import numpy as np
from PIL import Image
import pytest

from autorip import art_tools, integrations, server
from tests.test_ciclo_6 import ask
from tests.test_ciclo_9 import drawing, over
from tests.test_server import panel                               # noqa: F401


@pytest.fixture
def quiet(panel):                                                  # noqa: F811
    server.APP.auto = False
    server.APP.tokens.add("t")
    return panel


def jpeg(image):
    output = io.BytesIO()
    image.convert("RGB").save(output, "JPEG", quality=92, dpi=(200, 200))
    return output.getvalue()


def test_upload_without_the_background(quiet):
    data = jpeg(over(drawing(), (255, 255, 255)))
    status, kept = ask(quiet, "/api/upload?name=logo%20ana.jpg&clear=1&keep=1", "t", data)
    assert status == 202
    path = os.path.join(server.APP.s.hot_folder, kept["kept"])
    with Image.open(path) as image:
        assert kept["kept"] == "logo ana.png" and image.mode == "RGBA" and image.size == (400, 300)
        assert image.getpixel((1, 1))[3] == 0 and round(image.info["dpi"][0]) == 200
    noise = Image.fromarray(np.random.default_rng(3).integers(0, 256, (90, 90, 3), dtype=np.uint8))
    status, refused = ask(quiet, "/api/upload?name=foto.jpg&clear=1", "t", jpeg(noise))
    assert status == 400 and "não é de uma cor só" in refused["error"]
    assert not any(files for _, _, files in os.walk(server.APP.inbox))              # nada para trás
    assert ask(quiet, "/api/upload?name=foto.jpg&keep=1", "t", jpeg(noise))[1]["kept"] == "foto.jpg"


def test_preview_opens_the_art_once(app, monkeypatch):
    source = os.path.join(app.s.done_folder, "a.png")
    os.makedirs(app.s.done_folder, exist_ok=True)
    over(drawing(), (255, 255, 255)).save(source)
    opened, load = [], art_tools.reduced
    monkeypatch.setattr(art_tools, "reduced", lambda path: opened.append(path) or load(path))
    chosen = art_tools.options({"background": True})
    before = app.preview_art("a.png", "concluidos")
    after = [app.preview_art("a.png", "concluidos", chosen) for _ in range(3)]
    assert len(opened) == 1 and after[0] == after[2] != before and app.preview_art("a.png", "concluidos") == before
    over(drawing(), (0, 160, 80)).save(source)
    os.utime(source, (time.time() + 5,) * 2)
    app.preview_art("a.png", "concluidos", chosen)
    assert len(opened) == 2


def test_forgotten_drafts_are_cleaned():
    for name in (".prova.ab12_xyz.part", ".ajuste.ab12_xyz.part", ".trello.ab12_xyz.part"):
        assert server._LEFTOVER.fullmatch(name)
    assert not server._LEFTOVER.fullmatch("minha.ajuste.part")


def test_a_lasting_integration_problem_is_said_once(app, monkeypatch):
    said, rounds = [], []
    app.s.offline_mode = False
    monkeypatch.setattr(app, "log", lambda text: said.append(text) if text.startswith("Integrações") else None)

    def broken(*_args, **_kwargs):
        rounds.append(1)
        raise ValueError("Registro de anexos Trello inválido.")

    monkeypatch.setattr(integrations, "outbox_flush", broken)
    app._integration_stop_event = stop = threading.Event()
    monkeypatch.setattr(stop, "wait", lambda _seconds: stop.set() if len(rounds) == 4 else None)
    app._trello_loop()
    assert len(rounds) == 4 and said == ["Integrações: Registro de anexos Trello inválido."]
