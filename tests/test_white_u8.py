"""Branco pelo alfa de 8 bits (grade inversa) = caminho float32, byte a byte."""
import numpy as np
import pytest
from PIL import Image

from autorip.config import Settings
from autorip.engine import Rip


def _art(tmp_path):
    rng = np.random.default_rng(21)
    h, w = 900, 1400
    base = rng.integers(0, 256, (18, 28, 3), dtype=np.uint8)
    rgb = np.asarray(Image.fromarray(base).resize((w, h), Image.BICUBIC))
    yy, xx = np.mgrid[0:h, 0:w]
    r = np.hypot(yy - h / 2, xx - w / 2)
    alpha = np.full((h, w), 255, np.uint8)
    alpha[r > 420] = 0
    ring = (r > 380) & (r <= 420)
    alpha[ring] = (255 * (420 - r[ring]) / 40).astype(np.uint8)
    alpha[(yy // 90 + xx // 90) % 6 == 0] = 0            # furos
    alpha[300:310, 200:1200] = 3                         # quase transparente
    alpha[500:520, 100:1300] = np.arange(256, dtype=np.uint8).repeat(5)[:1200]
    path = tmp_path / "branco.png"
    Image.fromarray(np.dstack([rgb, alpha]), "RGBA").save(path, dpi=(150, 150))
    return path


def _bytes(tmp_path, source, name, **kw):
    settings = Settings(label_enabled=False, dpi_x=360, dpi_y=720, auto_rotate=False, **kw)
    out = Rip(settings).process(str(source), str(tmp_path / f"{name}.PRT"), width_cm=18)["output_path"]
    with open(out, "rb") as f:
        return f.read()


@pytest.mark.parametrize("kw", [
    {},
    {"white_density": 0.6},
    {"white_density": 0.85, "white_drop_size": "medium"},
    {"white_alpha_threshold": 0.3, "white_choke_mm": 0.0},
    {"white_fill_holes_mm": 0.0, "white_choke_mm": 0.2, "small_drop_ratio": 0.3},
    {"white_density": 0.0},
    {"ink_curve": "linear", "mirror": False},
])
def test_branco_u8_igual_ao_float(tmp_path, monkeypatch, kw):
    source = _art(tmp_path)
    used = []
    original = Rip._white_levels_u8

    def spy(self, *args):
        used.append(True)
        return original(self, *args)

    monkeypatch.setattr(Rip, "_white_levels_u8", spy)
    fast = _bytes(tmp_path, source, "u8", **kw)
    assert used
    monkeypatch.undo()
    monkeypatch.setattr(Rip, "_white_inverse", lambda self: None)
    reference = _bytes(tmp_path, source, "float", **kw)
    assert fast == reference


def test_bordas_antigas_usam_float(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(Rip, "_white_levels_u8", lambda self, *a: calls.append(1))
    _bytes(tmp_path, _art(tmp_path), "legado", legacy_edges=True)
    assert not calls


def test_grade_inversa_do_branco():
    rip = Rip(Settings(white_density=0.7))
    small, large = rip._white_inverse()
    r = rip.s.small_drop_ratio
    volume = np.multiply(np.arange(256, dtype=np.float32) / 255.0, np.float32(0.7))
    noise = rip.noise
    for y, x in [(0, 0), (17, 200), (255, 255), (128, 3)]:
        t = noise[y, x]
        np.testing.assert_array_equal(np.arange(256) > small[y, x], np.divide(volume, r) > t)
        np.testing.assert_array_equal(np.arange(256) > large[y, x],
                                      np.divide(np.subtract(volume, r), 1.0 - r) > t)


def test_conversao_direta_rgba_premultiplicado_igual_a_duas_etapas(tmp_path, monkeypatch):
    """RGBa -> RGB direto (só nas linhas de cor) = RGBa -> RGBA -> RGB da tira inteira."""
    source = _art(tmp_path)
    fast = _bytes(tmp_path, source, "direta")
    # _strip_rgb substituído desativa o atalho; a conversão volta a ser em duas etapas.
    calls = []
    builtin = Rip._builtin_strip_rgb

    def two_steps_rgb(strip):
        calls.append(strip.mode)
        return builtin(strip)

    monkeypatch.setattr(Rip, "_strip_rgb", staticmethod(two_steps_rgb))
    two_steps = _bytes(tmp_path, source, "duas")
    assert calls and set(calls) == {"RGBA"}
    assert fast == two_steps


def test_alfa_de_rgba_premultiplicado():
    rng = np.random.default_rng(4)
    rgba = Image.fromarray(rng.integers(0, 256, (40, 60, 4), dtype=np.uint8), "RGBA")
    premultiplied = rgba.convert("RGBa")
    np.testing.assert_array_equal(Rip._strip_alpha(premultiplied), Rip._strip_alpha(premultiplied.convert("RGBA")))
