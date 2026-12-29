"""Ajustes prontos na arte antes do RIP: tirar o fundo de uma cor só, tirar o preto e cortar a sobra.

Tudo vira um PNG novo com o mesmo DPI; a arte original nunca é alterada."""
import math

import numpy as np
from PIL import ImageOps
from scipy import ndimage as ndi

from .imaging import Image

MAX_PIXELS = 120_000_000             # ~100 × 100 cm a 254 dpi; acima disso a conta não cabe em 4 GB
PREVIEW_SIDE = 900
LABEL_PIXELS = 24_000_000            # acima disso o contorno do fundo é achado numa versão menor
TOLERANCES = {"baixa": 12, "media": 28, "alta": 52}
# Brilho a partir do qual a cor fica inteira; abaixo dele a tinta some aos poucos no tecido preto.
BLACK_LEVELS = {"pouco": 40, "medio": 80, "muito": 130}
DARKEST = 16                         # abaixo disso não sobra nada: virariam pontinhos cinza soltos no tecido
EDGE = 3
_SOLID, _CLEAR = 200, 8


def _load(path, side=None):
    """(RGBA uint8, dpi ou None, perfil ICC ou None), já na posição certa da câmera."""
    with Image.open(path) as opened:
        if opened.width * opened.height > MAX_PIXELS:
            raise ValueError("Esta arte é grande demais para ajustar aqui. Ajuste no programa de desenho.")
        if opened.mode == "CMYK" or opened.mode.startswith(("I", "F")):
            raise ValueError("Esta arte está em CMYK ou em 16 bits de cinza. Exporte em PNG RGB para ajustar aqui.")
        opened.load()
        dpi, profile = opened.info.get("dpi"), opened.info.get("icc_profile") if opened.mode in ("RGB", "RGBA") else None
        orientation = opened.getexif().get(274, 1)
        image = ImageOps.exif_transpose(opened) if orientation in range(2, 9) else opened
        if orientation in (5, 6, 7, 8) and dpi:
            dpi = (dpi[1], dpi[0])
        image = image.convert("RGBA")
        if side and max(image.size) > side:
            scale = side / max(image.size)
            image = image.resize([max(1, round(v * scale)) for v in image.size], Image.Resampling.BOX)
    return np.array(image), dpi, profile


def _background(pixels):
    """Cor do fundo, pela borda da arte. ``ValueError`` se ela não é de uma cor só."""
    edge = np.concatenate((pixels[0], pixels[-1], pixels[:, 0], pixels[:, -1]))
    solid = edge[edge[:, 3] >= _SOLID][:, :3].astype(np.int16)
    if len(solid) * 4 < len(edge):
        raise ValueError("Esta arte já tem o fundo transparente.")
    color = np.median(solid, axis=0)
    if (np.abs(solid - color).max(axis=1) <= TOLERANCES["alta"]).mean() < .5:
        raise ValueError("O fundo desta arte não é de uma cor só. Tire no programa de desenho.")
    return color.astype(np.uint8)


