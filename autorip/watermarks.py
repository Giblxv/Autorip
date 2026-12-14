"""Miniaturas de marca reutilizadas, sem reter o raster original ou seus metadados."""
from collections import OrderedDict
import os
import stat
import threading
import time

from .imaging import Image

MAX_WATERMARK_CACHE_ENTRIES = 16
MAX_WATERMARK_CACHE_BYTES = 1024 * 1024
WATERMARK_CACHE_SECONDS = 60


class _PendingDecode:
    """Estado de uma decodificação que deve ser compartilhada entre threads."""

    def __init__(self):
        self.done = threading.Event()
        self.error = None


def _signature(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _identity(path):
    entry = os.stat(path, follow_symlinks=False)
    link = _signature(entry) if stat.S_ISLNK(entry.st_mode) else None
    target = os.stat(path) if link is not None else entry
    if not stat.S_ISREG(target.st_mode):
        raise ValueError('A marca precisa ser um arquivo regular.')
    return os.path.normcase(os.path.realpath(path)), _signature(target), link


class WatermarkCache:
    def __init__(self):
        self._images = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()
        self._pending = {}
        self._generation = 0

    def clear(self):
        """Descarta imagens prontas e invalida decodificações ainda em curso."""
        with self._lock:
            images = [cached[0] for cached in self._images.values()]
            self._images.clear()
            self._bytes = 0
            self._generation += 1
        for image in images:
            image.close()

    def get(self, path, bounds, loader):
        while True:
            identity = _identity(path)
            key = (identity, tuple(bounds))
            with self._lock:
                cached = self._images.get(key)
                if cached is not None:
                    previous, created = cached
                    if time.monotonic() - created < WATERMARK_CACHE_SECONDS:
                        self._images.move_to_end(key)
                        return previous.copy()
                    self._images.pop(key)
                    self._bytes -= previous.width * previous.height * 4
                    previous.close()
                pending = self._pending.get(key)
                if pending is None:
                    pending = _PendingDecode()
                    self._pending[key] = pending
                    owner = True
                    generation = self._generation
                else:
                    owner = False
            if owner:
                break
            pending.done.wait()
            if pending.error is not None:
                raise pending.error
            # O proprietário pode ter recusado o cache porque o arquivo mudou
            # durante a leitura ou porque a miniatura excede o orçamento. Nesse
            # caso, repita a consulta sem acumular chamadas recursivas e sem
            # compartilhar um Image que o consumidor concorrente poderia fechar.
        # Preserve a abertura por caminho: TIFF RGBA pode usar um caminho de
        # decode diferente quando recebe um objeto de arquivo em vez do nome.
        try:
            loaded = loader(path, bounds, orient=False)
            try:
                # Image.copy mantém ICC/EXIF em info. Retenha só os pixels pequenos.
                image = Image.frombytes('RGBA', loaded.size, loaded.tobytes())
            finally:
                loaded.close()
            try:
                stable = _identity(path) == identity
            except (OSError, ValueError):
                stable = False
            size = image.width * image.height * 4
            if (stable and size <= MAX_WATERMARK_CACHE_BYTES
                    and MAX_WATERMARK_CACHE_ENTRIES > 0):
                with self._lock:
                    # A identidade foi validada antes de publicar; o evento
                    # pending impede outra decodificação para a mesma chave.
                    # Uma limpeza durante o decode também invalida este
                    # proprietário, evitando repovoar o cache com pixels velhos.
                    if generation == self._generation:
                        self._images[key] = (image.copy(), time.monotonic())
                        self._bytes += size
                        self._images.move_to_end(key)
                        while (len(self._images) > MAX_WATERMARK_CACHE_ENTRIES
                               or self._bytes > MAX_WATERMARK_CACHE_BYTES):
                            _, (previous, _) = self._images.popitem(last=False)
                            self._bytes -= previous.width * previous.height * 4
                            previous.close()
            return image
        except BaseException as error:
            pending.error = error
            raise
        finally:
            with self._lock:
                self._pending.pop(key, None)
                pending.done.set()
