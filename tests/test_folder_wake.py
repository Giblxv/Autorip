"""Hot folder acordada por eventos do sistema, com polling como reserva."""
import builtins
import sys
import threading
import time
import types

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


def test_cooldown_nao_ultrapassa_timeout_curto(monkeypatch):
    wake = watcher.FolderWake()
    sleeps = []
    monkeypatch.setattr(watcher.time, "monotonic", lambda: 100.1)
    # ``watcher.time`` é o módulo ``time`` do processo: só as pausas deste teste entram na conta.
    caller, real_sleep = threading.get_ident(), watcher.time.sleep
    monkeypatch.setattr(watcher.time, "sleep", lambda seconds: sleeps.append(seconds)
                        if threading.get_ident() == caller else real_sleep(seconds))
    wake._last = 100.0
    try:
        assert wake.wait(0.01) is False
        assert sleeps == [0.01]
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


def test_pasta_recriada_reativa_observer_sem_aguardar_backoff(tmp_path, monkeypatch):
    target = tmp_path / "recriada"
    wake = watcher.FolderWake()
    monkeypatch.setattr(watcher.FolderWake, "RETRY_SECONDS", 60)
    try:
        assert wake.watch(target) is False
        target.mkdir()
        assert wake.watch(target) is True
        wake.wait(0)
        (target / "arte.png").write_bytes(b"x")
        assert wake.wait(10) is True
    finally:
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


def test_trocar_de_pasta_descarta_evento_pendente_da_anterior(tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir(); second.mkdir()
    wake = watcher.FolderWake()
    try:
        assert wake.watch(first)
        wake._event.set()
        assert wake.watch(second)
        assert wake.wait(0.01) is False
    finally:
        wake.close()


def test_shutdown_impede_recriar_observador(tmp_path):
    wake = watcher.FolderWake()
    assert wake.watch(tmp_path)
    wake.shutdown()
    assert not wake.active
    assert wake.watch(tmp_path) is False and not wake.active


def test_observer_encerrado_e_recriado_no_proximo_ciclo(tmp_path, monkeypatch):
    events = types.ModuleType("watchdog.events")
    observers = types.ModuleType("watchdog.observers")
    watchdog_package = types.ModuleType("watchdog")
    watchdog_package.__path__ = []
    events.FileSystemEventHandler = type("FileSystemEventHandler", (), {})

    class FakeObserver:
        instances = []

        def __init__(self):
            self.alive = False
            self.instances.append(self)

        def is_alive(self):
            return self.alive

        def schedule(self, _handler, _path, recursive=False):
            assert recursive is False

        def start(self):
            self.alive = True

        def stop(self):
            self.alive = False

        def join(self, timeout=None):
            pass

    observers.Observer = FakeObserver
    monkeypatch.setitem(sys.modules, "watchdog", watchdog_package)
    monkeypatch.setitem(sys.modules, "watchdog.events", events)
    monkeypatch.setitem(sys.modules, "watchdog.observers", observers)

    wake = watcher.FolderWake()
    try:
        assert wake.watch(tmp_path) is True
        assert wake.active
        FakeObserver.instances[0].alive = False  # falha posterior à inicialização
        assert not wake.active
        assert wake.watch(tmp_path) is True
        assert len(FakeObserver.instances) == 2
        assert wake.active
    finally:
        wake.close()


def test_eventos_perdidos_acordam_varredura_de_reconciliacao(tmp_path, monkeypatch):
    events = types.ModuleType("watchdog.events")
    observers = types.ModuleType("watchdog.observers")
    watchdog_package = types.ModuleType("watchdog")
    watchdog_package.__path__ = []
    events.FileSystemEventHandler = type("FileSystemEventHandler", (), {})

    class FakeObserver:
        def __init__(self):
            self.alive = False
            self.handler = None

        def is_alive(self):
            return self.alive

        def schedule(self, handler, _path, recursive=False):
            assert recursive is False
            self.handler = handler

        def start(self):
            self.alive = True

        def stop(self):
            self.alive = False

        def join(self, timeout=None):
            pass

    observers.Observer = FakeObserver
    monkeypatch.setitem(sys.modules, "watchdog", watchdog_package)
    monkeypatch.setitem(sys.modules, "watchdog.events", events)
    monkeypatch.setitem(sys.modules, "watchdog.observers", observers)

    metrics = watcher.HotFolderMetrics()
    wake = watcher.FolderWake(metrics=metrics)
    try:
        assert wake.watch(tmp_path) is True
        assert wake.wait(0) is False
        wake._observer.handler.on_events_lost(object())
        wake._observer.handler.on_events_lost(object())
        assert wake.wait(0.01) is True
        assert wake.consume_reconciliation() is True
        assert wake.consume_reconciliation() is False
        snapshot = metrics.snapshot()
        assert snapshot["events_lost"] == 2
        assert snapshot["reconciliation_scans"] == 1
        assert snapshot["last_reconciliation_at"] is not None
    finally:
        wake.close()


def test_falha_ao_iniciar_observer_faz_join_antes_do_retry(tmp_path, monkeypatch):
    events = types.ModuleType("watchdog.events")
    observers = types.ModuleType("watchdog.observers")
    watchdog_package = types.ModuleType("watchdog")
    watchdog_package.__path__ = []
    events.FileSystemEventHandler = type("FileSystemEventHandler", (), {})

    class FailingObserver:
        instances = []

        def __init__(self):
            self.instances.append(self)
            self.stopped = False
            self.joined = False

        def is_alive(self):
            return False

        def schedule(self, _handler, _path, recursive=False):
            assert recursive is False

        def start(self):
            raise RuntimeError("falha de inicializacao")

        def stop(self):
            self.stopped = True

        def join(self, timeout=None):
            assert timeout == 2
            self.joined = True

    observers.Observer = FailingObserver
    monkeypatch.setitem(sys.modules, "watchdog", watchdog_package)
    monkeypatch.setitem(sys.modules, "watchdog.events", events)
    monkeypatch.setitem(sys.modules, "watchdog.observers", observers)
    monkeypatch.setattr(watcher.FolderWake, "RETRY_SECONDS", 0)

    wake = watcher.FolderWake()
    try:
        assert wake.watch(tmp_path) is False
        assert FailingObserver.instances[0].stopped
        assert FailingObserver.instances[0].joined
        assert not wake.active
    finally:
        wake.shutdown()
