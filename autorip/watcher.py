"""Observacao de hot-folder com journal duravel, locks e recuperação de arquivamento."""
import contextlib
import os
import shutil
import stat
import threading
import time
import traceback
from .config import Settings
from .engine import NotEnoughSpace, Rip
from .os_errors import is_disk_full
from .paths import (ProcessLock, archive_marker_path, move_unique, next_available_path,
                    read_archive_marker, remove_archive_marker, write_archive_marker,
                    file_sha256, file_signature, source_signature_matches)
from .journal import (journal_info, marked_output, never_published, reconcile, require_same_source,
                      still_unpublished, write_output_metadata)

EXTS = (".png", ".tif", ".tiff", ".jpg", ".jpeg", ".webp")
RETRY_SPACE_MIN_SECONDS = 2.0
RETRY_SPACE_MAX_SECONDS = 60.0


def _retryable_space_error(error, settings):
    """Só retenta a estimativa se o volume puder comportar o trabalho após liberar espaço."""
    if is_disk_full(error):
        return True
    if not isinstance(error, NotEnoughSpace):
        return False
    folders = [settings.output_folder]
    temporary = getattr(settings, "temp_folder", "")
    if temporary:
        folders.append(temporary)
    volumes = {}
    try:
        for folder in folders:
            info = os.stat(folder)
            volumes.setdefault(info.st_dev, shutil.disk_usage(folder).total)
    except OSError:
        return False
    return bool(volumes) and all(error.needed <= total for total in volumes.values())


