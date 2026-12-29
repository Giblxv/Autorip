"""Relatório aberto no Excel, arquivos presos por um instante e o pedido do WhatsApp na folha."""
import builtins
import os
import time
import zipfile

import pytest

from autorip import backup, paths, report

NOW = time.mktime((2026, 12, 29, 10, 0, 0, 0, 0, -1))
DAY, MONTH = "2026-12-29", "2026-12"


@pytest.fixture
def excel(tmp_path, monkeypatch):
    """O Excel aberto no arquivo do mês: ler pode, escrever não."""
    target, real, state = str(tmp_path / "relatorios" / f"{MONTH}.csv"), builtins.open, {"open": False}

    def guarded(path, mode="r", *args, **kwargs):
        if state["open"] and str(path) == target and set(mode) & set("wax+"):
            raise PermissionError(13, "O arquivo está sendo usado por outro processo", path)
        return real(path, mode, *args, **kwargs)
    monkeypatch.setattr(builtins, "open", guarded)
    state["path"] = target
    return state


def arts(home):
    return [line.split(";")[2] for line in report.day_csv(home, DAY).splitlines()[1:]]


def test_rows_written_while_excel_is_open_are_kept_and_join_later(tmp_path, excel):
    home = str(tmp_path)
    assert report.record(home, "RIP", "a.png", now=NOW) is True
    excel["open"] = True
    assert report.record(home, "Impresso", "b.png", now=NOW, note="Ação; Ana") is False
    assert report.record(home, "Impresso", "b.png", now=NOW, note="Ação; Ana") is False      # linha igual também conta
    assert arts(home) == ["a.png", "b.png", "b.png"] and report.day_summary(home, DAY)["printed"] == 2
    excel["open"] = False
    assert report.record(home, "RIP", "c.png", now=NOW) is True
    assert arts(home) == ["a.png", "b.png", "b.png", "c.png"]
    assert not os.path.exists(excel["path"] + ".espera")
    with open(excel["path"], "rb") as source:
        raw = source.read()
    assert raw.count(b"Data e hora") == 1 and raw.startswith(b"\xef\xbb\xbf")


def test_first_row_of_the_month_can_wait_too(tmp_path, excel):
    excel["open"] = True
    assert report.record(str(tmp_path), "RIP", "a.png", now=NOW) is False
    assert arts(str(tmp_path)) == ["a.png"]
    excel["open"] = False
    assert arts(str(tmp_path)) == ["a.png"] and os.path.isfile(excel["path"])


def test_power_cut_between_joining_and_deleting_does_not_repeat(tmp_path, excel):
    home = str(tmp_path)
    report.record(home, "RIP", "a.png", now=NOW)
    excel["open"] = True
    report.record(home, "RIP", "b.png", now=NOW)
    with open(excel["path"] + ".espera", "rb") as source:
        waiting = source.read()
    excel["open"] = False
    assert arts(home) == ["a.png", "b.png"]
    with open(excel["path"] + ".espera", "wb") as target:
        target.write(waiting)
    assert arts(home) == ["a.png", "b.png"]


def test_backup_takes_the_waiting_rows(tmp_path, excel):
    home = str(tmp_path)
    excel["open"] = True
    report.record(home, "RIP", "a.png", now=NOW)
    excel["open"] = False
    with open(tmp_path / "copia.zip", "wb") as target:
        backup.write(target, home, {}, "1")
    with zipfile.ZipFile(tmp_path / "copia.zip") as package:
        assert b"a.png" in package.read(f"relatorios/{MONTH}.csv")


def test_operator_hears_once_that_the_report_is_open_elsewhere(app, monkeypatch):
    results = iter([False, False, True, False])
    monkeypatch.setattr(report, "record", lambda *args, **kwargs: next(results))
    for _ in range(4):
        app._report("RIP", "a.png")
    assert sum("Excel" in line for line in app.log_lines) == 2       # uma vez a cada vez que ele fica preso


def test_short_lock_is_waited_out_and_a_real_refusal_still_shows(monkeypatch, tmp_path):
    pauses, tries = [], []
    monkeypatch.setattr(paths.time, "sleep", pauses.append)

    def locked(times):
        tries.append(1)
        if len(tries) <= times:
            raise PermissionError(13, "preso")
        return "ok"
    assert paths.patiently(locked, 3) == "ok" and len(pauses) == 3
    tries.clear()
    with pytest.raises(PermissionError):
        paths.patiently(locked, 99)
    with pytest.raises(FileNotFoundError):                             # outros erros não esperam
        paths.patiently(os.remove, tmp_path / "nada")
