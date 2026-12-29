"""Prévia de um PRT pronto, lida das próprias gotas: lado, tamanho, branco e verniz antes de gastar filme.

A cor é aproximada (não aplica o perfil da impressora). O arquivo só é lido, por amostra de
linhas, sem mapear em memória: no Windows um arquivo mapeado não poderia ser movido logo depois.
"""
import io
import math
import threading

import numpy as np

from .ink import MAX_COUNT_ROW_BYTES, _cache_key
from .imaging import Image
from .prt import HEADER_SIZE, read_header

MAX_WIDTH, MAX_HEIGHT = 900, 2400
ROWS_PER_PIXEL = 4
# Quanto cada nível de gota (0 a 3) cobre do ponto; o sólido do RIP mistura pequenas e grandes.
_DROP = np.array([0.0, .55, .8, 1.0], dtype=np.float32)
_BYTE = np.array([sum(_DROP[(value >> shift) & 3] for shift in (6, 4, 2, 0)) / 4 for value in range(256)],
                 dtype=np.float32)
_GAIN = 1.3
LAYERS = ("tudo", "branco", "verniz")

_lock = threading.Lock()
_last = (None, None)


def coverage(path):
    """(cobertura 0..1 com forma (altura, largura, canais), cabeçalho), reduzida à tela."""
    header = read_header(path)
    rows, channels, plane = header["n_rows"], header["n_channels"], header["plane_bytes"]
    used = math.ceil(header["n_dots"] / 4)
    if channels * plane > MAX_COUNT_ROW_BYTES:
        raise ValueError("linha PRT grande demais para a prévia.")
    tall = (rows / header["dpi_y"]) / (header["n_dots"] / header["dpi_x"])
    width = max(1, min(MAX_WIDTH, used, int(MAX_HEIGHT / tall)))
    height = max(1, min(rows, round(width * tall)))
    edges = np.linspace(0, used, width + 1).astype(np.int64)
    sizes = np.diff(edges).astype(np.float32)
    out = np.zeros((height, width, channels), dtype=np.float32)
    row_bytes = channels * plane
    with open(path, "rb") as source:
        for y in range(height):
            first, last = y * rows // height, max(y * rows // height + 1, (y + 1) * rows // height)
            samples = np.unique(np.linspace(first, last - 1, min(ROWS_PER_PIXEL, last - first)).astype(np.int64))
            total = np.zeros((channels, width), dtype=np.float32)
            for row in samples:
                source.seek(HEADER_SIZE + int(row) * row_bytes)
                raw = source.read(row_bytes)
                if len(raw) != row_bytes:
                    raise ValueError("corpo PRT truncado.")
                line = np.frombuffer(raw, dtype=np.uint8).reshape(channels, plane)[:, :used]
                total += np.add.reduceat(_BYTE[line], edges[:-1], axis=1)
            out[y] = (total / sizes / len(samples)).T
    return np.clip(out * _GAIN, 0, 1, out=out), header


def _cached(path):
    global _last
    key = _cache_key(path)
    with _lock:                               # uma leitura por vez; trocar de camada não relê o arquivo
        if _last[0] != key:
            _last = (key, coverage(path))
        return _last[1]


def render(path, order, white_planes, varnish_plane=None, layer="tudo"):
    """PNG com transparência: por baixo dele o painel mostra a cor do tecido."""
    if layer not in LAYERS:
        raise ValueError("Escolha o que ver: tudo, branco ou verniz.")
    ink, _ = _cached(path)
    channels = ink.shape[2]

    def plane(index):
        return ink[:, :, index] if index is not None and 0 <= index < channels else np.zeros(ink.shape[:2], np.float32)

    white = np.max([plane(index) for index in white_planes], axis=0) if white_planes else plane(None)
    out = np.empty((*ink.shape[:2], 4), dtype=np.float32)
    if layer == "tudo":
        inks = {name: plane(index) for index, name in enumerate(order)}
        black = 1 - inks.get("K", plane(None))
        for band, name in enumerate("CMY"):
            out[:, :, band] = (1 - inks.get(name, plane(None))) * black
        strongest = np.max([inks.get(name, plane(None)) for name in "CMYK"], axis=0)
        # Sem branco por baixo, a tinta quase some no tecido escuro.
        out[:, :, 3] = np.maximum(white, strongest * (.55 if white_planes else 1))
    else:
        out[:, :, :3] = 1 if layer == "branco" else (.1, .75, .95)
        out[:, :, 3] = white if layer == "branco" else plane(varnish_plane)
    buffer = io.BytesIO()
    Image.fromarray((out * 255 + .5).astype(np.uint8), "RGBA").save(buffer, "PNG", compress_level=3)
    return buffer.getvalue()
