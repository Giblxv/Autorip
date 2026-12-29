"""Planejamento de folha para imposição DTF/DTF UV.

Este módulo trabalha em centímetros e não gera PRT por si só. Ele fornece um
modelo determinístico para preview, edição manual e posterior composição da
folha no motor RIP.
"""
from __future__ import annotations

import html
import math
import os
from dataclasses import asdict, dataclass
from collections.abc import Iterable

from PIL import ImageOps

from .imaging import Image

MAX_SHEET_WIDTH_CM = 58.0
DEFAULT_MARGIN_CM = 0.20
DEFAULT_GAP_CM = 0.20


def _number(value, label, *, minimum=None, strict_minimum=False):
    """Converte uma opção numérica sem aceitar bool, infinito ou texto vazio."""
    if isinstance(value, bool):
        raise ValueError(f"{label} precisa ser um número.")
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{label} precisa ser um número finito.") from exc
    if not math.isfinite(value):
        raise ValueError(f"{label} precisa ser um número finito.")
    if minimum is not None and (value <= minimum if strict_minimum else value < minimum):
        qualifier = "maior" if strict_minimum else "maior ou igual"
        raise ValueError(f"{label} precisa ser {qualifier} a {minimum:g}.")
    return value


def _sheet_options(sheet_width_cm, margin_cm, gap_cm):
    """Normaliza opções compartilhadas pelo empacotador e pelo preview."""
    width = _number(sheet_width_cm, "A largura da folha", minimum=0, strict_minimum=True)
    margin = _number(margin_cm, "A margem", minimum=0)
    gap = _number(gap_cm, "O espaçamento", minimum=0)
    if width > MAX_SHEET_WIDTH_CM:
        raise ValueError(f"A largura da folha deve ficar entre 0 e {MAX_SHEET_WIDTH_CM:g} cm.")
    if margin * 2 >= width:
        raise ValueError("A margem da folha é inválida.")
    return width, margin, gap


@dataclass
class ImageInfo:
    path: str
    name: str
    width_px: int
    height_px: int
    dpi_x: float
    dpi_y: float
    width_cm: float
    height_cm: float
    bytes: int
    format: str
    has_alpha: bool

    def as_dict(self):
        return asdict(self)


