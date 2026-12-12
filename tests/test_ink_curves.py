"""Curvas de linearização de tinta por canal (preset "flexiprint")."""
import numpy as np
import pytest
from PIL import Image

from autorip import engine, ink_curves
from autorip.config import Settings
from autorip.prt import read_header, read_rows


def test_presets_validos_monotonicos_e_dentro_de_0_1():
    assert ink_curves.curve("linear") is None
    assert Settings().ink_curve == ink_curves.DEFAULT == "flexiprint"
    for name, points in ink_curves.PRESETS.items():
        if points is None:
            continue
        assert set(points) == set("CMYK")
        for values in points.values():
            assert len(values) == len(ink_curves.KNOTS)
            assert values[0] == 0
            assert all(0 <= v <= 1 for v in values)
            assert all(b >= a for a, b in zip(values, values[1:]))


@pytest.mark.parametrize("value", ["", "FlexiPrint", "s-curve", None, 1])
def test_curva_desconhecida_recusada(value):
    with pytest.raises(ValueError):
        Settings(ink_curve=value).validate()
    with pytest.raises(ValueError):
        ink_curves.curve(value)


def test_linear_nao_altera_e_flexiprint_reduz_tinta():
    cmyk = np.random.default_rng(3).random((8, 16, 4), dtype=np.float32)
    original = cmyk.copy()
    assert ink_curves.apply_cmyk("linear", cmyk) is cmyk
    np.testing.assert_array_equal(cmyk, original)
    out = ink_curves.apply_cmyk("flexiprint", cmyk)
    assert out is cmyk and out.dtype == np.float32
    assert np.all(out <= original + 1e-7)
    assert out.mean() < 0.7 * original.mean()


@pytest.mark.parametrize("invalid", [np.zeros((4, 5), dtype=np.float32),
                                      np.zeros((3,), dtype=np.float32),
                                      [[0.0, 0.0, 0.0, 0.0]]])
def test_curva_cmyk_recusa_entrada_sem_quatro_canais(invalid):
    with pytest.raises(ValueError, match="quatro canais"):
        ink_curves.apply_cmyk("flexiprint", invalid)


@pytest.mark.parametrize("invalid", [
    np.array([[-0.01, 0, 0, 0]], dtype=np.float32),
    np.array([[0, 1.01, 0, 0]], dtype=np.float32),
    np.array([[0, np.nan, 0, 0]], dtype=np.float32),
    np.array([[0, np.inf, 0, 0]], dtype=np.float32),
    np.zeros((1, 4), dtype=np.uint8),
])
def test_curva_recusa_volumes_invalidos_antes_de_alterar_o_array(invalid):
    original = invalid.copy()
    with pytest.raises(ValueError, match="finitos|ponto flutuante"):
        ink_curves.apply_cmyk("flexiprint", invalid)
    np.testing.assert_array_equal(invalid, original)


@pytest.mark.parametrize("invalid", [
    np.array([np.nan], dtype=np.float32),
    np.array([1.1], dtype=np.float32),
])
def test_apply_values_recusa_consultas_fora_do_dominio(invalid):
    with pytest.raises(ValueError, match="finitos"):
        ink_curves.apply_values("flexiprint", invalid, "C")


def test_tabela_e_caminho_direto_iguais():
    values = np.arange(256, dtype=np.float32) / 255
    cmyk = np.repeat(values[:, None], 4, axis=1).copy()
    ink_curves.apply_cmyk("flexiprint", cmyk)
    for channel, name in enumerate("CMYK"):
        np.testing.assert_array_equal(cmyk[:, channel],
                                      ink_curves.apply_values("flexiprint", values, name))


def _art(tmp_path, alpha=255):
    rng = np.random.default_rng(11)
    base = rng.integers(0, 256, (20, 30, 3), dtype=np.uint8)
    pixels = np.asarray(Image.fromarray(base).resize((180, 300), Image.BICUBIC))
    a = np.zeros(pixels.shape[:2], np.uint8)
    a[30:270, 20:160] = alpha
    path = tmp_path / f"arte-{alpha}.png"
    Image.fromarray(np.dstack([pixels, a]), "RGBA").save(path, dpi=(150, 150))
    return path


def _coverage(tmp_path, source, name, **kw):
    settings = Settings(label_enabled=False, dpi_x=360, dpi_y=720, **kw)
    out = engine.Rip(settings).process(str(source), str(tmp_path / f"{name}.PRT"), width_cm=5)["output_path"]
    header = read_header(out)
    planes = read_rows(out, 0, header["n_rows"])
    return np.array([plane.astype(np.float64).mean() for plane in planes])


@pytest.mark.parametrize("fast", [False, True])
def test_rip_completo_flexiprint_usa_menos_tinta_e_mantem_branco(tmp_path, fast):
    source = _art(tmp_path)
    linear = _coverage(tmp_path, source, f"lin{fast}", ink_curve="linear", experimental_fast_rip=fast)
    flexi = _coverage(tmp_path, source, f"flx{fast}", ink_curve="flexiprint", experimental_fast_rip=fast)
    color = slice(0, 4)
    assert flexi[color].sum() < 0.75 * linear[color].sum()
    np.testing.assert_allclose(flexi[4:], linear[4:])   # branco não usa curva


def test_caminho_rapido_aplica_curva_como_o_padrao(tmp_path):
    for alpha in (255, 128):
        source = _art(tmp_path, alpha)
        default = _coverage(tmp_path, source, f"pad{alpha}", experimental_fast_rip=False)
        fast = _coverage(tmp_path, source, f"rap{alpha}", experimental_fast_rip=True)
        np.testing.assert_allclose(fast[:4] / 3, default[:4] / 3, atol=0.01)