def _touching_edge(near):
    """Partes de ``near`` ligadas à borda da arte."""
    def spread(mask):
        labels, _ = ndi.label(mask)
        wanted = np.unique(np.concatenate((labels[0], labels[-1], labels[:, 0], labels[:, -1])))
        keep = np.zeros(labels.max() + 1, bool)
        keep[wanted] = True
        keep[0] = False
        return keep[labels]

    step = math.ceil(math.sqrt(near.size / LABEL_PIXELS))
    if step <= 1:
        return spread(near)
    # Arte enorme: acha as regiões em blocos inteiramente de fundo e devolve o detalhe na borda delas.
    height, width = near.shape
    padded = np.pad(near, ((0, -height % step), (0, -width % step)), constant_values=True)
    blocks = padded.reshape(padded.shape[0] // step, step, padded.shape[1] // step, step).all(axis=(1, 3))
    reach = ndi.binary_dilation(spread(blocks), iterations=2)
    return near & np.repeat(np.repeat(reach, step, 0), step, 1)[:height, :width]


def remove_background(pixels, tolerance="media", inside=False):
    """Deixa o fundo transparente no lugar. ``inside`` tira também a cor dentro de letras e buracos."""
    limit = TOLERANCES[tolerance]
    color = _background(pixels)
    distance = (np.maximum(pixels[..., :3], color) - np.minimum(pixels[..., :3], color)).max(axis=2)
    clear = pixels[..., 3] < _CLEAR
    near = (distance <= limit) | clear
    gone = near if inside else _touching_edge(near)
    if not inside and gone.mean() > .995 or inside and gone.all():
        raise ValueError("A arte inteira tem a cor do fundo. Use uma tolerância menor.")
    # Borda serrilhada ou suavizada com a cor do fundo: separa quanto é fundo e quanto é desenho.
    band = ndi.binary_dilation(gone, iterations=EDGE) & ~gone
    strongest = ndi.maximum_filter(distance, size=2 * EDGE + 1)[band].astype(np.float32)
    share = np.clip(distance[band] / np.maximum(strongest, 1), 0, 1)
    share[strongest <= limit] = 1
    base = color.astype(np.float32)
    mixed = pixels[band].astype(np.float32)
    mixed[:, :3] = np.clip(base + (mixed[:, :3] - base) / np.maximum(share, .05)[:, None], 0, 255)
    mixed[:, 3] *= share
    pixels[band] = np.rint(mixed).astype(np.uint8)
    pixels[gone] = 0
    return pixels


def remove_black(pixels, level="medio"):
    """Tira o preto para tecido preto. No tecido preto a cor vista é a mesma: c' · a' = c · a (menos o quase preto)."""
    full = np.float32(BLACK_LEVELS[level])
    brightest = np.arange(256, dtype=np.float32)
    share = np.where(brightest < DARKEST, 0, np.minimum(brightest / full, 1)).astype(np.float32)
    top = pixels[..., :3].max(axis=2)
    dark = (top < full) & (pixels[..., 3] > 0)
    part = share[top[dark]]
    values = pixels[dark].astype(np.float32)
    values[:, :3] = np.clip(values[:, :3] / np.maximum(part, 1 / 255)[:, None], 0, 255)
    values[:, 3] *= part
    pixels[dark] = np.rint(values).astype(np.uint8)
    pixels[pixels[..., 3] == 0] = 0
    return pixels


def trim(pixels):
    """Corta a sobra vazia em volta do desenho."""
    alpha = pixels[..., 3] > _CLEAR
    rows, columns = np.flatnonzero(alpha.any(axis=1)), np.flatnonzero(alpha.any(axis=0))
    if not len(rows):
        raise ValueError("Não sobrou desenho nenhum. Use ajustes mais leves.")
    return pixels[rows[0]:rows[-1] + 1, columns[0]:columns[-1] + 1]


def options(data):
    """Confere o pedido da tela; pelo menos um ajuste precisa estar marcado."""
    chosen = {"background": data.get("background") is True, "inside": data.get("inside") is True, "trim": data.get("trim") is True,
              "tolerance": data.get("tolerance", "media"), "black": data.get("black") or ""}
    if chosen["tolerance"] not in TOLERANCES or chosen["black"] not in ("", *BLACK_LEVELS):
        raise ValueError("Ajuste desconhecido.")
    if not (chosen["background"] or chosen["black"] or chosen["trim"]):
        raise ValueError("Marque pelo menos um ajuste.")
    return chosen


def apply(pixels, chosen):
    if chosen["background"]:
        pixels = remove_background(pixels, chosen["tolerance"], chosen["inside"])
    if chosen["black"]:
        pixels = remove_black(pixels, chosen["black"])
    if not (pixels[..., 3] > _CLEAR).any():
        raise ValueError("Não sobrou desenho nenhum. Use ajustes mais leves.")
    return trim(pixels) if chosen["trim"] else pixels


def reduced(path):
    """Versão pequena da arte, para as prévias."""
    return _load(path, PREVIEW_SIDE)[0]


def preview(pixels, target, chosen=None):
    """PNG pequeno do antes (sem ``chosen``) ou do depois; ``pixels`` vem de ``reduced`` e não muda."""
    pixels = pixels.copy()
    Image.fromarray(apply(pixels, chosen) if chosen else pixels).save(target, format="PNG", compress_level=1)


def save(path, target, chosen):
    """Grava o PNG ajustado em ``target`` e devolve a fração da arte que deixou de receber tinta."""
    pixels, dpi, profile = _load(path)
    before = int((pixels[..., 3] >= 128).sum())
    result = apply(pixels, chosen)
    after = int((result[..., 3] >= 128).sum())
    details = {key: value for key, value in (("dpi", dpi), ("icc_profile", profile)) if value}
    Image.fromarray(result).save(target, format="PNG", compress_level=3, **details)
    return max(0.0, 1 - after / before) if before else 0.0