@dataclass
class LayoutItem:
    id: str
    name: str
    path: str
    source_width_px: int
    source_height_px: int
    width_cm: float
    height_cm: float
    x_cm: float = 0.0
    y_cm: float = 0.0
    rotation: int = 0
    selected: bool = False

    def normalized(self) -> "LayoutItem":
        fields = ("width_cm", "height_cm", "x_cm", "y_cm")
        values = {}
        try:
            for field in fields:
                raw = getattr(self, field)
                if isinstance(raw, bool):
                    raise ValueError
                values[field] = float(raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("As dimensões e posições precisam ser números finitos.") from exc
        if not all(math.isfinite(value) for value in values.values()):
            raise ValueError("As dimensões e posições precisam ser números finitos.")
        try:
            raw_rotation = float(self.rotation)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("A rotação precisa ser 0, 90, 180 ou 270 graus.") from exc
        if (not math.isfinite(raw_rotation) or not raw_rotation.is_integer()
                or raw_rotation % 90):
            raise ValueError("A rotação precisa ser 0, 90, 180 ou 270 graus.")
        rotation = int(raw_rotation) % 360
        if values["width_cm"] <= 0 or values["height_cm"] <= 0:
            raise ValueError("A imagem precisa ter dimensões positivas na folha.")
        return LayoutItem(**{**asdict(self), **values, "rotation": rotation})

    def as_dict(self):
        return asdict(self)


def _dpi(value, fallback=300.0):
    try:
        value = float(value)
        return value if math.isfinite(value) and value > 0 else fallback
    except (TypeError, ValueError):
        return fallback


def content_box(path: str, min_alpha: int = 8):
    """Parte da arte que tem desenho, em pixels, já na orientação da câmera; ``None`` se está toda vazia."""
    with Image.open(path) as opened:
        opened.load()
        orientation = opened.getexif().get(274, 1)
        source = ImageOps.exif_transpose(opened) if orientation in (2, 3, 4, 5, 6, 7, 8) else opened
        with source.convert("RGBA").getchannel("A") as alpha:
            return alpha.point(lambda value: 255 if value > min_alpha else 0).getbbox()


def inspect_image(path: str) -> ImageInfo:
    """Lê somente cabeçalho/metadados; não materializa a imagem inteira."""
    if os.path.islink(path) or not os.path.isfile(path):
        raise FileNotFoundError(path)
    size = os.path.getsize(path)
    with Image.open(path) as opened:
        # Use o leitor base: PNG.getexif pode decodificar pixels para buscar
        # chunks EXIF apos os dados da imagem, fora do contrato de cabecalho.
        orientation = Image.Image.getexif(opened).get(274, 1)
        dpi = opened.info.get("dpi", (300, 300))
        dpi_x = _dpi(dpi[0] if isinstance(dpi, (tuple, list)) else dpi)
        dpi_y = _dpi(dpi[1] if isinstance(dpi, (tuple, list)) and len(dpi) > 1 else dpi_x)
        width, height = opened.size
        if orientation in (5, 6, 7, 8):
            width, height = height, width
            dpi_x, dpi_y = dpi_y, dpi_x
        mode = opened.mode
        has_alpha = mode in ("RGBA", "LA", "PA") or "transparency" in opened.info
        return ImageInfo(
            path=os.path.realpath(path), name=os.path.basename(path),
            width_px=int(width), height_px=int(height), dpi_x=dpi_x, dpi_y=dpi_y,
            width_cm=width / dpi_x * 2.54, height_cm=height / dpi_y * 2.54,
            bytes=int(size), format=str(opened.format or ""), has_alpha=bool(has_alpha),
        )


def proportional_size(info: ImageInfo, width_cm: float | None = None,
                      height_cm: float | None = None,
                      max_width_cm: float = MAX_SHEET_WIDTH_CM) -> tuple[float, float]:
    """Calcula tamanho proporcional, priorizando largura quando informada."""
    max_width_cm = _number(max_width_cm, "A largura máxima da folha", minimum=0,
                           strict_minimum=True)
    if max_width_cm <= 0 or not math.isfinite(max_width_cm):
        raise ValueError("A largura máxima da folha precisa ser positiva.")
    ratio = info.height_cm / info.width_cm if info.width_cm > 0 else info.height_px / info.width_px
    target_width = width_cm if width_cm is not None else None
    if target_width is None and height_cm is not None:
        target_width = float(height_cm) / ratio
    if target_width is None:
        target_width = info.width_cm
    target_width = float(target_width)
    if not math.isfinite(target_width) or target_width <= 0:
        raise ValueError("A largura desejada precisa ser positiva.")
    target_width = min(target_width, float(max_width_cm))
    target_height = target_width * ratio
    return round(target_width, 6), round(target_height, 6)


def make_item(info: ImageInfo, width_cm: float | None = None, *, item_id: str | None = None,
              max_width_cm: float = MAX_SHEET_WIDTH_CM) -> LayoutItem:
    width, height = proportional_size(info, width_cm=width_cm, max_width_cm=max_width_cm)
    return LayoutItem(
        id=item_id or info.name,
        name=info.name, path=info.path,
        source_width_px=info.width_px, source_height_px=info.height_px,
        width_cm=width, height_cm=height,
    )


def _dimensions(item: LayoutItem):
    if item.rotation in (90, 270):
        return item.height_cm, item.width_cm
    return item.width_cm, item.height_cm


def validate_items(items: Iterable[LayoutItem], sheet_width_cm: float = MAX_SHEET_WIDTH_CM,
                   margin_cm: float = DEFAULT_MARGIN_CM):
    sheet_width_cm, margin_cm, _ = _sheet_options(sheet_width_cm, margin_cm, 0)
    normalized = [item.normalized() for item in items]
    for item in normalized:
        width, _ = _dimensions(item)
        if width > sheet_width_cm - 2 * margin_cm + 1e-6:
            raise ValueError(f"A imagem {item.name} excede a largura útil da folha; reduza seu tamanho.")
    return normalized


def auto_pack(items: Iterable[LayoutItem], sheet_width_cm: float = MAX_SHEET_WIDTH_CM,
              margin_cm: float = DEFAULT_MARGIN_CM, gap_cm: float = DEFAULT_GAP_CM) -> list[LayoutItem]:
    """Empacota por faixas, preservando dimensões e evitando sobreposição."""
    sheet_width_cm, margin_cm, gap_cm = _sheet_options(sheet_width_cm, margin_cm, gap_cm)
    ordered = validate_items(items, sheet_width_cm, margin_cm)
    x = margin_cm
    y = margin_cm
    row_height = 0.0
    packed = []
    for original in ordered:
        item = LayoutItem(**asdict(original))
        width, height = _dimensions(item)
        if x > margin_cm and x + width > sheet_width_cm - margin_cm + 1e-6:
            x = margin_cm
            y += row_height + gap_cm
            row_height = 0.0
        item.x_cm = round(x, 6)
        item.y_cm = round(y, 6)
        packed.append(item)
        x += width + gap_cm
        row_height = max(row_height, height)
    return packed


def sheet_height(items: Iterable[LayoutItem], margin_cm: float = DEFAULT_MARGIN_CM,
                 gap_cm: float = DEFAULT_GAP_CM) -> float:
    margin_cm = _number(margin_cm, "A margem", minimum=0)
    _number(gap_cm, "O espaçamento", minimum=0)
    max_bottom = float(margin_cm)
    for item in items:
        _, height = _dimensions(item)
        max_bottom = max(max_bottom, item.y_cm + height)
    return round(max_bottom + float(margin_cm), 6)


def layout_to_svg(items: Iterable[LayoutItem], sheet_width_cm: float = MAX_SHEET_WIDTH_CM,
                  margin_cm: float = DEFAULT_MARGIN_CM, gap_cm: float = DEFAULT_GAP_CM) -> str:
    """Gera preview leve, sem carregar os bitmaps; o frontend pode substituir imagens por thumbs.

    A entrada pode ser qualquer iterável. A materialização também garante que
    o SVG use as mesmas cópias normalizadas (inclusive rotações numéricas)
    que passaram pela validação.
    """
    sheet_width_cm, margin_cm, gap_cm = _sheet_options(sheet_width_cm, margin_cm, gap_cm)
    items = validate_items(list(items), sheet_width_cm, margin_cm)
    height = max(sheet_height(items, margin_cm, gap_cm), margin_cm * 2)
    def esc(value):
        return html.escape(str(value), quote=True)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {sheet_width_cm:g} {height:g}" '
             f'width="{sheet_width_cm:g}cm" height="{height:g}cm" role="img" '
             'aria-label="Pré-visualização da folha">',
             '<rect width="100%" height="100%" fill="#f7f0dc" stroke="#1a1a1a" stroke-width="0.08"/>']
    for index, item in enumerate(items):
        width, item_height = _dimensions(item)
        # O retangulo ja representa a caixa ocupada apos a rotacao.
        item_id = esc(item.id)
        label = esc(item.name[:32])
        parts.append(f'<g transform="translate({item.x_cm:g} {item.y_cm:g})" '
                     f'data-item-id="{item_id}" data-rotation="{item.rotation}" '
                     f'role="group" aria-label="{label}">')
        parts.append(f'<rect width="{width:g}" height="{item_height:g}" rx="0.12" fill="#00aeef" fill-opacity=".22" stroke="#1a1a1a" stroke-width=".06"/>')
        parts.append(f'<text x="{width/2:g}" y="{item_height/2:g}" text-anchor="middle" dominant-baseline="middle" font-size="{max(.22, min(.8, width/12)):g}" fill="#1a1a1a">{label}</text>')
        parts.append('</g>')
    parts.append('</svg>')
    return ''.join(parts)
