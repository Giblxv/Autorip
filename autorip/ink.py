"""Estimativa de tinta e filme de um PRT pronto.

Conta as gotas de cada canal direto no arquivo (quatro pontos de 2 bits por
byte; níveis 1, 2 e 3 = gota pequena, média e grande) e converte em mililitros
quando o volume de cada gota é informado nas configurações. O arquivo é lido em
blocos e nunca é alterado; o resultado fica em cache pela identidade do arquivo.
"""
from __future__ import annotations

import os
import stat
import threading

import numpy as np

from .prt import HEADER_SIZE, read_header

CHUNK_BYTES = 64 << 20
# Uma linha contém todos os canais de uma vez. Mesmo com um arquivo esparso
# estruturalmente válido, um cabeçalho adulterado não deve fazer a estimativa
# reservar centenas de MiB antes de começar a contar.
MAX_COUNT_ROW_BYTES = 64 << 20
PICOLITERS_PER_ML = 1e9

# Para cada valor de byte: quantos dos quatro pontos têm nível 1, 2 e 3.
_LEVELS = np.array([[sum(1 for shift in (6, 4, 2, 0) if (value >> shift) & 3 == level)
                     for level in (1, 2, 3)] for value in range(256)], dtype=np.int64)

_cache: dict = {}
_cache_lock = threading.Lock()
_count_lock = threading.Lock()


def _cache_key(path):
    """Identidade do arquivo efetivamente lido por ``count_drops``.

    ``cached_count`` abre o caminho normalmente, portanto um symlink lê o
    alvo. Usar apenas ``lstat`` deixaria a contagem antiga válida quando o
    conteúdo do alvo mudasse sem que o próprio symlink mudasse. O ctime
    também é necessário para invalidar uma edição in-place que preserve
    tamanho e mtime deliberadamente.
    """
    info = os.stat(path, follow_symlinks=True)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("O PRT precisa ser um arquivo regular.")
    return (os.path.realpath(path), info.st_dev, info.st_ino, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def count_drops(path):
    """Gotas por canal e nível: ``levels[canal] == [pequenas, médias, grandes]``."""
    header = read_header(path)
    rows, channels, plane = header["n_rows"], header["n_channels"], header["plane_bytes"]
    histogram = np.zeros((channels, 256), dtype=np.int64)
    row_bytes = channels * plane
    if row_bytes > MAX_COUNT_ROW_BYTES:
        raise ValueError("linha PRT grande demais para estimar gotas com segurança.")
    rows_per_chunk = max(1, CHUNK_BYTES // row_bytes)
    buffer = np.empty(rows_per_chunk * row_bytes, dtype=np.uint8)
    # Leitura comum, sem memmap: no Windows um arquivo mapeado não pode ser
    # movido, e "✔ Impresso" logo depois desta estimativa falharia.
    with open(path, "rb") as source:
        source.seek(HEADER_SIZE)
        for start in range(0, rows, rows_per_chunk):
            count = min(rows_per_chunk, rows - start)
            view = memoryview(buffer)[:count * row_bytes]
            if source.readinto(view) != count * row_bytes:
                raise ValueError("corpo PRT truncado.")
            block = buffer[:count * row_bytes].reshape(count, channels, plane)
            for channel in range(channels):
                histogram[channel] += np.bincount(block[:, channel, :].ravel(), minlength=256)
    # O preenchimento no fim de cada linha é zero: não conta como gota.
    levels = histogram @ _LEVELS
    return dict(n_rows=rows, n_dots=header["n_dots"], n_channels=channels,
                dpi_x=header["dpi_x"], dpi_y=header["dpi_y"], levels=levels.tolist())


def cached_count(path):
    key = _cache_key(path)
    with _cache_lock:
        if key in _cache:
            return _cache[key]
    with _count_lock:                      # um arquivo grande por vez
        # Outra thread pode ter contado o mesmo arquivo enquanto esperávamos
        # pelo lock; não repita uma leitura grande já publicada no cache.
        with _cache_lock:
            if key in _cache:
                return _cache[key]
        result = count_drops(path)
    with _cache_lock:
        if len(_cache) >= 64:
            _cache.pop(next(iter(_cache)))
        _cache[key] = result
    return result


def channel_names(settings, n_channels):
    names = dict(enumerate(list(getattr(settings, "channel_order", ["K", "C", "M", "Y"]))[:4]))
    for plane in getattr(settings, "white_planes", []) or []:
        names[plane] = "Branco"
    if getattr(settings, "print_mode", "dtf") == "dtf_uv":
        names[getattr(settings, "varnish_plane", 5)] = "Verniz"
    return [names.get(index, f"Canal {index + 1}") for index in range(n_channels)]


def _validated_levels(counts, names):
    """Valida a forma do histograma antes de produzir uma estimativa."""
    levels = counts.get("levels") if isinstance(counts, dict) else None
    if not isinstance(levels, list) or not levels:
        raise ValueError("contagem de gotas invalida: canais ausentes.")
    if not isinstance(names, (list, tuple)) or len(names) != len(levels):
        raise ValueError("contagem de gotas invalida: nomes e canais divergentes.")
    for channel in levels:
        if (not isinstance(channel, list) or len(channel) != 3
                or any(type(value) is not int or value < 0 for value in channel)):
            raise ValueError("contagem de gotas invalida: cada canal precisa de tres niveis inteiros.")
    return levels


def estimate(counts, names, drop_pl=(0.0, 0.0, 0.0), margins_cm=0.0, ink_price_per_liter=0.0,
             film_price_per_m2=0.0):
    """Resumo por canal (só os que têm tinta) e filme usado."""
    levels = _validated_levels(counts, names)
    area_dots = counts["n_rows"] * counts["n_dots"]
    used = [any(channel[level] for channel in levels) for level in range(3)]
    configured = any(volume > 0 for volume in drop_pl)
    # Só converte para mL quando todo tamanho de gota usado no PRT tem volume: um nível em 0
    # subestimaria o consumo sem avisar.
    has_volume = configured and all(drop_pl[i] > 0 for i in range(3) if used[i])
    channels = []
    total_ml = 0.0
    for name, (small, medium, large) in zip(names, levels):
        drops = small + medium + large
        if not drops:
            continue
        item = dict(name=name, drops=drops, coverage=round(100 * drops / area_dots, 2) if area_dots else 0.0)
        if has_volume:
            ml = (small * drop_pl[0] + medium * drop_pl[1] + large * drop_pl[2]) / PICOLITERS_PER_ML
            item["ml"] = round(ml, 3)
            total_ml += ml
        channels.append(item)
    width_cm = counts["n_dots"] / counts["dpi_x"] * 2.54
    length_cm = counts["n_rows"] / counts["dpi_y"] * 2.54
    result = dict(channels=channels, film_width_cm=round(width_cm, 2),
                  film_length_cm=round(length_cm, 2),
                  film_m2=round(width_cm * length_cm / 10_000, 4))
    if has_volume:
        result["total_ml"] = round(total_ml, 3)
    elif configured:
        result["missing_drop_sizes"] = [label for label, needed, volume
                                        in zip(("pequena", "média", "grande"), used, drop_pl)
                                        if needed and volume <= 0]
    cost = 0.0
    if has_volume and ink_price_per_liter > 0:
        result["ink_cost"] = round(total_ml / 1000 * ink_price_per_liter, 2)
        cost += result["ink_cost"]
    if film_price_per_m2 > 0:
        result["film_cost"] = round(result["film_m2"] * film_price_per_m2, 2)
        cost += result["film_cost"]
    if "ink_cost" in result or "film_cost" in result:
        result["total_cost"] = round(cost, 2)
    return result
