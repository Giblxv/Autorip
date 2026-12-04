"""Morfologia circular em milímetros, respeitando os dois eixos de DPI.

EDT evita kernels retangulares grandes. Fora da imagem sempre é fundo;
nenhuma operação pode criar branco em uma máscara inteiramente vazia.
"""
import math

import numpy as np
from scipy import ndimage as ndi


def _parameters(mask, mm, dpi_x, dpi_y):
    if not all(math.isfinite(v) and v > 0 for v in (dpi_x, dpi_y)):
        raise ValueError("O DPI precisa ser positivo e finito.")
    if not math.isfinite(mm) or mm < 0:
        raise ValueError("O raio precisa ser positivo ou zero e finito.")
    mask = np.asarray(mask, dtype=bool)
    if mask.ndim != 2 or not mask.size:
        raise ValueError("A mascara precisa ser uma matriz 2-D nao vazia.")
    return mask, mm / 25.4, (1.0 / dpi_y, 1.0 / dpi_x)


def dilate(mask, mm, dpi_x, dpi_y):
    mask, radius, sampling = _parameters(mask, mm, dpi_x, dpi_y)
    if not radius or not mask.any():
        return mask
    # Sem primeiro plano, EDT(~mask) mediria uma borda virtual e criaria tinta.
    return _within(mask, radius, sampling)


def erode(mask, mm, dpi_x, dpi_y):
    """Recua o primeiro plano; a borda externa também participa da erosão."""
    mask, radius, sampling = _parameters(mask, mm, dpi_x, dpi_y)
    if not radius or not mask.any():
        return mask
    if mask.all():
        # O fundo mais próximo está em uma das quatro bordas externas.
        axes = []
        for size, step in zip(mask.shape, sampling):
            distance = np.minimum(np.arange(1, size + 1, dtype=np.float64),
                                  np.arange(size, 0, -1, dtype=np.float64))
            distance *= step
            np.square(distance, out=distance)
            np.sqrt(distance, out=distance)
            axes.append(distance > radius)
        return axes[0][:, None] & axes[1][None, :]
    bounds = _compact_bounds(mask)
    if bounds is not None:
        y0, y1, x0, x1 = bounds
        out = np.zeros(mask.shape, dtype=bool)
        out[y0:y1, x0:x1] = _erode_region(mask[y0:y1, x0:x1], radius, sampling)
        return out
    return _erode_region(mask, radius, sampling)


def _compact_bounds(mask):
    """O suporte pode ser recortado; não materialize coordenadas de todos os pixels."""
    rows = np.flatnonzero(mask.any(axis=1))
    columns = np.flatnonzero(mask.any(axis=0))
    y0, y1 = int(rows[0]), int(rows[-1]) + 1
    x0, x1 = int(columns[0]), int(columns[-1]) + 1
    return (y0, y1, x0, x1) if (y1-y0)*(x1-x0) < mask.size * .75 else None


def _erode_region(mask, radius, sampling):
    widths = _row_widths(radius, sampling)
    if _use_shifts(widths):
        # Mantém o pixel sem fundo a até `radius`. Fora da imagem é fundo: em vez
        # de cercar a máscara com fundo, zere a faixa da borda que o disco alcança
        # (R = len(widths) - 1 linhas e widths[0] colunas), o mesmo resultado.
        out = _dilate_by_shifts(~mask, widths)
        np.logical_not(out, out=out)
        reach_y, reach_x = len(widths) - 1, widths[0]
        if reach_y:
            out[:reach_y] = False
            out[-reach_y:] = False
        if reach_x:
            out[:, :reach_x] = False
            out[:, -reach_x:] = False
        return out
    padded = np.pad(mask, 1, constant_values=False)
    distance = _distance(padded, sampling=sampling)
    return (distance > radius)[1:-1, 1:-1]


# Acima deste número de deslocamentos, a EDT (custo fixo) fica mais barata.
MAX_SHIFT_PASSES = 160


def _row_widths(radius, sampling):
    """widths[dy]: maior |dx| com distância física <= radius no deslocamento dy.

    Usa a mesma aritmética float64 de _distance(), de modo que o disco discreto
    é exatamente o conjunto de deslocamentos que a EDT aceitaria.
    """
    sy, sx = sampling
    widths = []
    dx = int(math.floor(radius / sx)) + 1
    while True:
        dy = len(widths)
        vertical = np.float64(dy) * sy
        vertical *= vertical
        while dx >= 0:
            horizontal = np.float64(dx) * sx
            horizontal *= horizontal
            if np.sqrt(vertical + horizontal) <= radius:
                break
            dx -= 1
        if dx < 0:
            return widths
        widths.append(dx)


def _use_shifts(widths):
    return 2 * (len(widths) + widths[0]) <= MAX_SHIFT_PASSES


