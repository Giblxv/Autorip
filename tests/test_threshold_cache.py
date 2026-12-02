"""Cache da grade de limiares: mesmo conteúdo, somente leitura, limitado e por trabalho."""
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest
from PIL import Image

from autorip import engine
from autorip.config import Settings
from autorip.engine import Rip


def _tiled(rip, height, width, y0):
    noise = rip.noise
    ny, nx = noise.shape
    phase = y0 % ny
    ry, rx = (height + phase + ny - 1) // ny, (width + nx - 1) // nx
    return np.broadcast_to(noise[None, :, None, :], (ry, ny, rx, nx)).reshape(ry * ny, rx * nx)[phase:phase + height, :width]


@pytest.mark.parametrize("height,width,y0", [(512, 3000, 0), (200, 700, 1000), (37, 999, 255), (600, 300, 512)])
def test_grade_em_cache_igual_a_calculada(height, width, y0):
    rip = Rip(Settings(label_enabled=False))
    first = rip._thresholds(height, width, y0)
    second = rip._thresholds(height, width, y0 + 2 * rip.noise.shape[0])   # mesma fase
    np.testing.assert_array_equal(first, _tiled(rip, height, width, y0))
    assert second is first and not first.flags.writeable


def test_cache_respeita_limites(monkeypatch):
    monkeypatch.setattr(engine, "THRESHOLD_CACHE_ENTRIES", 2)
    rip = Rip(Settings(label_enabled=False))
    for phase in range(5):
        rip._thresholds(300, 600, phase)
    assert len(rip._threshold_cache) == 2
    monkeypatch.setattr(engine, "THRESHOLD_CACHE_BYTES", 1024)
    big = rip._thresholds(300, 600, 77)   # maior que o limite: não entra
    assert (77, 300, 600, big.dtype.str) not in rip._threshold_cache


def test_cache_concorrente_entrega_grades_corretas():
    rip = Rip(Settings(label_enabled=False))
    keys = [(256 + (i % 3) * 64, 900, (i % 7) * 37) for i in range(60)]
    with ThreadPoolExecutor(8) as pool:
        grids = list(pool.map(lambda key: rip._thresholds(*key), keys))
    for key, grid in zip(keys, grids):
        np.testing.assert_array_equal(grid, _tiled(rip, *key))


def test_cache_e_liberado_ao_fim_do_trabalho(tmp_path):
    pixels = np.zeros((60, 80, 4), np.uint8)
    pixels[5:55, 5:75] = (40, 200, 90, 255)
    source = tmp_path / "arte.png"
    Image.fromarray(pixels, "RGBA").save(source, dpi=(150, 150))
    rip = Rip(Settings(label_enabled=False))
    rip.process(str(source), str(tmp_path / "saida.PRT"), 6)
    assert rip._threshold_cache == {}


@pytest.mark.parametrize("width", [256 * 4, 1000])
def test_grade_em_cache_e_dona_da_propria_memoria(width):
    """Largura múltipla de 256 gera fatia contígua: o cache não pode guardar uma view."""
    rip = Rip(Settings(label_enabled=False))
    grid = rip._thresholds(300, width, 3)
    assert grid.base is None and grid.flags.c_contiguous and not grid.flags.writeable
