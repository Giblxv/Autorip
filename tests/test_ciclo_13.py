"""Disco cheio: a fila espera em vez de despejar as artes na pasta de erros."""
import collections
import errno
import json
import os
import time

from PIL import Image
import pytest

from autorip import server
from autorip.engine import NotEnoughSpace
from tests.conftest import wait_for_job

Usage = collections.namedtuple("Usage", "total used free")
MB = 1024 ** 2


@pytest.fixture
def disk(monkeypatch):
    state = {"free": 50_000 * MB, "total": 60_000 * MB}
    monkeypatch.setattr(server.shutil, "disk_usage", lambda folder: Usage(state["total"], 0, state["free"]))
    monkeypatch.setattr(server, "OUTPUT_RETRY_SECONDS", .02)
    return state



def until(condition, timeout=20):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "não aconteceu a tempo"
        time.sleep(.02)


def test_queue_waits_for_space_and_goes_on_alone(app, disk):
    disk["free"] = 40 * MB
    job = app.enqueue(make_art(app), None, False)
    until(lambda: job.get("waiting_output"))
    assert job["status"] == "fila" and "disco está cheio: 40 MB livres" in job["error"]
    time.sleep(.2)
    assert sum("disco está cheio" in line for line in app.log_lines) == 1            # avisa uma vez só
    disk["free"] = 50_000 * MB
    assert wait_for_job(job)["status"] == "pronto" and not job["error"]


@pytest.mark.parametrize("failure", [NotEnoughSpace("não cabe", 900 * MB), OSError(errno.ENOSPC, "cheio")])
def test_art_that_does_not_fit_now_goes_back_to_the_queue(app, disk, monkeypatch, failure):
    disk["free"], real, tries = 700 * MB, app.rip.process, []

    def process(*args, **kwargs):
        tries.append(1)
        if len(tries) == 1:
            raise failure
        return real(*args, **kwargs)
    monkeypatch.setattr(app.rip, "process", process)
    job = app.enqueue(make_art(app), None, False)
    until(lambda: job.get("waiting_output"))
    time.sleep(.15)
    assert len(tries) == 1 and "esta arte precisa de" in job["error"]                # sem insistir à toa
    disk["free"] = 2_000 * MB
    assert wait_for_job(job)["status"] == "pronto" and len(tries) == 2


def test_art_bigger_than_the_whole_disk_is_an_error_at_once(app, disk, monkeypatch):
    def process(*args, **kwargs):
        raise NotEnoughSpace("Espaço insuficiente", 90_000 * MB)
    monkeypatch.setattr(app.rip, "process", process)
    assert wait_for_job(app.enqueue(make_art(app), None, False))["status"] == "erro"


def test_cancelling_leaves_the_wait(app, disk):
    disk["free"] = 1 * MB
    job = app.enqueue(make_art(app), None, False)
    until(lambda: job.get("waiting_output"))
    app.control_job(job["id"], "cancel")
    until(lambda: job["status"] == "cancelado")


@pytest.mark.parametrize("text", ["could not create decoder object", "failed to read next frame"])
def test_broken_webp_is_explained_in_portuguese(text):
    assert "incompleta ou corrompida" in server.operator_image_error(OSError(text))


def make_art(app, name="a.png"):
    path = os.path.join(app.home, name)
    Image.new("RGBA", (60, 40), "red").save(path, dpi=(300, 300))
    return path


def test_printed_art_keeps_its_customer_when_the_side_file_is_stuck(app, monkeypatch):
    """O PRT vai para os impressos; o .meta.json fica preso em outro programa."""
    from tests.test_ciclo_5 import make_prt
    make_prt(app, "arte.PRT")
    side = os.path.join(app.s.output_folder, "arte.PRT.meta.json")
    with open(side, "w", encoding="utf-8") as target:
        json.dump({"width_cm": 5, "height_cm": 2, "note": "Ana"}, target)
    real = server.move_unique

    def move(source, *args):
        if source.endswith(".json"):
            raise PermissionError(errno.EACCES, "preso", source)
        return real(source, *args)
    monkeypatch.setattr(server, "move_unique", move)
    app.mark_printed("arte.PRT")
    with open(os.path.join(app.s.printed_folder, "arte.PRT.meta.json"), encoding="utf-8") as source:
        assert json.load(source)["note"] == "Ana"
    assert not os.path.exists(side)
