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
