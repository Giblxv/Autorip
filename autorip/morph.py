"""Morfologia circular em milímetros, respeitando os dois eixos de DPI.

EDT evita kernels retangulares grandes. Fora da imagem sempre é fundo;
nenhuma operação pode criar branco em uma máscara inteiramente vazia.
"""
import math
from numbers import Real

import numpy as np
from scipy import ndimage as ndi


def _finite_number(value):
    """Converte escalares numéricos sem aceitar bool ou texto como número."""
    if isinstance(value, (bool, np.bool_)) or isinstance(value, (str, bytes)):
        raise ValueError
    if not isinstance(value, Real):
        try:
            value = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError from exc
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError from exc
    if not math.isfinite(result):
        raise ValueError
    return result


def _parameters(mask, mm, dpi_x, dpi_y):
    try:
        mm, dpi_x, dpi_y = (_finite_number(value) for value in (mm, dpi_x, dpi_y))
    except ValueError as exc:
        raise ValueError("O raio e o DPI precisam ser números finitos.") from exc
    if dpi_x <= 0 or dpi_y <= 0:
        raise ValueError("O DPI precisa ser positivo e finito.")
    if mm < 0:
        raise ValueError("O raio precisa ser positivo ou zero e finito.")
    try:
        mask = np.asarray(mask, dtype=bool)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("A mascara precisa ser uma matriz 2-D nao vazia.") from exc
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
        rows, columns = _border_axes(mask.shape, radius, sampling)
        return rows[:, None] & columns[None, :]
    bounds = _compact_bounds(mask)
    if bounds is not None:
        y0, y1, x0, x1 = bounds
        out = np.zeros(mask.shape, dtype=bool)
        out[y0:y1, x0:x1] = _erode_region(mask[y0:y1, x0:x1], radius, sampling)
        return out
    return _erode_region(mask, radius, sampling)


def _border_axes(shape, radius, sampling):
    """Erosão da máscara toda cheia: o fundo mais próximo está numa das quatro
    bordas externas. Devolve (linhas, colunas) mantidas; o resultado é o produto."""
    axes = []
    for size, step in zip(shape, sampling):
        distance = np.minimum(np.arange(1, size + 1, dtype=np.float64),
                              np.arange(size, 0, -1, dtype=np.float64))
        distance *= step
        np.square(distance, out=distance)
        np.sqrt(distance, out=distance)
        axes.append(distance > radius)
    return axes[0], axes[1]


def close_and_erode_full(shape, fill_mm, choke_mm, dpi_x, dpi_y):
    """close_and_erode de uma máscara toda cheia, fatorada em (linhas, colunas).

    Fechar a máscara cheia a preserva; o recuo vem só das bordas externas.
    O resultado de close_and_erode(np.ones(shape)) é linhas[:, None] & colunas.
    """
    probe = np.ones((1, 1), dtype=bool)
    _parameters(probe, fill_mm, dpi_x, dpi_y)
    _, choke, sampling = _parameters(probe, choke_mm, dpi_x, dpi_y)
    if not choke:
        return np.ones(shape[0], dtype=bool), np.ones(shape[1], dtype=bool)
    return _border_axes(shape, choke, sampling)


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
    width = mask.shape[1]
    return _unpack(_dilate_packed(_pack(mask), width, widths), width)


