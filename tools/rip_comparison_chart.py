"""Gera um PNG de teste para comparar RIPs na mesma impressora DTF.

Fundo transparente, 300 dpi, sRGB, 20 x 28 cm. Contém: cores sólidas
(primárias, secundárias, laranja, tons de pele, preto, branco), escala de
cinza em passos de 10%, degradês, degradê de transparência (borda do branco),
textos pequenos em preto e em branco e linhas finas.

Uso: python tools/rip_comparison_chart.py teste.png
"""
import argparse
import colorsys
import os

import numpy as np
from PIL import Image, ImageCms, ImageDraw, ImageFont

DPI = 300
WIDTH_CM, HEIGHT_CM = 20.0, 28.0
FONT_PATHS = ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "C:/Windows/Fonts/arialbd.ttf", "DejaVuSans-Bold.ttf")

PATCHES = [
    ("CIANO", (0, 174, 239)), ("MAGENTA", (236, 0, 140)), ("AMARELO", (255, 242, 0)),
    ("PRETO", (0, 0, 0)), ("BRANCO", (255, 255, 255)), ("VERMELHO", (237, 28, 36)),
    ("VERDE", (0, 166, 81)), ("AZUL", (46, 49, 146)), ("LARANJA", (247, 148, 29)),
    ("LARANJA 2", (235, 110, 40)), ("ROXO", (102, 45, 145)), ("MARROM", (117, 76, 36)),
    ("PELE CLARA", (241, 194, 167)), ("PELE MÉDIA", (198, 134, 94)), ("PELE ESCURA", (110, 68, 45)),
    ("ROSA", (247, 168, 196)), ("AZUL CÉU", (109, 207, 246)), ("VERDE LIMÃO", (141, 198, 63)),
]


def px(cm):
    return round(cm / 2.54 * DPI)


def font(size_pt):
    size = max(6, round(size_pt / 72 * DPI))
    for path in FONT_PATHS:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def label_color(rgb):
    return (0, 0, 0, 255) if sum(rgb) > 382 else (255, 255, 255, 255)


def build():
    w, h = px(WIDTH_CM), px(HEIGHT_CM)
    image = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    margin, gap = px(0.6), px(0.25)
    y = margin
    draw.text((margin, y), "TESTE DE COMPARAÇÃO DE RIP · DTF · 300 dpi · sRGB", font=font(14),
              fill=(0, 0, 0, 255))
    y += px(1.0)

    # 1. Cores sólidas: 6 colunas x 3 linhas
    cols = 6
    cell_w = (w - 2 * margin - (cols - 1) * gap) // cols
    cell_h = px(2.4)
    small = font(7)
    for index, (name, rgb) in enumerate(PATCHES):
        row, col = divmod(index, cols)
        x0 = margin + col * (cell_w + gap)
        y0 = y + row * (cell_h + gap)
        draw.rectangle((x0, y0, x0 + cell_w, y0 + cell_h), fill=rgb + (255,))
        draw.text((x0 + px(0.15), y0 + px(0.15)), name, font=small, fill=label_color(rgb))
        draw.text((x0 + px(0.15), y0 + cell_h - px(0.55)), "%d,%d,%d" % rgb, font=small,
                  fill=label_color(rgb))
    y += 3 * (cell_h + gap) + px(0.3)

    # 2. Escala de cinza 0..100% em 11 passos
    steps = 11
    step_w = (w - 2 * margin) // steps
    for i in range(steps):
        value = round(255 * (1 - i / (steps - 1)))
        x0 = margin + i * step_w
        draw.rectangle((x0, y, x0 + step_w, y + px(1.6)), fill=(value, value, value, 255))
        draw.text((x0 + px(0.1), y + px(1.65)), f"{i * 10}%", font=small, fill=(0, 0, 0, 255))
    y += px(2.4)

    # 3. Degradês horizontais
    span = w - 2 * margin
    ramp = np.linspace(0, 1, span, dtype=np.float32)
    band = px(1.1)

    def paste(rgb_rows, alpha=None):
        nonlocal y
        data = np.zeros((band, span, 4), dtype=np.uint8)
        data[..., :3] = rgb_rows
        data[..., 3] = 255 if alpha is None else alpha
        image.alpha_composite(Image.fromarray(data, "RGBA"), (margin, y))
        y += band + gap

    gray = np.round(ramp * 255).astype(np.uint8)
    paste(np.repeat(np.stack([gray] * 3, -1)[None], band, 0))           # preto -> branco
    hues = np.array([colorsys.hsv_to_rgb(t, 1, 1) for t in ramp]) * 255  # arco-íris
    paste(np.repeat(np.round(hues).astype(np.uint8)[None], band, 0))
    for target in ((237, 28, 36), (0, 174, 239), (247, 148, 29)):        # branco -> cor
        rows = np.round(255 + (np.array(target)[None] - 255) * ramp[:, None]).astype(np.uint8)
        paste(np.repeat(rows[None], band, 0))
    for target in ((241, 194, 167),):                                     # pele -> escuro
        rows = np.round(np.array(target)[None] * (1 - 0.75 * ramp[:, None])).astype(np.uint8)
        paste(np.repeat(rows[None], band, 0))
    # transparência: laranja de 0% a 100% de alfa (testa a borda do branco)
    alpha = np.repeat(np.round(ramp * 255).astype(np.uint8)[None], band, 0)
    paste(np.full((band, span, 3), (235, 110, 40), np.uint8), alpha)
    y += px(0.2)

    # 4. Textos pequenos (preto e branco sobre bloco escuro) e linhas finas
    half = (w - 2 * margin - gap) // 2
    block_h = px(3.2)
    draw.rectangle((margin + half + gap, y, w - margin, y + block_h), fill=(30, 30, 30, 255))
    ty = y + px(0.1)
    for size in (4, 5, 6, 8, 10, 12):
        f = font(size)
        draw.text((margin, ty), f"{size} pt Texto preto ABC 123", font=f, fill=(0, 0, 0, 255))
        draw.text((margin + half + gap + px(0.15), ty), f"{size} pt Texto branco ABC 123", font=f,
                  fill=(255, 255, 255, 255))
        ty += max(px(0.35), round(size / 72 * DPI * 1.25))
    y += block_h + gap
    for i, width_mm in enumerate((0.1, 0.2, 0.3, 0.5, 1.0)):
        line_w = max(1, round(width_mm / 25.4 * DPI))
        ly = y + i * px(0.45)
        draw.rectangle((margin, ly, margin + half, ly + line_w - 1), fill=(0, 0, 0, 255))
        draw.rectangle((margin + half + gap, ly, w - margin, ly + line_w - 1), fill=(235, 110, 40, 255))
        draw.text((margin + half - px(1.3), ly - px(0.38)), f"{width_mm} mm", font=small,
                  fill=(0, 0, 0, 255))
    return image


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("output")
    args = parser.parse_args(argv)
    image = build()
    srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    image.save(args.output, dpi=(DPI, DPI), icc_profile=srgb, optimize=True)
    print(f"{os.path.basename(args.output)}: {image.width} x {image.height} px, "
          f"{WIDTH_CM:.0f} x {HEIGHT_CM:.0f} cm a {DPI} dpi")


if __name__ == "__main__":
    main()
