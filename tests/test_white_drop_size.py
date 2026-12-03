"""Tamanho do ponto do branco: grande (padrão), médio (nível 2) e pequeno (nível 1)."""
import numpy as np
import pytest
from PIL import Image

from autorip import engine
from autorip.config import Settings
from autorip.prt import read_header, read_rows


def _art(tmp_path):
    pixels = np.zeros((300, 180, 4), np.uint8)
    pixels[..., :3] = (235, 110, 40)
    pixels[30:270, 20:160, 3] = 255
    pixels[30:270, 20:40, 3] = 100          # borda com alfa parcial
    path = tmp_path / "arte.png"
    Image.fromarray(pixels, "RGBA").save(path, dpi=(150, 150))
    return path


def _planes(tmp_path, name, **kw):
    settings = Settings(label_enabled=False, dpi_x=360, dpi_y=720, **kw)
    out = engine.Rip(settings).process(str(_art(tmp_path)), str(tmp_path / f"{name}.PRT"), width_cm=5)["output_path"]
    return read_rows(out, 0, read_header(out)["n_rows"])


def test_padrao_e_grande():
    assert Settings().white_drop_size == "large"


@pytest.mark.parametrize("value", ["", "grande", "LARGE", None, 2])
def test_valor_invalido_recusado(value):
    with pytest.raises(ValueError):
        Settings(white_drop_size=value).validate()


@pytest.mark.parametrize("density", [1.0, 0.6])
@pytest.mark.parametrize("size,level", [("medium", 2), ("small", 1)])
def test_mesma_cobertura_com_gota_escolhida(tmp_path, size, level, density):
    large = _planes(tmp_path, "g", white_density=density)
    other = _planes(tmp_path, size, white_drop_size=size, white_density=density)
    for plane in range(4):
        np.testing.assert_array_equal(other[plane], large[plane])     # CMYK inalterado
    white_large, white_other = large[4], other[4]
    assert white_large.any()
    np.testing.assert_array_equal(white_other > 0, white_large > 0)   # mesma cobertura
    assert set(np.unique(white_other)) == {0, level}


def test_grande_identico_ao_anterior(tmp_path):
    default = _planes(tmp_path, "d")
    explicit = _planes(tmp_path, "e", white_drop_size="large")
    for a, b in zip(default, explicit):
        np.testing.assert_array_equal(a, b)
    assert 3 in np.unique(default[4])
