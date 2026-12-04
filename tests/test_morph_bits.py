"""Dilatação em bits (64 pixels por palavra) igual à dilatação pelo disco discreto."""
import numpy as np
import pytest
from scipy import ndimage as ndi

from autorip import morph


def _oracle(mask, widths):
    ry, rx = len(widths) - 1, max(widths)
    disc = np.zeros((2 * ry + 1, 2 * rx + 1), bool)
    for dy, w in enumerate(widths):
        disc[ry + dy, rx - w:rx + w + 1] = True
        disc[ry - dy, rx - w:rx + w + 1] = True
    return ndi.binary_dilation(mask, structure=disc)


@pytest.mark.parametrize("seed", range(40))
def test_igual_ao_oraculo(seed):
    rng = np.random.default_rng(seed)
    h, w = int(rng.integers(1, 70)), int(rng.integers(1, 260))
    mask = rng.random((h, w)) < rng.choice([0.005, 0.05, 0.4])
    top = int(rng.choice([0, 3, 63, 64, 65, 130]))
    widths = sorted(rng.integers(0, top + 1, int(rng.integers(1, 30))).tolist(), reverse=True)
    out = morph._dilate_by_shifts(mask, widths)
    assert out.dtype == bool and out.shape == mask.shape and out.flags.c_contiguous
    np.testing.assert_array_equal(out, _oracle(mask, widths))


@pytest.mark.parametrize("width", [1, 63, 64, 65, 127, 128, 129])
def test_bordas_das_palavras(width):
    mask = np.zeros((5, width), bool)
    mask[2, 0] = mask[2, -1] = True
    widths = [70, 10, 0]
    np.testing.assert_array_equal(morph._dilate_by_shifts(mask, widths), _oracle(mask, widths))


@pytest.mark.parametrize("seed", range(40))
def test_erosao_sem_padding_igual_ao_oraculo(seed):
    """Erosão: fora da imagem é fundo (border_value=0), sem cercar a máscara com padding."""
    rng = np.random.default_rng(100 + seed)
    h, w = int(rng.integers(1, 70)), int(rng.integers(1, 260))
    mask = rng.random((h, w)) < rng.choice([0.6, 0.95, 0.999, 1.0])
    sy, sx = (1 / float(rng.choice([300, 720, 2400])) for _ in range(2))
    while True:  # sorteia até cair no caminho por deslocamentos (não na EDT)
        radius = float(rng.uniform(0, 0.02))
        widths = morph._row_widths(radius, (sy, sx))
        if widths and morph._use_shifts(widths):
            break
    ry, rx = len(widths) - 1, max(widths)
    disc = np.zeros((2 * ry + 1, 2 * rx + 1), bool)
    for dy, wd in enumerate(widths):
        disc[ry + dy, rx - wd:rx + wd + 1] = True
        disc[ry - dy, rx - wd:rx + wd + 1] = True
    expected = ndi.binary_erosion(mask, structure=disc, border_value=0)
    np.testing.assert_array_equal(morph._erode_region(mask, radius, (sy, sx)), expected)
