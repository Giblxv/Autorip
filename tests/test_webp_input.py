"""WebP sem perda (com transparência) gera o mesmo PRT que o PNG com os mesmos pixels."""
import hashlib
import os

import numpy as np
from PIL import Image

from autorip.engine import Rip
from autorip.watcher import EXTS


def _digest(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def test_webp_lossless_igual_ao_png(app, tmp_path):
    rng = np.random.default_rng(7)
    pixels = rng.integers(0, 256, (120, 160, 4), dtype=np.uint8)
    pixels[:30, :, 3] = 0                                   # faixa transparente
    pixels[30:60, :, 3] = 128                               # meia transparência
    image = Image.fromarray(pixels, "RGBA")
    png, webp = tmp_path / "arte.png", tmp_path / "arte.webp"
    image.save(png, dpi=(300, 300))
    image.save(webp, lossless=True, exact=True)
    with Image.open(webp) as check:
        assert np.array_equal(np.asarray(check.convert("RGBA")), pixels)
    rip = Rip(app.s)
    out_png = rip.process(str(png), str(tmp_path / "png.PRT"), 10.0)["output_path"]
    out_webp = rip.process(str(webp), str(tmp_path / "webp.PRT"), 10.0)["output_path"]
    assert _digest(out_png) == _digest(out_webp)


def test_webp_e_aceito_nas_entradas():
    assert ".webp" in EXTS
    from autorip.integrations import IMG
    assert ".webp" in IMG
