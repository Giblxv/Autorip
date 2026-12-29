"""O cliente na fila de impressão, no índice do filme e nos botões que agem em vários PRTs."""
import json
import os

import numpy as np
from PIL import Image
import pytest

from autorip import server
from autorip.config import Settings
from autorip.engine import Rip
from autorip.paths import file_sha256, read_archive_marker, write_archive_marker
from tests.conftest import wait_for_job
from tests.test_ciclo_5 import make_prt
from tests.test_ciclo_6 import ask
from tests.test_server import panel                               # noqa: F401


@pytest.fixture
def printing(app, monkeypatch):
    monkeypatch.setattr(app, "auto", False)
    for number, note in enumerate(("Ana", "", "Bia", "Ana")):
        make_prt(app, f"arte{number}.PRT")
        path = os.path.join(app.s.output_folder, f"arte{number}.PRT")
        with open(path + ".meta.json", "w", encoding="utf-8") as target:
            json.dump({"width_cm": 5.08, "height_cm": 2.54, "note": note}, target)
        os.utime(path, (1_700_000_000 + number * 100,) * 2)
    return app


def names(app):
    return [item["name"] for item in app.list_prints()]


def test_queue_shows_the_customer_and_follows_changes(printing):
    items = printing.list_prints()
    assert [item.get("note") for item in items] == ["Ana", None, "Bia", "Ana"] and "note" not in items[1]
    path = os.path.join(printing.s.output_folder, "arte1.PRT.meta.json")
    with open(path, encoding="utf-8") as source:
        data = json.load(source)
    with open(path, "w", encoding="utf-8") as target:
        json.dump({**data, "note": "Caio e filhos"}, target)
    assert printing.list_prints()[1]["note"] == "Caio e filhos"


def test_a_group_goes_first_in_its_own_order(printing):
    printing.print_first(["arte2.PRT", "sumiu.PRT", "arte3.PRT"])
    assert names(printing) == ["arte2.PRT", "arte3.PRT", "arte0.PRT", "arte1.PRT"]
    for bad in ([], [1], ["x"] * (server.MAX_PRINTED_BATCH + 1)):
        with pytest.raises(ValueError):
            printing.print_first(bad)


def test_routes(panel, monkeypatch):                               # noqa: F811
    server.APP.tokens.add("t")
    assert ask(panel, "/api/prints/first", data={"names": ["a.PRT"]})[0] == 401
    assert ask(panel, "/api/prints/first", "t", {"names": []})[0] == 400
    assert ask(panel, "/api/prints/first", "t", {"names": ["nada.PRT"]})[0] == 200
    assert ask(panel, "/api/prints/first", "t", {"name": "nada.PRT"})[0] == 404


@pytest.mark.parametrize("note, label", [
    ("Ana", "Ana"), ("", ""), (None, ""), ("Ana · Folha com 12 peça(s) de 3 arte(s)", "Ana"), ("Folha com 12 peça(s) de 3 arte(s)", ""),
    ("Associação dos Moradores do Jardim das Flores", "Associação dos Moradores do Jardim das"), ("x" * 60, "x" * 40)])
def test_label_name(note, label):
    assert server._label_customer(note) == label


def test_label_is_printed_only_when_there_is_a_customer():
    rip = Rip(Settings(mirror=False))
    plain = rip._make_labels("arte.png", 10, 5, 3000, 1200, 50, 1200)[0][2]
    rip.label_customer = "Ana Paula"
    named = rip._make_labels("arte.png", 10, 5, 3000, 1200, 50, 1200)[0][2]
    assert named.shape[1] > plain.shape[1] and named.shape[0] == plain.shape[0]
    rip.label_customer = ""
    assert np.array_equal(rip._make_labels("arte.png", 10, 5, 3000, 1200, 50, 1200)[0][2], plain)