def _dilate_by_shifts(mask, widths):
    """Dilatação exata pelo disco discreto, com ORs de fatias deslocadas.

    Percorre dy do maior para o menor: a largura horizontal só cresce, então
    um único buffer acumula a dilatação horizontal sem cópias por largura.
    Trabalha em bits (64 pixels por palavra): os mesmos ORs, 8× menos memória
    lida e escrita. Bits além da largura nunca voltam como origem e são
    descartados no fim, então o resultado é idêntico ao da versão em bool.
    """
    mask = np.ascontiguousarray(mask, dtype=bool)
    height, width = mask.shape
    words = (width + 63) // 64
    packed = np.packbits(mask, axis=1, bitorder="little")
    source = np.zeros((height, words * 8), np.uint8)
    source[:, :packed.shape[1]] = packed
    del packed
    source = source.view("<u8")
    horizontal = source.copy()
    reached = 0
    out = np.zeros_like(source)
    for dy in range(len(widths) - 1, -1, -1):
        while reached < widths[dy]:
            reached += 1
            if reached < width:
                _or_shifted(horizontal, source, reached)
                _or_shifted(horizontal, source, -reached)
        if dy == 0:
            np.bitwise_or(out, horizontal, out=out)
        elif dy < height:
            np.bitwise_or(out[dy:], horizontal[:-dy], out=out[dy:])
            np.bitwise_or(out[:-dy], horizontal[dy:], out=out[:-dy])
    result = np.unpackbits(out.view(np.uint8), axis=1, count=width, bitorder="little")
    return result.view(bool)


def _or_shifted(dst, src, shift):
    """dst[:, x + shift] |= src[:, x] em linhas de palavras de 64 bits (bit i = pixel i)."""
    words = src.shape[1]
    q, r = divmod(abs(shift), 64)
    if q >= words:
        return
    if shift > 0:
        if r == 0:
            np.bitwise_or(dst[:, q:], src[:, :words - q], out=dst[:, q:])
            return
        np.bitwise_or(dst[:, q:], np.left_shift(src[:, :words - q], np.uint64(r)), out=dst[:, q:])
        if q + 1 < words:
            np.bitwise_or(dst[:, q + 1:], np.right_shift(src[:, :words - q - 1], np.uint64(64 - r)),
                          out=dst[:, q + 1:])
    else:
        if r == 0:
            np.bitwise_or(dst[:, :words - q], src[:, q:], out=dst[:, :words - q])
            return
        np.bitwise_or(dst[:, :words - q], np.right_shift(src[:, q:], np.uint64(r)), out=dst[:, :words - q])
        if q + 1 < words:
            np.bitwise_or(dst[:, :words - q - 1], np.left_shift(src[:, q + 1:], np.uint64(64 - r)),
                          out=dst[:, :words - q - 1])


def _within(mask, radius, sampling):
    """Pixels a até `radius` (unidades físicas) de algum pixel verdadeiro."""
    widths = _row_widths(radius, sampling)
    if _use_shifts(widths):
        return _dilate_by_shifts(mask, widths)
    return _distance(~mask, sampling=sampling) <= radius


def close_holes(mask, mm, dpi_x, dpi_y):
    """Dilata e erode com disco físico, preservando objetos junto às bordas."""
    mask, radius, _ = _parameters(mask, mm, dpi_x, dpi_y)
    # Fechar uma máscara totalmente preenchida com exterior vazio a preserva.
    if not radius or not mask.any() or mask.all():
        return mask
    bounds = _compact_bounds(mask)
    original_shape = mask.shape
    if bounds is not None:
        y0, y1, x0, x1 = bounds
        mask = mask[y0:y1, x0:x1]
    ry = math.ceil(radius * dpi_y) + 1
    rx = math.ceil(radius * dpi_x) + 1
    padded = np.pad(mask, ((ry, ry), (rx, rx)), constant_values=False)
    closed = erode(dilate(padded, mm, dpi_x, dpi_y), mm, dpi_x, dpi_y)
    # Cópia compacta: não mantém todo o buffer com padding vivo no renderizador.
    result = closed[ry:ry + mask.shape[0], rx:rx + mask.shape[1]]
    if bounds is not None:
        out = np.zeros(original_shape, dtype=bool)
        out[y0:y1, x0:x1] = result
        return out
    return result.copy()


def _distance(mask, sampling):
    indices = ndi.distance_transform_edt(mask, sampling=sampling,
                                         return_distances=False, return_indices=True)
    indices[0] -= np.arange(mask.shape[0], dtype=np.int32)[:, None]
    indices[1] -= np.arange(mask.shape[1], dtype=np.int32)[None, :]
    y = indices[0].astype(np.float64)
    y *= sampling[0]
    np.square(y, out=y)
    # A componente horizontal não precisa de outro raster float64 inteiro.
    rows = max(1, min(mask.shape[0], (1024 * 1024) // (8 * mask.shape[1])))
    scratch = np.empty((rows, mask.shape[1]), dtype=np.float64)
    for start in range(0, mask.shape[0], rows):
        end = min(mask.shape[0], start + rows)
        x = scratch[:end-start]
        np.multiply(indices[1, start:end], sampling[1], out=x)
        np.square(x, out=x)
        np.add(y[start:end], x, out=y[start:end])
    return np.sqrt(y, out=y)
