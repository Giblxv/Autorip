"""Cor da arte opaca em blocos de linhas: mesmos níveis e mesmo PRT."""
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from autorip import engine
from autorip.config import Settings
from autorip.engine import Rip

ICC = Path(__file__).resolve().parents[1] / "Sublinks_DTF_E602 LM720x2400 8Pass .icc"


def _photo(path, size=(700, 900)):
    """Arte RGB opaca com gradiente e ruído (todas as faixas de tinta)."""
    rng = np.random.default_rng(11)
    h, w = size
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    rgb = np.stack([xx / w * 255, yy / h * 255, (xx + yy) % 300 * .85], -1)
    rgb += rng.normal(0, 12, rgb.shape)
    Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), "RGB").save(path, dpi=(150, 150))
    return path


def _prt(tmp_path, source, settings, name):
    info = Rip(settings).process(str(source), str(tmp_path / name), width_cm=20)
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
def test_prt_igual_com_e_sem_blocos_de_linhas(tmp_path, monkeypatch, options):
    source = _photo(tmp_path / "foto.png")
    settings = Settings(label_enabled=False, auto_rotate=False, dpi_x=720, dpi_y=1200, **options)
    heights = []
    original = Rip._opaque_color_rows

    def spy(self, rgb, ranks, alpha=None):
        heights.append(rgb.height)
        return original(self, rgb, ranks, alpha)

    monkeypatch.setattr(Rip, "_opaque_color_rows", spy)
    # Bloco ímpar: os cortes não caem em múltiplos do período vertical da tela.
    monkeypatch.setattr(Rip, "OPAQUE_COLOR_CHUNK_ROWS", 23)
    chunked = _prt(tmp_path, source, settings, "blocos.PRT")
    assert heights and max(heights) == 23      # a cor passou pelos blocos
    monkeypatch.setattr(Rip, "OPAQUE_COLOR_CHUNK_ROWS", 10 ** 9)
    heights.clear()
    whole = _prt(tmp_path, source, settings, "inteira.PRT")
    assert max(heights) > 23
    assert chunked == whole


def _ranks(rip, height, width, start, out):
    ranks = engine._Screens([None] * 4)
    ranks.rows = [(start + 17 * channel, channel % 2 == 1) for channel in range(4)]
    ranks.out = out
    return ranks


@pytest.mark.parametrize("start", [0, 250, 1000])
def test_niveis_iguais_por_blocos(monkeypatch, start):
    rip = Rip(Settings(label_enabled=False))
    assert rip._threshold_ranks(1, 1, 0) is not None
    rng = np.random.default_rng(start)
    height, width = 301, 517
    pixels = rng.integers(0, 256, (height, width, 3), dtype=np.uint8)
    with Image.fromarray(pixels, "RGB") as rgb:
        monkeypatch.setattr(Rip, "OPAQUE_COLOR_CHUNK_ROWS", 10 ** 9)
        whole = [np.full((height, width), 9, np.uint8) for _ in range(4)]
        expected = rip._opaque_color_levels(rgb, _ranks(rip, height, width, start, whole))
        monkeypatch.setattr(Rip, "OPAQUE_COLOR_CHUNK_ROWS", 40)
        # Saída dentro de um plano maior (como o plano final da tira, com halo).
        planes = [np.full((height + 6, width), 9, np.uint8) for _ in range(4)]
        out = [plane[3:3 + height] for plane in planes]
        levels = rip._opaque_color_levels(rgb, _ranks(rip, height, width, start, out))
    for level, plane, reference in zip(levels, planes, expected):
        assert np.shares_memory(level, plane)
        np.testing.assert_array_equal(level, reference)
        assert (plane[:3] == 9).all() and (plane[-3:] == 9).all()   # halo intocado


def test_com_alfa_nao_divide_em_blocos(monkeypatch):
    rip = Rip(Settings(label_enabled=False))
    calls = []
    original = Rip._opaque_color_rows

    def spy(self, rgb, ranks, alpha=None):
        calls.append(rgb.height)
        return original(self, rgb, ranks, alpha)

    monkeypatch.setattr(Rip, "_opaque_color_rows", spy)
    monkeypatch.setattr(Rip, "OPAQUE_COLOR_CHUNK_ROWS", 8)
    height, width = 64, 300
    out = [np.zeros((height, width), np.uint8) for _ in range(4)]
    alpha = np.full((height, width), 255, np.uint8)
    with Image.new("RGB", (width, height), "red") as rgb:
        rip._opaque_color_levels(rgb, _ranks(rip, height, width, 0, out), alpha)
    assert calls == [height]
