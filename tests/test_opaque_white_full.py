"""Branco da tira toda coberta (arte opaca) sem máscara nem morfologia na tira."""
import itertools

import numpy as np
import pytest
from PIL import Image

from autorip import morph
from autorip.config import Settings
from autorip.engine import Rip


@pytest.mark.parametrize("shape,fill,choke,dpi_x,dpi_y", list(itertools.product(
    [(60, 90), (1, 5), (400, 300), (7, 1000)], [0, .3, 1], [0, .1, .3, 2], [720, 300], [2400, 720])))
def test_fatoracao_igual_a_morfologia(shape, fill, choke, dpi_x, dpi_y):
    expected = morph.close_and_erode(np.ones(shape, bool), fill, choke, dpi_x, dpi_y)
    rows, columns = morph.close_and_erode_full(shape, fill, choke, dpi_x, dpi_y)
    np.testing.assert_array_equal(rows[:, None] & columns[None, :], expected)


def test_fatoracao_valida_parametros():
    with pytest.raises(ValueError):
        morph.close_and_erode_full((4, 4), -1, .3, 720, 2400)
    with pytest.raises(ValueError):
        morph.close_and_erode_full((4, 4), .3, .3, 0, 2400)


def _reference(rip, alpha, y0, k0, k1):
    """O caminho geral: máscara, fechamento + recuo e branco binário nas linhas do núcleo."""
    s = rip.s
    mask = morph.close_and_erode(alpha >= s.white_alpha_threshold, s.white_fill_holes_mm,
                                 s.white_choke_mm, s.dpi_x, s.dpi_y)
    levels = np.zeros(alpha.shape, np.uint8)
    levels[k0:k1] = rip._binary_white_levels(mask[k0:k1], y0 + k0)
    return levels


@pytest.mark.parametrize("options", [
    dict(), dict(white_density=.6, small_drop_ratio=.25), dict(white_choke_mm=0.0),
    dict(white_choke_mm=1.5, white_fill_holes_mm=0.0), dict(dpi_x=360, dpi_y=720),
])
@pytest.mark.parametrize("height,k0,k1,y0", [(300, 89, 211, 0), (300, 0, 300, 77), (200, 0, 120, 0),
                                             (200, 150, 200, 5000), (40, 3, 4, 255)])
def test_niveis_iguais_ao_caminho_geral(options, height, k0, k1, y0):
    rip = Rip(Settings(label_enabled=False, **options))
    alpha = np.ones((height, 1300), bool)
    levels = rip._white_levels_rows(alpha, y0, None, k0, k1)
    np.testing.assert_array_equal(levels, _reference(rip, alpha, y0, k0, k1))


def test_tira_parcial_continua_no_caminho_geral(monkeypatch):
    rip = Rip(Settings(label_enabled=False))
    monkeypatch.setattr(morph, "close_and_erode_full",
                        lambda *a: pytest.fail("tira parcial não é toda coberta"))
    alpha = np.ones((120, 900), bool)
    alpha[:30] = False                      # começo da arte dentro da tira
    levels = rip._white_levels_rows(alpha, 0, None, 20, 100)
    np.testing.assert_array_equal(levels, _reference(rip, alpha, 0, 20, 100))


class _NeverFull(np.ndarray):
    """Alfa cuja verificação "toda coberta" sempre falha: força o caminho geral."""

    def all(self, *args, **kwargs):
        if not args and not kwargs:
            return False
        return super().all(*args, **kwargs)


@pytest.mark.parametrize("options", [dict(), dict(white_density=.5), dict(mirror=False, white_planes=[4, 5])])
def test_prt_igual_ao_caminho_geral(tmp_path, monkeypatch, options):
    rng = np.random.default_rng(9)
    source = tmp_path / "opaca.png"
    Image.fromarray(rng.integers(0, 256, (700, 450, 3), dtype=np.uint8), "RGB").save(source, dpi=(150, 150))
    settings = Settings(label_enabled=False, auto_rotate=False, dpi_x=720, dpi_y=1200, **options)
    used = []
    original_full = morph.close_and_erode_full

    def spy(*args):
        used.append(args[0])
        return original_full(*args)

    monkeypatch.setattr(morph, "close_and_erode_full", spy)
    Rip(settings).process(str(source), str(tmp_path / "direto.PRT"), width_cm=12)
    assert used                                     # alguma tira toda coberta
    original_rows = Rip._white_levels_rows
    monkeypatch.setattr(Rip, "_white_levels_rows",
                        lambda self, alpha, *a: original_rows(self, alpha.view(_NeverFull), *a))
    used.clear()
    Rip(settings).process(str(source), str(tmp_path / "geral.PRT"), width_cm=12)
    assert not used
    assert (tmp_path / "direto.PRT").read_bytes() == (tmp_path / "geral.PRT").read_bytes()