def _pack(mask):
    """Linhas de bits (bit i da palavra = pixel i), zeros além da largura."""
    height, width = mask.shape
    packed = np.packbits(mask, axis=1, bitorder="little")
    source = np.zeros((height, (width + 63) // 64 * 8), np.uint8)
    source[:, :packed.shape[1]] = packed
    return source.view("<u8")


def _unpack(words, width):
    result = np.unpackbits(words.view(np.uint8), axis=1, count=width, bitorder="little")
    return result.view(bool)


def _dilate_packed(source, width, widths):
    """_dilate_by_shifts sobre palavras (bits além da largura podem vir ligados e
    espalham só para a borda direita, que quem chama descarta ou zera)."""
    height = source.shape[0]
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
    return out


def _column_words(width, x0, x1):
    """Palavras com os bits das colunas [x0, x1) ligados (bits além da largura zerados)."""
    keep = np.zeros(width, dtype=bool)
    keep[max(x0, 0):max(min(x1, width), 0)] = True
    return _pack(keep[None, :])[0]


def _erode_packed(source, width, widths):
    """Erosão em palavras com o exterior como fundo (igual a _erode_region)."""
    # Os bits além da largura viram fundo, o que já é verdade fora da imagem.
    background = np.invert(source)
    out = _dilate_packed(background, width, widths)
    del background
    np.invert(out, out=out)
    reach_y, reach_x = len(widths) - 1, widths[0]
    if reach_y:
        out[:reach_y] = 0
        out[-reach_y:] = 0
    out &= _column_words(width, reach_x, width - reach_x)
    return out


def _separate_column_groups(mask, reach):
    """Trechos [x0, x1) de colunas com primeiro plano separados por mais de ``reach``
    colunas vazias; None se houver um só (nada a separar)."""
    used = np.flatnonzero(mask.any(axis=0))
    if not len(used):
        return None
    breaks = np.flatnonzero(np.diff(used) > reach + 1)
    if not len(breaks):
        return None
    starts = np.concatenate(([used[0]], used[breaks + 1]))
    ends = np.concatenate((used[breaks], [used[-1]])) + 1
    return list(zip(starts.tolist(), ends.tolist()))


def close_and_erode(mask, fill_mm, choke_mm, dpi_x, dpi_y):
    """erode(close_holes(mask, fill_mm), choke_mm), sem desempacotar entre as etapas."""
    mask, fill, sampling = _parameters(mask, fill_mm, dpi_x, dpi_y)
    _, choke, _ = _parameters(mask, choke_mm, dpi_x, dpi_y)
    groups = _separate_column_groups(mask, 2 * math.ceil(fill * dpi_x) + math.ceil(choke * dpi_x) + 2)
    if groups is not None:
        # Grupos de colunas mais distantes que o alcance das três etapas não se
        # influenciam: fora da imagem e entre grupos é fundo, e o fechamento não
        # sai das colunas do grupo. Cada um roda sozinho, na própria largura.
        out = np.zeros(mask.shape, dtype=bool)
        for x0, x1 in groups:
            out[:, x0:x1] = close_and_erode(mask[:, x0:x1], fill_mm, choke_mm, dpi_x, dpi_y)
        return out
    fill_widths = _row_widths(fill, sampling) if fill else None
    choke_widths = _row_widths(choke, sampling) if choke else None
    if (not fill or not choke or not fill_widths or not choke_widths
            or not _use_shifts(fill_widths) or not _use_shifts(choke_widths)
            or not mask.any() or mask.all()):
        return erode(close_holes(mask, fill_mm, dpi_x, dpi_y), choke_mm, dpi_x, dpi_y)
    bounds = _compact_bounds(mask)
    y0, y1, x0, x1 = bounds if bounds is not None else (0, mask.shape[0], 0, mask.shape[1])
    region = mask[y0:y1, x0:x1]
    # Mesma moldura do close_holes: o fechamento não vê as bordas da imagem.
    ry = math.ceil(fill * dpi_y) + 1
    rx = math.ceil(fill * dpi_x) + 1
    padded = np.pad(region, ((ry, ry), (rx, rx)), constant_values=False)
    width = padded.shape[1]
    words = _pack(padded)
    del padded
    words = _dilate_packed(words, width, fill_widths)
    words = _erode_packed(words, width, fill_widths)
    # O fechamento por um disco simétrico não sai da caixa da região (um ponto fora
    # dela é a ponta de um disco que não toca a máscara): a moldura continua fundo,
    # como fora do recorte em erode() — a erosão do recuo pode seguir na moldura.
    words = _erode_packed(words, width, choke_widths)
    result = _unpack(words, width)[ry:ry + region.shape[0], rx:rx + region.shape[1]]
    out = np.zeros(mask.shape, dtype=bool)
    out[y0:y1, x0:x1] = result
    return out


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
