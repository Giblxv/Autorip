"""Limpeza opcional de PRTs impressos antigos."""
import os
import time

import pytest

from autorip import server as server_module
from autorip.config import Settings
from tests.test_job_queue import idle_app  # noqa: F401  (fixture sem o observador real)


def _prt(folder, name, age_days, now):
    path = os.path.join(folder, name)
    with open(path, "wb") as handle:
        handle.write(b"x" * 1000)
    stamp = now - age_days * 86400
    os.utime(path, (stamp, stamp))
    return path


def test_desligado_por_padrao_nao_apaga(idle_app):
    assert Settings().printed_retention_days == 0
    now = time.time()
    old = _prt(idle_app.s.printed_folder, "velho.PRT", 400, now)
    assert idle_app._clean_printed(now=now, force=True) == 0 and os.path.exists(old)


def test_apaga_so_prt_antigo_e_seu_sidecar(idle_app):
    idle_app.s.printed_retention_days = 30
    folder = idle_app.s.printed_folder
    now = time.time()
    old = _prt(folder, "velho.PRT", 31, now)
    with open(old + ".meta.json", "w") as meta:
        meta.write("{}")
    recent = _prt(folder, "novo.PRT", 29, now)
    other = _prt(folder, "nota.txt", 400, now)
    os.mkdir(os.path.join(folder, "sub.PRT"))
    assert idle_app._clean_printed(now=now, force=True) == 1
    assert not os.path.exists(old) and not os.path.exists(old + ".meta.json")
    assert os.path.exists(recent) and os.path.exists(other) and os.path.isdir(os.path.join(folder, "sub.PRT"))
    assert any("Limpeza: 1 PRT(s)" in line for line in idle_app.log_lines)


def test_nao_apaga_prt_substituido_durante_a_varredura(idle_app, monkeypatch):
    idle_app.s.printed_retention_days = 30
    folder = idle_app.s.printed_folder
    now = time.time()
    path = _prt(folder, "velho.PRT", 31, now)
    original_stat = os.stat
    replaced = {"done": False}

    def stat_with_replacement(value, *args, **kwargs):
        if os.path.abspath(value) == os.path.abspath(path) and not replaced["done"]:
            replaced["done"] = True
            os.replace(path, path + ".new")
            os.rename(path + ".new", path)
            with open(path, "wb") as handle:
                handle.write(b"novo")
            os.utime(path, (now, now))
        return original_stat(value, *args, **kwargs)

    monkeypatch.setattr(server_module.os, "stat", stat_with_replacement)

    assert idle_app._clean_printed(now=now, force=True) == 0
    assert os.path.exists(path)


def test_sidecar_recriado_nao_e_apagado_apos_prt_antigo(idle_app, monkeypatch):
    idle_app.s.printed_retention_days = 30
    folder = idle_app.s.printed_folder
    now = time.time()
    path = _prt(folder, "velho.PRT", 31, now)
    metadata = path + ".meta.json"
    with open(metadata, "w") as handle:
        handle.write("antigo")
    original_stat = os.stat
    metadata_stat_calls = {"count": 0}

    def stat_with_sidecar_replacement(value, *args, **kwargs):
        result = original_stat(value, *args, **kwargs)
        if os.path.abspath(value) == os.path.abspath(metadata):
            metadata_stat_calls["count"] += 1
            if metadata_stat_calls["count"] == 1:
                os.replace(metadata, metadata + ".new")
                os.rename(metadata + ".new", metadata)
                with open(metadata, "w") as handle:
                    handle.write("novo")
        return result

    monkeypatch.setattr(server_module.os, "stat", stat_with_sidecar_replacement)

    assert idle_app._clean_printed(now=now, force=True) == 1
    assert open(metadata).read() == "novo"


@pytest.mark.skipif(os.name == "nt", reason="symlink exige privilégio no Windows")
def test_nao_segue_link(idle_app, tmp_path):
    idle_app.s.printed_retention_days = 1
    now = time.time()
    target = _prt(str(tmp_path), "fora.PRT", 100, now)
    os.symlink(target, os.path.join(idle_app.s.printed_folder, "link.PRT"))
    idle_app._clean_printed(now=now, force=True)
    assert os.path.exists(target)


def test_no_maximo_uma_vez_por_hora(idle_app):
    idle_app.s.printed_retention_days = 1
    now = time.time()
    idle_app._clean_printed(now=now, force=True)
    _prt(idle_app.s.printed_folder, "velho.PRT", 10, now)
    assert idle_app._clean_printed(now=now) == 0                     # ainda dentro da hora
    assert idle_app._clean_printed(now=now, force=True) == 1


def test_validacao():
    for bad in (-1, 3651, 1.5, True):
        with pytest.raises(ValueError):
            Settings(printed_retention_days=bad).validate()
