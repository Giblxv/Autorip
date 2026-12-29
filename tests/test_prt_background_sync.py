"""fsync parcial em segundo plano: mesmo arquivo, fsync final preservado."""
import os
import threading

import numpy as np
import pytest

from autorip import prt
from autorip.prt import PrtWriter


def _write(path, step, blocks=6, rows=40, dots=400, monkeypatch=None):
    if monkeypatch is not None:
        monkeypatch.setattr(PrtWriter, "SYNC_STEP_BYTES", step)
    rng = np.random.default_rng(9)
    writer = PrtWriter(str(path), 720, 2400, blocks * rows, dots, hash_output=True)
    for _ in range(blocks):
        planes = [rng.integers(0, 4, (rows, dots), dtype=np.uint8) for _ in range(12)]
        writer.write_block(planes)
    writer.close()
    return path.read_bytes(), writer.output_sha256


def test_bytes_e_hash_iguais_com_e_sem_sync_parcial(tmp_path, monkeypatch):
    synced = []
    real = os.fsync
    monkeypatch.setattr(prt.os, "fsync", lambda fd: synced.append(threading.current_thread().name) or real(fd))
    without = _write(tmp_path / "a.PRT", 10**12, monkeypatch=monkeypatch)
    calls_without = list(synced)
    synced.clear()
    with_sync = _write(tmp_path / "b.PRT", 1, monkeypatch=monkeypatch)
    assert with_sync == without
    assert calls_without == ["MainThread"]                      # só o fsync final
    assert "autorip-prt-sync" in synced and synced[-1] == "MainThread"


def test_erro_no_sync_parcial_impede_fechar_como_valido(tmp_path, monkeypatch):
    monkeypatch.setattr(PrtWriter, "SYNC_STEP_BYTES", 1)
    real = os.fsync
    failed = threading.Event()

    def failing(fd):
        if threading.current_thread().name == "autorip-prt-sync":
            failed.set()
            raise OSError(5, "erro de E/S simulado")
        return real(fd)

    monkeypatch.setattr(prt.os, "fsync", failing)
    writer = PrtWriter(str(tmp_path / "c.PRT"), 720, 2400, 2, 8)
    writer.write_block([np.zeros((1, 8), np.uint8)] * 12)
    assert failed.wait(2)
    writer._sync_thread.join(2)         # o erro só fica disponível quando a thread termina
    with pytest.raises(OSError, match="simulado"):
        writer.write_block([np.zeros((1, 8), np.uint8)] * 12)
    writer.discard()
    assert writer.f.closed


def test_discard_espera_o_sync_antes_de_fechar(tmp_path, monkeypatch):
    monkeypatch.setattr(PrtWriter, "SYNC_STEP_BYTES", 1)
    release = threading.Event()
    real = os.fsync
    closed_during_sync = []

    def slow(fd):
        if threading.current_thread().name == "autorip-prt-sync":
            release.wait(5)
            closed_during_sync.append(writer.f.closed)
        return real(fd)

    monkeypatch.setattr(prt.os, "fsync", slow)
    writer = PrtWriter(str(tmp_path / "d.PRT"), 720, 2400, 4, 8)
    writer.write_block([np.zeros((1, 8), np.uint8)] * 12)
    threading.Timer(0.2, release.set).start()
    writer.discard()
    assert closed_during_sync == [False] and writer.f.closed