def test_every_job_gets_its_own_customer_on_the_film(app, monkeypatch):
    seen = []
    process = Rip.process

    def spy(self, *args, **kwargs):
        seen.append(self.label_customer)
        return process(self, *args, **kwargs)

    monkeypatch.setattr(Rip, "process", spy)
    for number, note in enumerate(("Ana", "", "Bia")):
        path = os.path.join(app.home, f"a{number}.png")
        Image.new("RGBA", (60, 40), (200, 0, 0, 255)).save(path, dpi=(100, 100))
        wait_for_job(app.enqueue(path, None, move_to_done=False, note=note))
    assert seen == ["Ana", "", "Bia"]


def interrupted(app, name="queda.png", published=False, folder=None):
    """O estado que uma queda de energia deixa entre anotar o PRT pronto e publicá-lo."""
    source = os.path.join(app.inbox, "envio", name)
    os.makedirs(os.path.dirname(source), exist_ok=True)
    Image.new("RGBA", (120, 60), "red").save(source, dpi=(300, 300))
    output = os.path.splitext(name)[0] + ".PRT"
    make_prt(app, output)
    final = os.path.join(app.s.output_folder, output)
    temporary = os.path.join(app.s.output_folder, f".{output}.abcd1234.part")
    os.rename(final, temporary)
    if published:
        os.makedirs(folder or app.s.output_folder, exist_ok=True)
        with open(temporary, "rb") as origin, open(os.path.join(folder or app.s.output_folder, output), "wb") as target:
            target.write(origin.read())
    write_archive_marker(source, {
        "phase": "processing", "target": "done", "job_id": "a" * 32, "name": name, "output_dir": app.s.output_folder,
        "output": output, "output_sha256": file_sha256(temporary), "temporary": temporary, "started_ns": 1,
        "metadata_written": False, "outbox_handled": False,
        "source_signature": list(server._signature(source))})
    return source, temporary


def test_power_cut_just_before_publishing_redoes_the_art(app, monkeypatch):
    monkeypatch.setattr(app, "auto", False)
    source, temporary = interrupted(app)
    folders = server._journal_folders(app.s, app.home)
    assert server.release_unpublished(folders, app.s.printed_folder) == ["queda.png"]
    server.remove_leftovers(app.s)
    assert not os.path.exists(temporary) and "output_sha256" not in read_archive_marker(source)
    assert server.release_unpublished(folders, app.s.printed_folder) == []           # abrir de novo não muda nada
    assert app._recover_marked_source(source, app.s) is False and read_archive_marker(source) is None
    assert os.path.isfile(source) and not os.listdir(app.s.error_folder)


@pytest.mark.parametrize("where", ["output_folder", "printed_folder"])
def test_already_published_print_is_never_made_twice(app, monkeypatch, where):
    monkeypatch.setattr(app, "auto", False)
    source, _ = interrupted(app, published=True, folder=getattr(app.s, where))
    assert server.release_unpublished(server._journal_folders(app.s, app.home), app.s.printed_folder) == []
    assert read_archive_marker(source)["output_sha256"]


def test_when_it_cannot_know_the_operator_is_told_what_to_do(app, monkeypatch):
    monkeypatch.setattr(app, "auto", False)
    source, temporary = interrupted(app)
    os.remove(temporary)
    assert app._recover_marked_source(source, app.s) is True
    assert os.listdir(app.s.error_folder) == ["queda.png"]
    assert any("Voltar para a fila" in line and "queda.png" in line for line in app.log_lines)


def test_watch_mode_also_redoes_it_and_only_trusts_our_temporary(app, monkeypatch):
    from autorip import watcher
    monkeypatch.setattr(app, "auto", False)
    source, temporary = interrupted(app)
    marker = read_archive_marker(source)
    other = os.path.join(app.home, "importante.txt")
    with open(other, "w", encoding="utf-8") as target:
        target.write("x")
    assert not server.still_unpublished(dict(marker, temporary=other))
    assert watcher._recover_marked(source, app.s, print, {}, {}) is False
    assert not os.path.exists(temporary) and os.path.exists(other) and os.path.isfile(source)
