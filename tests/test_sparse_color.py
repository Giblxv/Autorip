"""Cor só nos blocos de colunas com alfa: mesmos níveis e mesmo PRT."""
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from autorip import engine
from autorip.config import Settings
from autorip.engine import Rip

ICC = Path(__file__).resolve().parents[1] / "Sublinks_DTF_E602 LM720x2400 8Pass .icc"


def _sheet(path, seed, logos, size=(900, 1400), soft=False):
    """Folha com logos sobre fundo transparente (bordas 0/255, ou suaves)."""
    rng = np.random.default_rng(seed)
    h, w = size
    pixels = np.zeros((h, w, 4), np.uint8)
    for y, x, lh, lw in logos:
        logo = rng.integers(0, 256, (lh, lw, 4), dtype=np.uint8)
        alpha = np.where(rng.random((lh, lw)) < .15, 0, 255).astype(np.uint8)
        if soft:
            alpha[: lh // 3] = rng.integers(1, 255, (lh // 3, lw), dtype=np.uint8)
        logo[..., 3] = alpha
        pixels[y:y + lh, x:x + lw] = logo
    Image.fromarray(pixels, "RGBA").save(path, dpi=(150, 150))
    return path


LOGOS = [(40, 30, 140, 160), (40, 900, 120, 200), (420, 380, 160, 130), (700, 1180, 150, 170)]


def _prt(tmp_path, source, settings, name, monkeypatch=None, dense=False):
    if dense:
        monkeypatch.setattr(Rip, "COLOR_RUNS_MAX_OCCUPANCY", -1.0)    # nunca por blocos
    info = Rip(settings).process(str(source), str(tmp_path / name), width_cm=20)
    if dense:
        monkeypatch.undo()
    with open(info["output_path"], "rb") as handle:
        return handle.read()


@pytest.mark.parametrize("options", [
    dict(),
    dict(mirror=False),
    dict(channel_screens=False),
    dict(icc_path=str(ICC)),
    dict(small_drop_ratio=.2, ink_curve="linear"),
    dict(channel_order=["M", "Y", "K", "C"], ink_limit=dict(C=35.5, M=0, Y=88.25, K=100)),
])
@pytest.mark.parametrize("soft", [False, True])
def test_prt_igual_com_e_sem_blocos(tmp_path, monkeypatch, options, soft):
    source = _sheet(tmp_path / "folha.png", 3, LOGOS, soft=soft)
    settings = Settings(label_enabled=False, auto_rotate=False, dpi_x=720, dpi_y=1200, **options)
    used = []
    original = Rip._opaque_color_levels

    def spy(self, rgb, ranks, alpha=None):
        used.append(rgb.width)
        return original(self, rgb, ranks, alpha)

    monkeypatch.setattr(Rip, "_opaque_color_levels", spy)
    sparse = _prt(tmp_path, source, settings, "blocos.PRT")
    n_dots = max(used)
    assert min(used) < n_dots              # algum bloco compacto foi usado
    dense = _prt(tmp_path, source, settings, "inteira.PRT", monkeypatch, dense=True)
    assert sparse == dense


def test_tira_sem_alfa_zera_a_cor_sem_converter(monkeypatch):
    rip = Rip(Settings(label_enabled=False))
    assert rip._threshold_ranks(1, 1, 0) is not None
    calls = []
    monkeypatch.setattr(Rip, "_opaque_color_levels", lambda *a, **k: calls.append(a))
    out = [np.full((5, 1000), 7, np.uint8) for _ in range(4)]
    ranks = engine._Screens([None] * 4)
    ranks.rows, ranks.out = [(0, False)] * 4, out
    with Image.new("RGB", (1000, 5), "red") as rgb:
        levels = rip._sparse_color_levels(rgb, ranks, np.zeros((5, 1000), np.uint8))
    assert not calls and all(level is plane for level, plane in zip(levels, out))
    assert not any(plane.any() for plane in out)


def test_ocupacao_alta_vai_inteira(monkeypatch):
    rip = Rip(Settings(label_enabled=False))
    rip._threshold_ranks(1, 1, 0)
    widths = []
    monkeypatch.setattr(Rip, "_opaque_color_levels", lambda self, rgb, *a: widths.append(rgb.width))
    alpha = np.zeros((4, 1000), np.uint8)
    alpha[:, ::100] = 255                  # todos os blocos de 256 colunas com arte
    ranks = engine._Screens([None] * 4)
    ranks.rows, ranks.out = [(0, False)] * 4, [np.empty((4, 1000), np.uint8) for _ in range(4)]
    with Image.new("RGB", (1000, 4)) as rgb:
        rip._sparse_color_levels(rgb, ranks, alpha)
    assert widths == [1000]


def test_drop_levels_substituido_mantem_caminho_inteiro(monkeypatch):
    rip = Rip(Settings(label_enabled=False))
    rip._threshold_ranks(1, 1, 0)
    rip._drop_levels = lambda small, large: Rip._drop_levels(small, large)
    widths = []
    monkeypatch.setattr(Rip, "_opaque_color_levels", lambda self, rgb, *a: widths.append(rgb.width))
    alpha = np.zeros((4, 2000), np.uint8)
    alpha[:, 10] = 255
    ranks = engine._Screens([None] * 4)
    ranks.rows, ranks.out = [(0, False)] * 4, [np.empty((4, 2000), np.uint8) for _ in range(4)]
    with Image.new("RGB", (2000, 4)) as rgb:
        rip._sparse_color_levels(rgb, ranks, alpha)
    assert widths == [2000]


@pytest.mark.parametrize("options", [
    dict(),
    dict(white_density=.45, white_alpha_threshold=.3),
    dict(white_fill_holes_mm=0, white_choke_mm=.5),
    dict(white_drop_size="small"),
])
@pytest.mark.parametrize("seed", range(3))
def test_branco_por_blocos_igual(monkeypatch, options, seed):
    rng = np.random.default_rng(50 + seed)
    rip = Rip(Settings(label_enabled=False, **options))
    if rip._white_inverse() is None:
        pytest.skip("grade inversa do branco indisponível nesta configuração")
    h, w = 420, 2100
    alpha = np.zeros((h, w), np.uint8)
    for _ in range(5):                       # logos: miolo cheio, bordas parciais, furos
        y, x = int(rng.integers(0, h - 200)), int(rng.integers(0, w - 200))
        logo = np.full((int(rng.integers(120, 200)), int(rng.integers(40, 200))), 255, np.uint8)
        logo[rng.random(logo.shape) < .002] = 0          # furos esparsos
        logo[:3] = rng.integers(1, 255, logo[:3].shape, dtype=np.uint8)
        alpha[y:y + logo.shape[0], x:x + logo.shape[1]] = logo
    k0, k1, y0 = 40, 380, int(rng.integers(0, 5000))
    sparse = rip._white_levels_u8(alpha, y0, k0, k1)
    monkeypatch.setattr(Rip, "COLOR_RUNS_MAX_OCCUPANCY", -1.0)
    dense = rip._white_levels_u8(alpha, y0, k0, k1)
    np.testing.assert_array_equal(sparse, dense)
    assert dense.any()
