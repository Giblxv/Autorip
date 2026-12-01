"""Hot folder acordada por eventos do sistema, com polling como reserva."""
import builtins
import time

from autorip import watcher


def test_evento_acorda_antes_do_intervalo_de_polling(tmp_path):
    wake = watcher.FolderWake()
    try:
        assert wake.watch(tmp_path)
        wake.wait(0)  # descarta eventos anteriores
        started = time.monotonic()
        (tmp_path / "arte.png").write_bytes(b"x")
        assert wake.wait(10) is True
        assert time.monotonic() - started < 5
    finally:
        wake.close()


def test_sem_evento_espera_o_intervalo(tmp_path):
    wake = watcher.FolderWake()
    try:
        wake.watch(tmp_path)
        wake.wait(0)
        started = time.monotonic()
        assert wake.wait(0.6) is False
        assert time.monotonic() - started >= 0.5
    finally:
        wake.close()


def test_sem_watchdog_volta_ao_polling(tmp_path, monkeypatch):
    real_import = builtins.__import__

    def blocked(name, *args, **kwargs):
        if name.startswith("watchdog"):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", blocked)
    wake = watcher.FolderWake()
    assert wake.watch(tmp_path) is False and not wake.active
    started = time.monotonic()
    assert wake.wait(0.3) is False
    assert time.monotonic() - started >= 0.25
    wake.close()


def test_pasta_inexistente_nao_quebra_e_usa_polling(tmp_path):
    wake = watcher.FolderWake()
    assert wake.watch(tmp_path / "nao-existe") is False
    assert wake.wait(0.01) is False
    wake.close()


def test_rajada_de_eventos_respeita_intervalo_minimo(tmp_path):
    wake = watcher.FolderWake()
    try:
        wake.watch(tmp_path)
        wake.wait(0)
        started = time.monotonic()
        for index in range(5):
            (tmp_path / f"parte-{index}.png").write_bytes(b"x")
            wake.wait(1)
        # cinco acordadas seguidas não podem passar de ~4 por segundo
        assert time.monotonic() - started >= 4 * watcher.FolderWake.MIN_INTERVAL * 0.9
    finally:
        wake.close()


def test_trocar_de_pasta_reinicia_observador(tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir(); second.mkdir()
    wake = watcher.FolderWake()
    try:
        assert wake.watch(first)
        assert wake.watch(first)  # mesma pasta: mantém
        assert wake.watch(second)
        wake.wait(0)
        (second / "arte.png").write_bytes(b"x")
        assert wake.wait(10) is True
    finally:
        wake.close()


def test_shutdown_impede_recriar_observador(tmp_path):
    wake = watcher.FolderWake()
    assert wake.watch(tmp_path)
    wake.shutdown()
    assert not wake.active
    assert wake.watch(tmp_path) is False and not wake.active
