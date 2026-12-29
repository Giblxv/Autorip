"""Monta uma folha só com as artes do planejamento, pronta para o RIP.

As posições vêm do ``nest_layout``; aqui cada arte é aberta pelo mesmo leitor do
RIP (EXIF, perfil ICC embutido, 16 bits), levada ao tamanho e colada numa imagem
transparente. A resolução acompanha a melhor arte da folha.
"""
import math

from PIL import PngImagePlugin

from .engine import SHEET_KEY
from .imaging import Image

MIN_DPI, MAX_DPI = 150, 600
MAX_PIXELS = 220_000_000          # ~880 MB em RGBA: 58 cm × 2,3 m a 300 dpi


def sheet_dpi(items, width_cm, height_cm, max_pixels=MAX_PIXELS):
    """Resolução da folha: a da arte mais nítida, dentro do que a memória aguenta."""
    wanted = max(min(item.source_width_px * 2.54 / item.width_cm, item.source_height_px * 2.54 / item.height_cm)
                 for item in items)
    fits = math.sqrt(max_pixels * 2.54 * 2.54 / (width_cm * height_cm))
    if fits < MIN_DPI:
        longest = max_pixels * 2.54 * 2.54 / (MIN_DPI * MIN_DPI) / width_cm
        meters = [f"{value / 100:.1f}".replace(".", ",") for value in (height_cm, longest)]
        raise ValueError(f"A folha ficou com {meters[0]} m, e o máximo por folha é {meters[1]} m. "
                         "Divida em duas folhas.")
    return int(min(max(wanted, MIN_DPI), MAX_DPI, fits))


def _placed(image, width_px, height_px, turned):
    if turned:
        image = image.transpose(Image.Transpose.ROTATE_270)
    if image.size == (width_px, height_px):
        return image.convert("RGBA")
    if image.mode == "RGBA":
        # Alfa pré-multiplicado: sem ele, a cor escondida no transparente vaza na borda.
        return image.convert("RGBa").resize((width_px, height_px), Image.Resampling.LANCZOS,
                                            reducing_gap=3.0).convert("RGBA")
    return image.convert("RGB").resize((width_px, height_px), Image.Resampling.LANCZOS,
                                       reducing_gap=3.0).convert("RGBA")


def compose_sheet(items, width_cm, height_cm, dpi, open_art):
    """Imagem RGBA da folha; ``open_art(item)`` devolve a arte já em RGB ou RGBA."""
    scale = dpi / 2.54
    sheet = Image.new("RGBA", (max(1, round(width_cm * scale)), max(1, round(height_cm * scale))), (0, 0, 0, 0))
    ready_key = ready = None
    # Cópias iguais em sequência reaproveitam a arte já reduzida, sem guardar todas na memória.
    for item in sorted(items, key=lambda it: (it.id.split(":")[0], it.rotation)):
        turned = item.rotation % 180 != 0
        w, h = (item.height_cm, item.width_cm) if turned else (item.width_cm, item.height_cm)
        size = max(1, round(w * scale)), max(1, round(h * scale))
        key = (item.id.split(":")[0], size, turned)
        if key != ready_key:
            source = open_art(item)
            try:
                ready_key, ready = key, _placed(source, *size, turned)
            finally:
                if source is not ready:
                    source.close()
        sheet.paste(ready, (round(item.x_cm * scale), round(item.y_cm * scale)))
    return sheet


def save_sheet(sheet, target, dpi):
    info = PngImagePlugin.PngInfo()
    info.add_text(SHEET_KEY, "1")
    sheet.save(target, format="PNG", dpi=(dpi, dpi), compress_level=1, pnginfo=info)