class HotFolderMetrics:
    """Contadores locais e agregados da recuperação do observador."""

    def __init__(self):
        self._lock = threading.Lock()
        self._events_lost = 0
        self._reconciliation_scans = 0
        self._last_reconciliation_at = None

    def event_lost(self):
        with self._lock:
            self._events_lost += 1

    def reconciliation_scan(self):
        with self._lock:
            self._reconciliation_scans += 1
            self._last_reconciliation_at = time.strftime(
                "%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    def snapshot(self):
        with self._lock:
            return {"events_lost": self._events_lost,
                    "reconciliation_scans": self._reconciliation_scans,
                    "last_reconciliation_at": self._last_reconciliation_at}


HOT_FOLDER_METRICS = HotFolderMetrics()


def _signature(path):
    info = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        return None
    return file_signature(info)


def _stable_files(paths, wait=1.0):
    """Observa o lote na mesma janela e revalida cada arquivo antes de liberá-lo.

    A segunda assinatura é lida ao consumir o iterador, inclusive para arquivos
    que mudaram enquanto os anteriores eram processados. Nenhuma thread extra.
    """
    observed = []
    for path in paths:
        try:
            first = _signature(path)
        except OSError:
            continue
        if first is not None and first[2] > 0:
            observed.append((path, first))
    if not observed:
        return
    time.sleep(max(0, wait))
    for path, first in observed:
        try:
            if first == _signature(path):
                yield path, first
        except OSError:
            continue


class FolderWake:
    """Acorda a varredura quando o sistema avisa mudança na hot folder.

    Usa watchdog (ReadDirectoryChangesW no Windows) quando disponível; sem ele,
    ou se a pasta não puder ser observada (ex.: alguns compartilhamentos de
    rede), wait() apenas espera o intervalo de polling, como antes.
    """

    MIN_INTERVAL = 0.25
    RETRY_SECONDS = 30.0

    def __init__(self, metrics=None):
        self._event = threading.Event()
        self._metrics = metrics or HOT_FOLDER_METRICS
        self._reconciliation_pending = False
        self._reconciliation_lock = threading.Lock()
        self._observer = None
        self._path = None
        self._last = 0.0
        self._shut = False
        self._unavailable = False
        self._retry_at = 0.0
        self._retry_missing = False

    @property
    def active(self):
        observer = self._observer
        return observer is not None and observer.is_alive()

    def watch(self, path):
        if self._shut:
            return False
        path = os.path.normcase(os.path.realpath(path))
        if path == self._path:
            if self.active or self._unavailable:
                return self.active
            if time.monotonic() < self._retry_at:
                # Uma pasta ausente pode reaparecer antes do backoff terminar.
                # Nesse caso, reative o observer sem esperar a janela inteira.
                if not (self._retry_missing and os.path.isdir(path)):
                    return False
        self.close()
        # Eventos pertencem à pasta observada. Não deixe uma alteração da
        # pasta anterior acordar a primeira varredura da nova pasta.
        self._event.clear()
        with self._reconciliation_lock:
            self._reconciliation_pending = False
        self._path = path
        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer
        except ImportError:
            self._unavailable = True   # sem a biblioteca, polling definitivo
            return False
        event = self._event
        metrics = self._metrics
        reconciliation_lock = self._reconciliation_lock
        wake = self

        class _Handler(FileSystemEventHandler):
            def on_any_event(self, _event):
                event.set()

            def on_events_lost(self, _event):
                # Um overflow do buffer nativo (inotify ou
                # ReadDirectoryChangesW) invalida a sequência de eventos já
                # recebida. A varredura completa é a forma segura de
                # reconciliar a hot-folder; não dependemos de um nome
                # específico que pode ter sido perdido.
                metrics.event_lost()
                with reconciliation_lock:
                    wake._reconciliation_pending = True
                event.set()

        observer = Observer()
        try:
            observer.schedule(_Handler(), path, recursive=False)
            observer.daemon = True
            observer.start()
        except Exception:
            try:
                observer.stop()
            except Exception:
                pass
            # start() pode criar a thread antes de falhar. Aguarde-a como em
            # close(), evitando deixar um observer parcial vivo durante o retry.
            try:
                observer.join(timeout=2)
            except Exception:
                pass
            # Pasta de rede ainda não montada etc.: tenta de novo mais tarde.
            self._retry_at = time.monotonic() + self.RETRY_SECONDS
            self._retry_missing = not os.path.isdir(path)
            return False
        self._observer = observer
        self._retry_missing = False
        return True

    def wait(self, timeout):
        """Espera até um evento ou `timeout`; retorna True se houve evento."""
        # Rajadas de eventos (cópia em andamento) não viram varredura contínua.
        pause = self.MIN_INTERVAL - (time.monotonic() - self._last)
        if pause > 0:
            # O throttle não pode transformar um timeout curto em uma espera
            # maior que a solicitada (em especial durante o encerramento).
            pause = min(pause, max(0.0, timeout))
            time.sleep(pause)
        fired = self._event.wait(max(0.0, timeout - max(0.0, pause)))
        self._event.clear()
        self._last = time.monotonic()
        return fired

    def consume_reconciliation(self):
        """Consome o pedido de varredura completa gerado por overflow."""
        with self._reconciliation_lock:
            if not self._reconciliation_pending:
                return False
            self._reconciliation_pending = False
        self._metrics.reconciliation_scan()
        return True

    def shutdown(self):
        """Encerra de vez: watch() deixa de recriar o observador."""
        self._shut = True
        self.close()

    def close(self):
        observer, self._observer, self._path = self._observer, None, None
        if observer is not None:
            try:
                observer.stop()
                observer.join(timeout=2)
            except Exception:
                pass


def _claim(src, processing_folder):
    return move_unique(src, processing_folder, os.path.basename(src))


def _archive_input(source, target, recovery, label, log):
    try:
        move_unique(source, target)
        remove_archive_marker(source)
        return True, ""
    except Exception as primary:
        try:
            move_unique(source, recovery)
            remove_archive_marker(source)
            warning = f"[AVISO] Falha ao arquivar em {label}; entrada preservada em {os.path.basename(recovery)}."
            log(warning)
            return True, warning
        except Exception as fallback:
            return False, f"falha no destino ({type(primary).__name__}) e no fallback ({type(fallback).__name__})"


def _recover_marked(source, s, log, archive_pending, seen):
    marker = read_archive_marker(source)
    if marker is None:
        if os.path.lexists(archive_marker_path(source)):
            # Journal ilegivel: nao e possivel provar que nenhum PRT foi publicado.
            # Manter arte e marcador originais para reconciliacao manual.
            log("[AVISO] Journal inválido em " + os.path.basename(source)
                + "; arte preservada para revisão manual, sem repetir RIP.")
            return True
        return False
    if not source_signature_matches(source, marker):
        log(f"[AVISO] Journal sem identidade correspondente; preservando {os.path.basename(source)} em erros.")
        recovery = os.path.join(s.hot_folder, ".autorip_archive_recovery")
        ok, message = _archive_input(source, s.error_folder, recovery, "pasta de erros", log)
        if not ok:
            archive_pending[source] = (s.error_folder, "pasta de erros", 0, time.monotonic() + 1)
            log(f"[AVISO] Entrada pendente de arquivamento: {message}")
        return True
    unpublished = still_unpublished(marker, s.printed_folder)
    if never_published(marker) or unpublished:
        if unpublished:
            with contextlib.suppress(OSError):
                os.remove(marker["temporary"])
        remove_archive_marker(source)
        if seen is not None:
            seen.pop(source, None)
        return False
    output = marked_output(marker)
    if marker["phase"] == "success" and not output:
        log(f"[AVISO] PRT do journal não confere ou não foi encontrado; {os.path.basename(source)} vai para erros para revisão.")
    if reconcile(marker, output):
        try: write_archive_marker(source, marker)
        except OSError: pass
    phase = marker["phase"]
    if phase == "success" and output and isinstance(marker.get("info"), dict) and not marker.get("metadata_written"):
        try:
            write_output_metadata(output, marker["info"], recovering=True)
            marker["metadata_written"] = True
            write_archive_marker(source, marker)
        except Exception as error:
            log(f"[AVISO] Recuperação aguardando sidecar ({type(error).__name__}).")
            return True
    target, label = ((s.done_folder, "pasta de concluídos") if phase == "success"
                     else (s.error_folder, "pasta de erros"))
    log(f"[RECUPERAÇÃO] Arquivando sem repetir o RIP: {os.path.basename(source)}")
    ok, message = _archive_input(source, target, os.path.join(s.hot_folder, ".autorip_archive_recovery"), label, log)
    if not ok:
        archive_pending[source] = (target, label, 0, time.monotonic() + 1)
        log(f"[AVISO] Entrada pendente de arquivamento: {message}")
    return True


def run_once(s: Settings, rip: Rip, log=print, seen=None, archive_pending=None, retry_pending=None):
    """Processa arquivos estaveis e retoma journals sem repetir um RIP já publicado."""
    s.canonicalize_folders()
    s.validate()
    for directory in (s.hot_folder, s.output_folder, s.printed_folder, s.done_folder, s.error_folder):
        os.makedirs(directory, exist_ok=True)
    processing_folder = os.path.join(s.hot_folder, ".autorip_processing")
    recovery_folder = os.path.join(s.hot_folder, ".autorip_archive_recovery")
    os.makedirs(processing_folder, exist_ok=True)
    if archive_pending is None:
        archive_pending = {}
    if retry_pending is None:
        retry_pending = {}

    now = time.monotonic()
    for path, data in list(archive_pending.items()):
        if not os.path.lexists(path):
            archive_pending.pop(path, None)
            continue
        target, label, attempt, next_try = data
        if next_try > now:
            continue
        ok, message = _archive_input(path, target, recovery_folder, label, log)
        if ok:
            archive_pending.pop(path, None)
        else:
            attempt += 1
            archive_pending[path] = (target, label, attempt, time.monotonic() + min(60, 2 ** attempt))
            log(f"[AVISO] Entrada pendente de arquivamento: {message}")

    pending = []
    # Recupera trabalhos deixados na pasta de processamento por uma interrupcao.
    for name in sorted(os.listdir(processing_folder)):
        path = os.path.join(processing_folder, name)
        if not name.lower().endswith(EXTS) or path in archive_pending:
            continue
        retry = retry_pending.get(path)
        if retry is not None and retry[1] > now:
            continue
        try:
            signature = _signature(path)
        except OSError:
            # A origem pode desaparecer depois de os.listdir().
            continue
        if signature is None:
            continue
        if _recover_marked(path, s, log, archive_pending, seen):
            continue
        if os.path.lexists(archive_marker_path(path)):
            remove_archive_marker(path)
            if seen is not None:
                seen.pop(path, None)
        pending.append(path)

    # Espera a origem estabilizar e a move sem substituir destinos concorrentes.
    candidates = (os.path.join(s.hot_folder, name) for name in sorted(os.listdir(s.hot_folder))
                  if name.lower().endswith(EXTS))
    for src, _ in _stable_files(candidates):
        try:
            pending.append(_claim(src, processing_folder))
        except OSError:
            continue

    n = 0
    candidates = (src for src in pending if src not in archive_pending)
    for src, signature in _stable_files(candidates, wait=0.25):
        if seen is not None and seen.get(src) == signature:
            continue
        if seen is not None:
            seen[src] = signature

        preferred = None
        marker = {"phase": "processing", "target": "done", "output_dir": s.output_folder,
                  "started_ns": time.time_ns(), "source_signature": list(signature),
                  "metadata_written": False}
        try:
            preferred = next_available_path(s.output_folder, os.path.splitext(os.path.basename(src))[0] + ".PRT")
            marker["output"] = os.path.basename(preferred)
            write_archive_marker(src, marker)
            log(f"[RIP] {os.path.basename(src)} ...")
            def before_publish(temporary_path, preview, marker=marker, src=src):
                require_same_source(signature, _signature(src))
                marker["output_sha256"] = preview.get("output_sha256") or file_sha256(temporary_path)
                marker["temporary"] = os.path.abspath(temporary_path)
                marker["info"] = journal_info(preview)
                write_archive_marker(src, marker)
            before_publish.requires_output_sha256 = True
            info = rip.process(src, preferred, before_publish=before_publish)
            out = info.pop("output_path")
            metadata_written = False
            try:
                write_output_metadata(out, info)
                metadata_written = True
            except Exception as metadata_error:
                log(f"[AVISO] Metadados auxiliares não gravados ({type(metadata_error).__name__}).")
            marker.update(phase="success", target="done", output=os.path.basename(out),
                          info=journal_info(info),
                          metadata_written=metadata_written)
            journal_persisted = False
            try:
                write_archive_marker(src, marker)
                journal_persisted = True
            except OSError as marker_error:
                log(f"[AVISO] Marcador de sucesso não atualizado ({type(marker_error).__name__}); será validado pelo PRT.")
        except Exception as error:
            if _retryable_space_error(error, s):
                attempt = retry_pending.get(src, (0, 0.0))[0] + 1
                delay = min(RETRY_SPACE_MAX_SECONDS,
                            RETRY_SPACE_MIN_SECONDS * 2 ** min(attempt - 1, 5))
                retry_pending[src] = (attempt, time.monotonic() + delay)
                if seen is not None:
                    seen.pop(src, None)
                log(f"[AVISO] Espaço insuficiente; {os.path.basename(src)} ficou preservada e será tentada de novo.")
                continue
            retry_pending.pop(src, None)
            marker.update(phase="error", target="error", error=traceback.format_exc()[-1000:])
            try: write_archive_marker(src, marker)
            except OSError: pass
            log(f"[ERRO] {os.path.basename(src)}\n{traceback.format_exc()}")
            ok, message = _archive_input(src, s.error_folder, recovery_folder, "pasta de erros", log)
            if not ok:
                archive_pending[src] = (s.error_folder, "pasta de erros", 0, time.monotonic() + 1)
                log(f"[ERRO] Entrada pendente de arquivamento: {message}")
            continue

        log(f"[OK ] {out}  {info['width_cm']:.2f}x{info['height_cm']:.2f} cm")
        n += 1
        retry_pending.pop(src, None)
        if metadata_written and journal_persisted:
            ok, message = _archive_input(src, s.done_folder, recovery_folder, "pasta de concluídos", log)
            if not ok:
                archive_pending[src] = (s.done_folder, "pasta de concluídos", 0, time.monotonic() + 1)
                log(f"[AVISO] Entrada pendente de arquivamento: {message}")
        else:
            log(f"[AVISO] Entrada mantida em processamento para recovery: {os.path.basename(src)}")

    if seen is not None:
        for path in list(seen):
            if not os.path.lexists(path):
                seen.pop(path, None)
    for path in list(retry_pending):
        if not os.path.lexists(path):
            retry_pending.pop(path, None)
    return n


def watch(s: Settings, log=print, stop=lambda: False):
    s.validate()
    s.canonicalize_folders()
    s.validate()
    locks = []
    wake = FolderWake()
    try:
        locks.append(ProcessLock(os.path.join(s.hot_folder, ".autorip.watch.lock")).acquire())
        locks.append(ProcessLock(os.path.join(s.output_folder, ".autorip.output.lock")).acquire())
        rip = Rip(s)
        seen = {}
        archive_pending = {}
        retry_pending = {}
        log(f"Observando: {s.hot_folder}")
        while not stop():
            # O observer pode terminar depois de iniciado. Revalidá-lo a cada
            # ciclo permite recriá-lo; enquanto isso, wait() mantém o polling.
            wake.watch(s.hot_folder)
            try:
                run_once(s, rip, log, seen, archive_pending, retry_pending)
            except Exception:
                log(f"[ERRO] Falha ao varrer a hot-folder\n{traceback.format_exc()}")
            wake.wait(max(0.5, s.poll_seconds))
    finally:
        wake.close()
        for lock in reversed(locks):
            lock.release()
