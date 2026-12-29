"""Catálogo leve da fila PRT, com invalidação por identidade dos arquivos.

O cache é somente para consulta: ações de mover/excluir continuam validando o
arquivo real. Nenhum caminho ou conteúdo é persistido fora do diretório do app.
"""
import math
import os
import stat
import threading
from urllib.parse import urlencode

from .prt import read_header

MAX_CACHED_PRINTS = 512


def _signature(info):
    # ctime é tempo de alteração de metadados no POSIX e criação no Windows;
    # não representa uma mudança no PRT e gerava releituras inúteis do catálogo.
    # inode, tamanho e mtime_ns distinguem trocas atômicas e conteúdo alterado.
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _optional_signature(path):
    try:
        info = os.stat(path, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode):
            return None
        return (info.st_mode, *_signature(info))
    except OSError:
        return None


def _metadata_dimensions(value):
    """Aceita dimensões físicas finitas; sidecar inválido não oculta o PRT."""
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        return None
    width, height = value
    if isinstance(width, bool) or isinstance(height, bool):
        return None
    try:
        width, height = float(width), float(height)
    except (TypeError, ValueError, OverflowError):
        return None
    if not (math.isfinite(width) and math.isfinite(height) and width > 0 and height > 0):
        return None
    return width, height


class PrintCatalog:
    def __init__(self):
        self._cache = {}
        # Um PRT ainda sendo copiado pode falhar no cabeçalho por vários
        # ciclos de polling. A assinatura evita reabrir o mesmo conteúdo
        # inválido, mas qualquer troca/crescimento permite nova tentativa.
        self._invalid = {}
        self._lock = threading.Lock()

    def list_prints(self, folder, margins, thumbnail_folder, read_metadata, read_note=lambda _path: ""):
        with self._lock:
            return self._scan(folder, margins, thumbnail_folder, read_metadata, read_note)

    def _scan(self, folder, margins, thumbnail_folder, read_metadata, read_note):
        previous, current, result = self._cache, {}, []
        seen_prt_paths = set()
        try:
            entries = os.scandir(folder)
        except (FileNotFoundError, NotADirectoryError):
            self._cache = {}
            self._invalid = {}
            return []
        with entries:
            for entry in entries:
                if not entry.name.lower().endswith(".prt"):
                    continue
                seen_prt_paths.add(entry.path)
                key = None
                try:
                    info = entry.stat(follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    key = (_signature(info), _optional_signature(entry.path + ".meta.json"))
                    if self._invalid.get(entry.path) == key:
                        continue
                    cached = previous.get(entry.path)
                    if cached is not None and cached[0] == key:
                        header, metadata, note = cached[1]
                    else:
                        header = read_header(entry.path)
                        metadata = _metadata_dimensions(read_metadata(entry.path))
                        note = read_note(entry.path)
                    self._invalid.pop(entry.path, None)
                    if len(current) < MAX_CACHED_PRINTS:
                        current[entry.path] = (key, (header, metadata, note))
                    rows = header["n_rows"] - int(sum(margins) * header["dpi_y"])
                    width, height = metadata if metadata is not None else (
                        header["n_dots"] / header["dpi_x"] * 2.54,
                        max(rows, 0) / header["dpi_y"] * 2.54)
                    stem = os.path.splitext(entry.name)[0]
                    thumb = _optional_signature(os.path.join(thumbnail_folder, stem + ".jpg"))
                    version = ".".join(map(str, thumb)) if thumb else "missing"
                    item = dict(name=entry.name, mb=round(info.st_size / 1048576, 1),
                                mtime=int(info.st_mtime), width_cm=round(width, 2),
                                height_cm=round(height, 2),
                                film_cm=round(header["n_rows"] / header["dpi_y"] * 2.54, 2),
                                thumb="/api/thumb?" + urlencode({"name": stem, "v": version}))
                    if note:
                        item["note"] = note
                    # Preserve nanossegundos para o FIFO e desempate por nome estável.
                    result.append((info.st_mtime_ns, entry.name.casefold(), entry.name, item))
                except (OSError, ValueError, TypeError, KeyError, OverflowError):
                    # Um arquivo que sumiu ou está inválido não bloqueia os demais.
                    # Não repita a mesma leitura cara até o produtor publicar
                    # novos bytes (a assinatura muda em uma troca atômica).
                    if key is not None:
                        self._invalid[entry.path] = key
                    continue
        # Arquivos inválidos podem ser removidos enquanto a pasta é usada. Não
        # retenha seus caminhos no cache até atingir o limite global.
        self._invalid = {path: key for path, key in self._invalid.items()
                         if path in seen_prt_paths}
        if len(self._invalid) > MAX_CACHED_PRINTS:
            self._invalid = dict(list(self._invalid.items())[-MAX_CACHED_PRINTS:])
        self._cache = current
        result.sort(key=lambda row: row[:3])
        return [row[3] for row in result]
