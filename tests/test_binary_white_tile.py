"""Branco da arte opaca pelo ladrilho de níveis da tela: mesmos níveis e mesmo PRT."""
import numpy as np
import pytest
from PIL import Image

from autorip.config import Settings
from autorip.engine import Rip


def _legacy(self, mask, y0):
    """_binary_white_levels até a v0.8.84 (limiares float32 da tira inteira)."""
    volume = np.asarray([self.s.white_density], dtype=np.float32)
    r = self.s.small_drop_ratio
    thresholds = self._thresholds(*mask.shape, y0)
    small = (volume / r) > thresholds
    large = ((volume - r) / (1.0 - r)) > thresholds
    levels = Rip._drop_levels(small, large)
    levels[~mask] = 0
    return levels


@pytest.mark.parametrize("density,ratio", [(1.0, .4), (.5, .4), (.73, .2), (.01, .95), (.3, .05)])
@pytest.mark.parametrize("height,width,y0", [(300, 1000, 0), (513, 777, 250), (37, 3000, 9999), (1, 5, 3)])
def test_niveis_iguais_ao_calculo_por_limiar(density, ratio, height, width, y0):
    rip = Rip(Settings(label_enabled=False, white_density=density, small_drop_ratio=ratio))
    mask = np.random.default_rng(height + y0).random((height, width)) < .8
    levels = rip._binary_white_levels(mask, y0)
    assert levels.dtype == np.uint8 and levels.flags.writeable
    np.testing.assert_array_equal(levels, _legacy(rip, mask, y0))


def test_drop_levels_substituido_usa_o_calculo_antigo(monkeypatch):
    rip = Rip(Settings(label_enabled=False))
    calls = []

    def drop(small, large, out=None):
        calls.append(small.shape)
        return Rip._drop_levels(small, large, out)

    rip._drop_levels = drop
    mask = np.ones((40, 300), bool)
    levels = rip._binary_white_levels(mask, 7)
    assert calls == [(40, 300)]
    np.testing.assert_array_equal(levels, _legacy(Rip(Settings(label_enabled=False)), mask, 7))


def test_ladrilho_refeito_quando_a_densidade_muda():
    rip = Rip(Settings(label_enabled=False, white_density=1.0))
    mask = np.ones((64, 600), bool)
    full = rip._binary_white_levels(mask, 0)
    rip.s.white_density = .4
    half = rip._binary_white_levels(mask, 0)
    np.testing.assert_array_equal(half, _legacy(rip, mask, 0))
    assert not np.array_equal(full, half)


@pytest.mark.parametrize("options", [
    dict(),
    dict(white_density=.55),
    dict(small_drop_ratio=.2),
    dict(white_drop_size="small"),
    dict(white_planes=[4, 6], mirror=False),
    dict(white_choke_mm=0.0, white_fill_holes_mm=0.0),
])
def test_prt_igual_ao_calculo_por_limiar(tmp_path, monkeypatch, options):
    rng = np.random.default_rng(5)
    pixels = rng.integers(0, 256, (600, 500, 3), dtype=np.uint8)
    source = tmp_path / "opaca.png"
    Image.fromarray(pixels, "RGB").save(source, dpi=(150, 150))
    settings = Settings(label_enabled=False, auto_rotate=False, dpi_x=720, dpi_y=1200, **options)
    used = []
    original = Rip._binary_white_pattern

    def spy(self):
        used.append(True)
        return original(self)

    monkeypatch.setattr(Rip, "_binary_white_pattern", spy)
    info = Rip(settings).process(str(source), str(tmp_path / "ladrilho.PRT"), width_cm=12)
    tiled = (tmp_path / "ladrilho.PRT").read_bytes() if info else None
    assert used                                     # o branco passou pelo ladrilho
    monkeypatch.setattr(Rip, "_binary_white_levels", _legacy)
    Rip(settings).process(str(source), str(tmp_path / "limiar.PRT"), width_cm=12)
    assert tiled == (tmp_path / "limiar.PRT").read_bytes()
