import pytest
import numpy as np
from scipy import ndimage as ndi
from autorip import morph

DX, DY = 720, 2400


def _bloco():
    m = np.zeros((1200, 400), bool)
    m[300:900, 80:320] = True
    return m


def test_erode_aproxima_retangular_e_arredonda_cantos():
    m = _bloco()
    mm = 0.5
    ry, rx = int(round(mm / 25.4 * DY)), int(round(mm / 25.4 * DX))
    old = ndi.binary_erosion(m, structure=np.ones((2 * ry + 1, 2 * rx + 1), bool))
    new = morph.erode(m, mm, DX, DY)
    assert new.sum() >= old.sum()            # disco nunca erode mais que o retangulo
    assert (old != new).sum() < 0.02 * old.sum()


def test_close_holes_fecha_furo_pequeno():
    m = _bloco()
    m[500:510, 150:160] = False
    assert morph.close_holes(m, 0.6, DX, DY)[500:510, 150:160].all()


def test_borda_da_imagem_nao_ganha_branco():
    m = _bloco()
    assert morph.close_holes(m, 0.6, DX, DY)[0].sum() == 0


def test_raio_zero_nao_altera():
    m = _bloco()
    assert morph.erode(m, 0, DX, DY) is m and morph.close_holes(m, 0, DX, DY) is m


@pytest.mark.parametrize("value", [None, "0.3", True, float("nan"), float("inf")])
@pytest.mark.parametrize("parameter", ["mm", "dpi_x", "dpi_y"])
def test_parametros_morfologicos_invalidos_geram_value_error(parameter, value):
    arguments = dict(mm=0.3, dpi_x=DX, dpi_y=DY)
    arguments[parameter] = value
    for operation in (morph.dilate, morph.erode, morph.close_holes):
        with pytest.raises(ValueError):
            operation(np.ones((3, 3), dtype=bool), **arguments)


def test_mascara_vazia_nunca_ganha_branco():
    for shape in [(1, 1), (13, 31), (200, 100)]:
        empty = np.zeros(shape, bool)
        assert not morph.dilate(empty, 2, DX, DY).any()
        assert not morph.close_holes(empty, 2, DX, DY).any()
        assert not morph.erode(empty, 2, DX, DY).any()


def test_disco_fisico_equivale_a_oraculo_de_kernel():
    rng = np.random.default_rng(101)
    m = rng.random((40, 50)) > 0.4
    for dpi_x, dpi_y in [(300, 300), (72, 9600), (720, 2400)]:
        mm = 0.15
        ry, rx = int(np.ceil(mm / 25.4 * dpi_y)), int(np.ceil(mm / 25.4 * dpi_x))
        yy, xx = np.mgrid[-ry:ry+1, -rx:rx+1]
        disk = (yy / dpi_y)**2 + (xx / dpi_x)**2 <= (mm / 25.4)**2
        assert np.array_equal(morph.dilate(m, mm, dpi_x, dpi_y), ndi.binary_dilation(m, structure=disk))
        assert np.array_equal(morph.erode(m, mm, dpi_x, dpi_y), ndi.binary_erosion(m, structure=disk))
        pad = np.pad(m, ((ry+1, ry+1), (rx+1, rx+1)))
        expected = ndi.binary_closing(pad, structure=disk)[ry+1:ry+1+m.shape[0], rx+1:rx+1+m.shape[1]]
        assert np.array_equal(morph.close_holes(m, mm, dpi_x, dpi_y), expected)


def test_fechamento_preserva_objeto_nas_quatro_bordas():
    full = np.ones((50, 60), bool)
    assert morph.close_holes(full, .3, DX, DY).all()
    assert not morph.erode(full, .3, DX, DY)[0].any()


def test_mascara_cheia_nao_precisa_de_edt_no_fechamento(monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError('Fechamento de mascara cheia nao precisa de EDT')
    monkeypatch.setattr(morph.ndi, 'distance_transform_edt', unexpected)
    full = np.ones((120, 90), bool)
    assert np.array_equal(morph.close_holes(full, .6, DX, DY), full)


def _edt_dilate(mask, mm, dpi_x, dpi_y):
    mask, radius, sampling = morph._parameters(mask, mm, dpi_x, dpi_y)
    if not radius or not mask.any():
        return mask
    return morph._distance(~mask, sampling=sampling) <= radius


def _edt_erode(mask, mm, dpi_x, dpi_y):
    mask, radius, sampling = morph._parameters(mask, mm, dpi_x, dpi_y)
    if not radius or not mask.any():
        return mask
    padded = np.pad(mask, 1, constant_values=False)
    return (morph._distance(padded, sampling=sampling) > radius)[1:-1, 1:-1]


@pytest.mark.parametrize("seed", range(40))
def test_deslocamentos_equivalem_a_edt(seed, monkeypatch):
    rng = np.random.default_rng(seed)
    dpi_x, dpi_y = [(720, 2400), (720, 1200), (360, 720), (1440, 1440), (300, 600)][seed % 5]
    mm = [0.02, 0.1, 0.3, 0.5, 0.8][(seed // 5) % 5]
    shape = (int(rng.integers(1, 120)), int(rng.integers(1, 120)))
    mask = rng.random(shape) < [0.01, 0.3, 0.7, 0.97][seed % 4]
    if seed % 7 == 0:
        mask[:] = False
        mask[shape[0] // 3:, : max(1, shape[1] // 2)] = True
    monkeypatch.setattr(morph, "MAX_SHIFT_PASSES", 10**6)
    assert np.array_equal(morph.dilate(mask, mm, dpi_x, dpi_y), _edt_dilate(mask, mm, dpi_x, dpi_y))
    assert np.array_equal(morph.erode(mask, mm, dpi_x, dpi_y), _edt_erode(mask, mm, dpi_x, dpi_y))


def test_raio_grande_volta_para_edt(monkeypatch):
    calls = []
    real = morph._distance
    monkeypatch.setattr(morph, "_distance", lambda *a, **k: calls.append(1) or real(*a, **k))
    mask = np.zeros((40, 40), bool)
    mask[10:30, 10:30] = True
    morph.dilate(mask, 0.1, 720, 2400)
    assert calls == []
    morph.dilate(mask, 2.0, 9600, 9600)  # ~756 px: deslocamentos custariam mais que a EDT
    assert calls
