"""Gera um PRT de diagnóstico: uma faixa por canal, com o número do canal.

Cada faixa usa um único plano do PRT (gota grande em 100%), sem ICC nem
branco automático. Ao imprimir, a cor que aparece em cada faixa mostra qual
cabeça/tinta da impressora recebe aquele plano. Compare com
``channel_order`` (planos 0-3 = K, C, M, Y no padrão) e ``white_planes``
(padrão: plano 4) nas Configurações.

Uso: python tools/channel_test_prt.py saida.prt [--dpi-x 720] [--dpi-y 2400]
                                                 [--channels 12] [--no-mirror]
"""
import argparse
import os
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from autorip.prt import PrtWriter  # noqa: E402

WIDTH_CM = 8.0
BAND_CM = 1.2
GAP_CM = 0.3
LEVEL = 3  # gota grande


def _label(text, width, height):
    """Bloco cheio com o texto vazado, em pixels quadrados (dpi_x)."""
    image = Image.new("L", (width, height), 255)
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.load_default(size=int(height * 0.7))
    except TypeError:  # Pillow antigo: fonte bitmap fixa
        font = ImageFont.load_default()
    box = draw.textbbox((0, 0), text, font=font)
    x = (width - (box[2] - box[0])) // 2 - box[0]
    y = (height - (box[3] - box[1])) // 2 - box[1]
    draw.text((x, y), text, fill=0, font=font)
    return np.asarray(image) > 127


def band_mask(text, n_dots, rows, dpi_x, dpi_y):
    square_rows = max(1, round(rows * dpi_x / dpi_y))
    mask = _label(text, n_dots, square_rows)
    index = np.minimum((np.arange(rows) * square_rows) // rows, square_rows - 1)
    return mask[index]


def build(path, dpi_x=720, dpi_y=2400, channels=12, mirror=True):
    n_dots = round(WIDTH_CM / 2.54 * dpi_x)
    band = round(BAND_CM / 2.54 * dpi_y)
    gap = round(GAP_CM / 2.54 * dpi_y)
    n_rows = channels * (band + gap) + gap
    zero = np.zeros((gap, n_dots), dtype=np.uint8)
    writer = PrtWriter(path, dpi_x, dpi_y, n_rows, n_dots, channels)
    try:
        writer.write_block([zero] * channels)
        for channel in range(channels):
            mask = band_mask(str(channel), n_dots, band, dpi_x, dpi_y)
            if mirror:
                mask = mask[:, ::-1]
            blank = np.zeros((band, n_dots), dtype=np.uint8)
            planes = [blank] * channels
            planes[channel] = mask.astype(np.uint8) * LEVEL
            writer.write_block(planes)
            writer.write_block([zero] * channels)
        writer.close()
    except BaseException:
        writer.discard()
        raise
    return n_rows, n_dots


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("output")
    parser.add_argument("--dpi-x", type=int, default=720)
    parser.add_argument("--dpi-y", type=int, default=2400)
    parser.add_argument("--channels", type=int, default=12)
    parser.add_argument("--no-mirror", action="store_true")
    args = parser.parse_args(argv)
    rows, dots = build(args.output, args.dpi_x, args.dpi_y, args.channels, not args.no_mirror)
    print(f"{args.output}: {args.channels} faixas, {dots} x {rows} pontos")


if __name__ == "__main__":
    main()
