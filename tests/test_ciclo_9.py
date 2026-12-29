"""Ajustar arte: fundo de uma cor só, preto para tecido preto e sobra, conferidos contra um desenho conhecido."""
import io
import json
import os

import numpy as np
from PIL import Image, ImageDraw
import pytest

from autorip import art_tools, server
from tests.test_ciclo_6 import ask
from tests.test_server import panel, request                     # noqa: F401


def drawing(size=(400, 300)):
    big = Image.new("RGBA", (size[0] * 4, size[1] * 4), (0, 0, 0, 0))
    pen = ImageDraw.Draw(big)
    pen.ellipse((160, 160, 1000, 1000), fill=(230, 40, 90, 255))
    pen.ellipse((400, 400, 760, 760), fill=(255, 255, 255, 255))          # branco de dentro: faz parte do desenho
    pen.rectangle((1100, 300, 1400, 900), fill=(20, 20, 120, 255))
    return big.resize(size, Image.Resampling.LANCZOS)


def over(image, color):
    flat = Image.new("RGBA", image.size, (*color, 255))
    flat.alpha_composite(image)
    return flat


def seen(pixels, cloth):
    values, alpha = np.asarray(pixels, dtype=float), np.asarray(pixels, dtype=float)[..., 3:] / 255
    return values[..., :3] * alpha + np.array(cloth) * (1 - alpha)


@pytest.mark.parametrize("color", [(255, 255, 255), (0, 160, 80), (0, 0, 0)])
def test_background_leaves_the_same_drawing(color):
    truth = drawing()
    result = art_tools.remove_background(np.array(over(truth, color)))
    assert (np.abs(seen(result, (30, 60, 200)) - seen(truth, (30, 60, 200))).max(axis=2) > 24).mean() < .001
    assert result[140, 145, 3] == 255                                      # o branco de dentro ficou
    if color == (255, 255, 255):
        assert art_tools.remove_background(np.array(over(truth, color)), inside=True)[140, 145, 3] == 0


def test_huge_art_uses_blocks_with_the_same_result(monkeypatch):
    flat = np.array(over(drawing(), (255, 255, 255)))
    exact = art_tools.remove_background(flat.copy())
    monkeypatch.setattr(art_tools, "LABEL_PIXELS", flat.shape[0] * flat.shape[1] // 9)
    assert (np.abs(art_tools.remove_background(flat.copy()).astype(int) - exact) > 8).any(axis=2).mean() < .001


@pytest.mark.parametrize("level", art_tools.BLACK_LEVELS)
def test_black_looks_the_same_on_black_and_uses_less_ink(level):
    pixels = np.random.default_rng(9).integers(0, 256, (200, 200, 4), dtype=np.uint8)
    pixels[:100, :, :3] //= 6
    result = art_tools.remove_black(pixels.copy(), level)
    change = np.abs(seen(result, (0, 0, 0)) - seen(pixels, (0, 0, 0))).max(axis=2)
    almost_black = pixels[..., :3].max(axis=2) < art_tools.DARKEST
    assert change[~almost_black].max() < 2 and change.max() < art_tools.DARKEST and not result[almost_black, 3].any()
    assert result[..., 3].sum() < pixels[..., 3].sum() * .9


def test_what_cannot_be_done_is_explained(tmp_path):
    noise = Image.fromarray(np.random.default_rng(1).integers(0, 256, (80, 80, 3), dtype=np.uint8))
    for image, words in ((noise, "não é de uma cor só"), (drawing(), "já tem o fundo transparente"),
                         (Image.new("RGB", (50, 50), "white"), "inteira tem a cor do fundo")):
        with pytest.raises(ValueError, match=words):
            art_tools.remove_background(np.array(image.convert("RGBA")))
    Image.new("CMYK", (10, 10)).save(tmp_path / "a.tif")
    with pytest.raises(ValueError, match="CMYK"):
        art_tools.save(str(tmp_path / "a.tif"), io.BytesIO(), art_tools.options({"trim": True}))
    for bad in ({}, {"trim": "sim"}, {"trim": True, "black": "tudo"}, {"background": True, "tolerance": "x"}):
        with pytest.raises(ValueError):
            art_tools.options(bad)


def test_file_keeps_physical_size_and_turned_photos(tmp_path):
    exif = Image.Exif()
    exif[274] = 6
    over(drawing(), (255, 255, 255)).convert("RGB").save(tmp_path / "foto.jpg", exif=exif.tobytes(), dpi=(200, 200), quality=95)
    output = io.BytesIO()
    assert art_tools.save(str(tmp_path / "foto.jpg"), output, art_tools.options({"background": True})) > .3
    result = Image.open(output)
    assert result.size == (300, 400) and round(result.info["dpi"][0]) == 200 and result.mode == "RGBA"
    art_tools.save(str(tmp_path / "foto.jpg"), output := io.BytesIO(), art_tools.options({"background": True, "trim": True}))
    assert Image.open(output).size[0] < 230


def test_panel_adjusts_and_keeps_the_original(panel, monkeypatch):                          # noqa: F811
    app = server.APP
    app.auto = False
    app.tokens.add("t")
    source = os.path.join(app.s.hot_folder, "logo.png")
    os.makedirs(app.s.done_folder, exist_ok=True)
    over(drawing(), (255, 255, 255)).save(source, dpi=(300, 300))
    app.hot_notes.put(source, "Ana")
    order = {"name": "logo.png", "where": "entrada", "background": True, "trim": True}
    assert ask(panel, "/api/art/adjust", data=order)[0] == 401
    status, body, headers = request(panel, "/api/art/preview", "POST", json.dumps({**order, "after": True}).encode(), {"X-Token": "t"})
    assert status == 200 and headers["Content-Type"] == "image/png" and Image.open(io.BytesIO(body)).mode == "RGBA"
    status, answer = ask(panel, "/api/art/adjust", "t", order)
    assert status == 200 and answer["name"] == "logo (ajustada).png" and answer["saved"] > .3
    assert os.listdir(app.s.done_folder) == ["logo.png"] and not os.path.exists(source)
    assert app.hot_notes.take(os.path.join(app.s.hot_folder, answer["name"])) == "Ana"
    again = {**order, "where": "concluidos"}
    assert ask(panel, "/api/art/adjust", "t", again)[1]["name"] not in ("logo.png", answer["name"])
    assert os.listdir(app.s.done_folder) == ["logo.png"]
    for bad, code in (({**order}, 404), ({**order, "name": "../autorip.json"}, 404), ({**order, "where": "sistema"}, 400), ({"name": "logo.png", "where": "concluidos"}, 400)):
        assert ask(panel, "/api/art/adjust", "t", bad)[0] == code
    assert not [name for name in os.listdir(app.s.hot_folder) if name.endswith(".part")]
