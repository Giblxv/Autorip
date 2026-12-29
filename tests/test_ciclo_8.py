"""Cópia de segurança (baixar, toda semana, restaurar somando) e a tela de clientes."""
from datetime import date, timedelta
import io
import json
import os
import threading
import time
import zipfile

from PIL import Image
import pytest

from autorip import backup, report, server
from tests.test_ciclo_6 import CMYK, ask
from tests.test_server import panel                               # noqa: F401

NOON = time.mktime((2026, 11, 20, 12, 0, 0, 0, 0, -1))


def print_some(home, count, note="Ana", start=0):
    for number in range(start, start + count):
        report.record(home, "Impresso", f"arte{number}.PRT", width_cm=10, height_cm=50, now=NOON + number * 60, note=note)


def make(home, settings=None):
    output = io.BytesIO()
    backup.write(output, str(home), settings or {}, "9.9.9")
    return io.BytesIO(output.getvalue())


def test_restore_adds_what_is_missing_and_only_once(tmp_path):
    old, new = str(tmp_path / "velho"), str(tmp_path / "novo")
    print_some(old, 5)
    print_some(new, 2, start=3)                                    # os dois computadores têm as artes 3 e 4
    print_some(new, 2, note="Bia", start=60)
    copy = make(old, {"white_density": .7, "icc_path": str(CMYK)})
    summary, settings, brand = backup.restore(new, copy)
    assert summary == {"months": 1, "rows": 3, "icc": CMYK.name.replace(" .icc", ".icc"), "roll": False} and brand == {}
    assert settings["white_density"] == .7 and os.path.dirname(settings["icc_path"]) == os.path.join(new, "icc")
    assert backup.restore(new, copy)[0]["rows"] == 0
    rows = [line.split(";")[2] for line in report.month_csv(new, "2026-11").splitlines()[1:]]
    assert rows == [f"arte{n}.PRT" for n in (0, 1, 2, 3, 4, 60, 61)]
    print_some(new, 1, start=90)                                    # o arquivo reescrito continua aceitando linhas
    assert report.month_summary(new, "2026-11")["printed"] == 8


def test_two_equal_prints_in_the_same_second_stay_two(tmp_path):
    for _ in range(2):
        report.record(str(tmp_path / "a"), "Impresso", "x.PRT", width_cm=1, height_cm=1, now=NOON)
    copy = make(tmp_path / "a")
    assert backup.restore(str(tmp_path / "b"), copy)[0]["rows"] == 2
    assert backup.restore(str(tmp_path / "b"), copy)[0]["rows"] == 0


def test_a_strange_zip_changes_nothing(tmp_path):
    home = str(tmp_path / "casa")
    good = make(tmp_path / "vazio").getvalue()

    def zipped(**files):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as package:
            for name, data in files.items():
                package.writestr(name, data)
        return output.getvalue()

    for data in (b"", b"PK", good[:-30], zipped(a="b"), zipped(**{backup.MANIFEST: "[]", backup.SETTINGS: "{}"}),
                 zipped(**{backup.MANIFEST: '{"autorip_backup": 2}', backup.SETTINGS: "{}"})):
        with pytest.raises(ValueError, match="cópia de segurança"):
            backup.restore(home, io.BytesIO(data))
    assert not os.path.exists(home)
    extra = zipped(**{backup.MANIFEST: '{"autorip_backup": 1}', backup.SETTINGS: "{}", "../fora.txt": "x", "icc/../../f.icc": "x",
                      "relatorios/2026-13.csv": "x", "relatorios/2026-11.csv": "Data\n=cmd;Impresso\n", "icc/ruim.icc": "x"})
    assert backup.restore(home, io.BytesIO(extra))[0]["rows"] == 0
    assert not os.path.exists(tmp_path / "fora.txt") and not os.path.exists(tmp_path / "f.icc")


