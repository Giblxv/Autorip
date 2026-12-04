"""close_and_erode (fechamento + recuo em bits) = erode(close_holes(...)) byte a byte."""
import numpy as np
import pytest

from autorip import morph


def _mask(rng):
    h, w = int(rng.integers(1, 90)), int(rng.integers(1, 300))
    mask = rng.random((h, w)) < rng.choice([0.02, 0.3, 0.8, 0.97, 1.0])
    if rng.random() < 0.3:      # suporte compacto (recorte por limites)
        mask[:] = False
        y, x = int(rng.integers(0, h)), int(rng.integers(0, w))
        mask[y:y + int(rng.integers(1, 20)), x:x + int(rng.integers(1, 60))] = True
    return mask


@pytest.mark.parametrize("seed", range(60))
def test_igual_a_composicao(seed):
    rng = np.random.default_rng(seed)
    mask = _mask(rng)
    dpi_x = float(rng.choice([300, 360, 720, 1440]))
    dpi_y = float(rng.choice([300, 720, 2400]))
    fill = float(rng.choice([0, 0.05, 0.1, 0.3, 0.5, 1.0]))
    choke = float(rng.choice([0, 0.05, 0.1, 0.3, 0.5]))
    expected = morph.erode(morph.close_holes(mask, fill, dpi_x, dpi_y), choke, dpi_x, dpi_y)
    np.testing.assert_array_equal(morph.close_and_erode(mask, fill, choke, dpi_x, dpi_y), expected)


@pytest.mark.parametrize("shape", [(40, 63), (40, 64), (40, 65), (300, 1100)])
def test_caminho_em_bits_sem_composicao(monkeypatch, shape):
    """Padrões (0,3 mm, 720 × 2400): nada cai na composição; bordas das palavras de 64 bits."""
    rng = np.random.default_rng(shape[1])
    mask = rng.random(shape) < 0.97
    mask[:, :3] = False
    expected = morph.erode(morph.close_holes(mask, 0.3, 720, 2400), 0.3, 720, 2400)
    monkeypatch.setattr(morph, "close_holes", lambda *a: pytest.fail("usou a composição"))
    np.testing.assert_array_equal(morph.close_and_erode(mask, 0.3, 0.3, 720, 2400), expected)


def test_valores_invalidos_recusados():
    with pytest.raises(ValueError):
        morph.close_and_erode(np.ones((4, 4), bool), -1, 0.3, 720, 2400)
    with pytest.raises(ValueError):
        morph.close_and_erode(np.ones((4, 4), bool), 0.3, float("nan"), 720, 2400)


@pytest.mark.parametrize("seed", range(40))
def test_erosao_em_palavras_igual_a_erosao(seed):
    """_erode_packed sozinha: exterior como fundo, bits além da largura ignorados."""
    rng = np.random.default_rng(500 + seed)
    h, w = int(rng.integers(1, 70)), int(rng.integers(1, 200))
    mask = rng.random((h, w)) < rng.choice([0.7, 0.97, 1.0])
    sampling = (1 / float(rng.choice([300, 720, 2400])), 1 / float(rng.choice([300, 720, 1440])))
    while True:
        radius = float(rng.uniform(0, 0.02))
        widths = morph._row_widths(radius, sampling)
        if widths and morph._use_shifts(widths):
            break
    got = morph._unpack(morph._erode_packed(morph._pack(mask), w, widths), w)
    np.testing.assert_array_equal(got, morph._erode_region(mask, radius, sampling))


def test_fechamento_fica_na_caixa_da_regiao():
    """Base do atalho em close_and_erode: nada do fechamento cai na moldura."""
    rng = np.random.default_rng(1)
    for _ in range(200):
        mask = rng.random((int(rng.integers(1, 40)), int(rng.integers(1, 120)))) < 0.6
        if not mask.any():
            continue
        closed = morph.erode(morph.dilate(np.pad(mask, 20), 0.3, 720, 2400), 0.3, 720, 2400)
        rows, cols = np.flatnonzero(mask.any(1)), np.flatnonzero(mask.any(0))
        inside = np.zeros_like(closed)
        inside[20 + rows[0]:21 + rows[-1], 20 + cols[0]:21 + cols[-1]] = True
        assert not (closed & ~inside).any()


def _groups(rng, h, w, gaps):
    """Ilhas de primeiro plano em faixas de colunas, com vãos de larguras dadas."""
    mask = np.zeros((h, w), bool)
    x = int(rng.integers(0, 4))
    for gap in gaps:
        width = int(rng.integers(1, 40))
        block = rng.random((h, width)) < rng.choice([0.3, 0.8, 1.0])
        if rng.random() < 0.3:
            block[: int(rng.integers(0, h))] = False      # ilha que não ocupa todas as linhas
        mask[:, x:x + width] = block[:, : max(0, min(width, w - x))]
        x += width + gap
        if x >= w:
            break
    return mask


@pytest.mark.parametrize("seed", range(40))
def test_grupos_de_colunas_igual_a_composicao(seed):
    rng = np.random.default_rng(1000 + seed)
    dpi_x = float(rng.choice([300, 720, 1440]))
    dpi_y = float(rng.choice([720, 2400]))
    fill = float(rng.choice([0, 0.1, 0.3, 0.5]))
    choke = float(rng.choice([0, 0.1, 0.3]))
    reach = 2 * int(np.ceil(fill / 25.4 * dpi_x)) + int(np.ceil(choke / 25.4 * dpi_x)) + 2
    # Vãos em volta do alcance: logo abaixo (um grupo só), no limite e acima.
    gaps = [int(g) for g in rng.choice([1, reach - 1, reach, reach + 1, reach + 2, 3 * reach], 6)]
    mask = _groups(rng, int(rng.integers(5, 80)), 400, gaps)
    expected = morph.erode(morph.close_holes(mask, fill, dpi_x, dpi_y), choke, dpi_x, dpi_y)
    np.testing.assert_array_equal(morph.close_and_erode(mask, fill, choke, dpi_x, dpi_y), expected)


def test_grupos_separados_rodam_sozinhos(monkeypatch):
    mask = np.zeros((50, 600), bool)
    mask[5:45, 20:80] = True
    mask[10:30, 300:340] = True
    mask[:, 520:600] = True                 # encostado na borda direita, todas as linhas
    expected = morph.erode(morph.close_holes(mask, 0.3, 720, 2400), 0.3, 720, 2400)
    widths = []
    original = morph.close_and_erode

    def spy(m, *args):
        widths.append(m.shape[1])
        return original(m, *args)

    monkeypatch.setattr(morph, "close_and_erode", spy)
    got = original(mask, 0.3, 0.3, 720, 2400)
    assert widths == [60, 40, 80]
    np.testing.assert_array_equal(got, expected)
    assert morph._separate_column_groups(np.zeros((3, 9), bool), 2) is None
    assert morph._separate_column_groups(mask[:, :100], 5) is None
