"""Cor e meio-tom do branco só nas linhas usadas; halo apenas para a morfologia."""
import numpy as np
import pytest
from PIL import Image

from autorip.config import Settings
from autorip.engine import Rip


def _artwork(seed, alpha=True):
    rng = np.random.default_rng(seed)
    pixels = rng.integers(0, 256, (240, 180, 4), dtype=np.uint8)
    if alpha:
        pixels[..., 3] = 0
        pixels[30:200, 20:160, 3] = 255
        pixels[90:120, 60:100, 3] = 128   # alfa parcial
        pixels[140:146, 40:140, 3] = 0    # furo para o fechamento
        return Image.fromarray(pixels, "RGBA")
    return Image.fromarray(pixels[..., :3], "RGB")


@pytest.mark.parametrize("alpha", [True, False])
@pytest.mark.parametrize("core", [(0, 240), (40, 120), (70, 71), (0, 1), (200, 240)])
def test_nucleo_igual_ao_recorte_da_tira_completa(alpha, core):
    rip = Rip(Settings(label_enabled=False, dpi_x=360, dpi_y=720))
    image = _artwork(7, alpha)
    full = rip._render(image, 0, 240, 0, 240, 180, [])
    partial = rip._render_rows(image, 0, 240, 0, 240, 180, [], *core)
    c0, c1 = core
    for whole, part in zip(full, partial):
        assert part.shape == whole.shape
        np.testing.assert_array_equal(part[c0:c1], whole[c0:c1])


@pytest.mark.parametrize("dtype", [np.float32, np.float64])
def test_meio_tom_de_canal_intercalado_igual_ao_contiguo(dtype):
    rip = Rip(Settings(label_enabled=False))
    rng = np.random.default_rng(3)
    cmyk = rng.random((64, 300, 4)).astype(dtype)
    thresholds = rip._thresholds(64, 300, 17)
    for channel in range(4):
        strided = cmyk[..., channel]
        assert not strided.flags.c_contiguous
        expected = rip._drop_levels((strided / rip.s.small_drop_ratio) > thresholds,
                                    ((strided - rip.s.small_drop_ratio) / (1.0 - rip.s.small_drop_ratio)) > thresholds)
        np.testing.assert_array_equal(rip._halftone(strided, 17, thresholds), expected)
