"""Arte de prova de 10 × 10 cm: mostra tamanho, espelho, cor, branco e traço fino numa impressão barata."""
import time

from PIL import Image, ImageDraw, ImageFont

SIZE_CM, DPI = 10, 300
_BLACK = (0, 0, 0, 255)


def _px(cm):
    return round(cm / 2.54 * DPI)


def _font(points):
    size = max(8, round(points / 72 * DPI))
    try:
        return ImageFont.load_default(size=size)
    except TypeError:                         # Pillow antigo: só o tamanho fixo
        return ImageFont.load_default()


def build(mode="dtf", when=None):
    side = _px(SIZE_CM)
    art = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    draw = ImageDraw.Draw(art)

    def text(x, y, value, points, fill=_BLACK):
        draw.text((_px(x), _px(y)), value, font=_font(points), fill=fill)

    # Régua: a moldura mede exatamente 10 cm por fora; um traço por milímetro, maior a cada 5 e 10.
    draw.rectangle((0, 0, side - 1, side - 1), outline=_BLACK, width=_px(.05))
    for mm in range(1, SIZE_CM * 10):
        length = _px(.45 if mm % 10 == 0 else .32 if mm % 5 == 0 else .2)
        at = _px(mm / 10)
        draw.line((at, 0, at, length), fill=_BLACK, width=2)
        draw.line((0, at, length, at), fill=_BLACK, width=2)
        if mm % 10 == 0:
            draw.text((at, _px(.5)), str(mm // 10), font=_font(6), fill=_BLACK, anchor="ma")
            draw.text((_px(.55), at), str(mm // 10), font=_font(6), fill=_BLACK, anchor="lm")

    text(1.1, 1.0, "AutoRIP: prova 10 x 10 cm", 13)
    # A letra embutida no Pillow não tem acentos: os textos da arte evitam palavras acentuadas.
    hint = "DTF UV: na folha, este texto fica do lado certo" if mode == "dtf_uv" else "DTF: depois de prensado, este texto fica do lado certo"
    text(1.1, 1.65, f"{hint} · {time.strftime('%d/%m/%Y', time.localtime(when))}", 6)

    colors = ((0, 174, 239), (236, 0, 140), (255, 242, 0), (0, 0, 0), (237, 28, 36), (0, 166, 81), (46, 49, 146), (255, 255, 255))
    for index, color in enumerate(colors):
        left = 1.1 + index * 1.08
        draw.rectangle((_px(left), _px(2.2), _px(left + 1), _px(3.2)), fill=(*color, 255),
                       outline=_BLACK if color == (255, 255, 255) else None, width=2)
    for index in range(10):                   # cinzas neutros: se puxam para uma cor, falta o perfil ICC
        level, left = 255 - round(255 * (index + 1) / 10), 1.1 + index * .864
        draw.rectangle((_px(left), _px(3.4), _px(left + .864) - 1, _px(4.1)), fill=(level, level, level, 255))
    skins = ((255, 224, 196), (240, 194, 157), (214, 154, 112), (165, 105, 68), (105, 62, 40), (60, 36, 26))
    for index, color in enumerate(skins):
        left = 1.1 + index * 1.44
        draw.rectangle((_px(left), _px(4.3), _px(left + 1.44) - 1, _px(5.0)), fill=(*color, 255))

    # Cor que some aos poucos: o branco por baixo precisa acompanhar, sem degrau nem borda.
    left, right, top, bottom = _px(1.1), _px(9.74), _px(5.2), _px(5.9)
    fade = Image.linear_gradient("L").rotate(90).resize((right - left, bottom - top))
    band = Image.new("RGBA", fade.size, (236, 0, 140, 0))
    band.putalpha(fade)
    art.paste(band, (left, top))

    text(1.1, 6.1, "Linhas de 0,2 · 0,3 · 0,5 · 1 mm", 6)
    for index, width in enumerate((.02, .03, .05, .1)):
        y = 6.55 + index * .28
        draw.rectangle((_px(1.1), _px(y), _px(4.9), _px(y) + max(1, _px(width)) - 1), fill=_BLACK)
    draw.rectangle((_px(5.3), _px(6.15), _px(9.74), _px(7.6)), fill=_BLACK)
    for index, size in enumerate((.05, .1, .2, .4, .8)):   # furos: o branco não pode fechar nem vazar
        x, y = 5.75 + index * .8, 6.87
        draw.ellipse((_px(x - size / 2), _px(y - size / 2), _px(x + size / 2), _px(y + size / 2)), fill=(0, 0, 0, 0))
    y = 7.75
    for points in (5, 6, 8, 10, 12):
        text(1.1, y, f"Letra de {points} pontos: camiseta, adesivo, logo", points)
        y += points / 72 * 2.54 * 1.12
    return art


def save(target, mode="dtf"):
    with build(mode) as art:
        art.save(target, "PNG", dpi=(DPI, DPI))