def test_weekly_copy_keeps_the_last_ones_and_foreign_files(tmp_path):
    folder, home, day = tmp_path / "drive", str(tmp_path / "casa"), date(2026, 1, 1)
    with pytest.raises(FileNotFoundError):
        backup.weekly(str(folder), home, {}, "1")
    folder.mkdir()
    (folder / "AutoRIP-copia-minha.zip").write_text("da pessoa")
    made = [bool(backup.weekly(str(folder), home, {}, "1", today=day + timedelta(days=n))) for n in range(100)]
    assert made.count(True) == 15 and made[:9] == [True, *[False] * 6, True, False]
    names = sorted(os.listdir(folder))
    assert len(names) == backup.KEEP_COPIES + 1 and "AutoRIP-copia-minha.zip" in names and names[-2] == "AutoRIP-copia-2026-04-09.zip"


def test_app_copies_without_secrets_and_warns_once(app, tmp_path, monkeypatch):
    said = []
    monkeypatch.setattr(app, "log", said.append)
    app.s.trello_token, app.s.webhook_url, app.s.white_density = "SEGREDO", "https://x.test/SEGREDO", .5
    app.s.backup_folder = str(tmp_path / "pendrive")
    for _ in range(3):
        app._backup_check_at = 0.0
        app._weekly_backup().join()
    assert [text.startswith("AVISO: a cópia de segurança não foi feita") for text in said] == [True]
    os.mkdir(app.s.backup_folder)
    app._backup_check_at = 0.0
    app._weekly_backup().join()
    assert app._weekly_backup() is None                              # só confere de novo daqui a uma hora
    assert said[-1].startswith("Cópia de segurança da semana") and len(os.listdir(app.s.backup_folder)) == 1
    with zipfile.ZipFile(os.path.join(app.s.backup_folder, os.listdir(app.s.backup_folder)[0])) as package:
        assert "SEGREDO" not in "".join(package.read(name).decode("utf-8", "replace") for name in package.namelist())
        assert json.loads(package.read(backup.SETTINGS))["white_density"] == .5


def test_routes_restore_and_list_customers(panel, tmp_path):                               # noqa: F811
    app = server.APP
    app.tokens.add("t")
    logo = io.BytesIO()
    Image.new("RGBA", (20, 10), "red").save(logo, "PNG")
    settings = {**app.backup_settings(), "white_density": .85, "hot_folder": str(tmp_path / "nao-existe"),
                "brand_logo": app.save_brand_image("brand_logo", logo.getvalue()), "trello_token": "INTRUSO"}
    print_some(str(tmp_path / "velho"), 3, note="Ana")
    print_some(str(tmp_path / "velho"), 1, note="", start=9)
    copy, hot = make(tmp_path / "velho", settings).getvalue(), app.s.hot_folder
    assert ask(panel, "/api/backup")[0] == 401 and ask(panel, "/api/backup/restore", data=copy)[0] == 401
    status, answer = ask(panel, "/api/backup/restore", "t", copy)
    assert (status, answer["rows"], answer["settings"], answer["folders_kept"]) == (200, 4, True, True)
    assert app.s.white_density == .85 and app.s.hot_folder == hot and app.s.trello_token == "" and os.path.isfile(app.s.brand_logo)
    app.s.sale_price_per_m = 60.0
    found = ask(panel, "/api/customers?month=2026-11", "t")[1]["customers"]
    assert [(item["name"], item["prints"], item["meters"], item["value"]) for item in found] == [("Ana", 3, 1.5, 90.0), ("", 1, .5, 30.0)]
    assert ask(panel, "/api/customers?month=2026-99", "t")[0] == 400
    assert ask(panel, "/api/backup/restore", "t", b"nada")[0] == 400


def test_printing_during_a_restore_loses_nothing(tmp_path):
    old, new = str(tmp_path / "a"), str(tmp_path / "b")
    print_some(old, 200)
    copy = make(old).getvalue()
    threads = [threading.Thread(target=print_some, args=(new, 40, "Bia", 1000 + 100 * n)) for n in range(4)]
    threads += [threading.Thread(target=lambda: backup.restore(new, io.BytesIO(copy))) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert report.month_summary(new, "2026-11")["printed"] == 360
