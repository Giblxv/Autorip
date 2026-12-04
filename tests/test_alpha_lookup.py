"""Arte com transparência usa a tabela (alfa, CMYK) e gera os mesmos bytes do caminho direto."""
import numpy as np
import pytest
from PIL import Image

from autorip import engine
from autorip.config import Settings
from autorip.engine import Rip


def _art(tmp_path):
    """RGBA grande com todos os 256 níveis de alfa e cores variadas."""
    rng = np.random.default_rng(5)
    h, w = 1200, 1800
    base = rng.integers(0, 256, (24, 36, 3), dtype=np.uint8)
    rgb = np.asarray(Image.fromarray(base).resize((w, h), Image.BICUBIC))
    alpha = np.tile(np.arange(256, dtype=np.uint8), (h, w // 256 + 1))[:, :w]
    alpha[:, ::7] = 255
    alpha[100:300] = 0
    path = tmp_path / "alfa.png"
    Image.fromarray(np.dstack([rgb, alpha]), "RGBA").save(path, dpi=(150, 150))
    return path


def _bytes(tmp_path, source, name, direct=False, monkeypatch=None, **kw):
    if direct:
        monkeypatch.setattr(Rip, "_threshold_ranks", lambda self, *a: None)
    settings = Settings(label_enabled=False, dpi_x=360, dpi_y=720, auto_rotate=False, **kw)
    out = Rip(settings).process(str(source), str(tmp_path / f"{name}.PRT"), width_cm=20)["output_path"]
    if direct:
        monkeypatch.undo()
    with open(out, "rb") as f:
        return f.read()


@pytest.mark.parametrize("kw", [
    {},
    {"ink_curve": "linear"},
    {"small_drop_ratio": 0.3, "mirror": False},
    {"ink_limit": {"C": 80, "M": 95, "Y": 100, "K": 60}},
    {"channel_screens": False, "white_enabled": False},
])
def test_tabela_com_alfa_igual_ao_caminho_direto(tmp_path, monkeypatch, kw):
    source = _art(tmp_path)
    calls = []
    original = Rip._opaque_color_levels

    def spy(self, rgb, ranks, alpha=None):
        calls.append(alpha is not None)
        return original(self, rgb, ranks, alpha)

    monkeypatch.setattr(Rip, "_opaque_color_levels", spy)
    table = _bytes(tmp_path, source, "tabela", **kw)
    assert calls and any(calls)                       # a tabela com alfa foi usada
    monkeypatch.undo()
    direct = _bytes(tmp_path, source, "direto", direct=True, monkeypatch=monkeypatch, **kw)
    assert table == direct


def test_bordas_antigas_continuam_no_caminho_direto(tmp_path, monkeypatch):
    source = _art(tmp_path)
    calls = []
    original = Rip._opaque_color_levels
    monkeypatch.setattr(Rip, "_opaque_color_levels",
                        lambda self, rgb, ranks, alpha=None: calls.append(alpha) or original(self, rgb, ranks, alpha))
    _bytes(tmp_path, source, "legado", legacy_edges=True)
    assert all(alpha is None for alpha in calls)


def test_tabela_cobre_todos_os_pares():
    small, large = Rip._alpha_cutoffs(0.4, (1.0, 1.0, 1.0, 1.0), "flexiprint")
    assert small.shape == large.shape == (4, 65536)
    assert not small.flags.writeable
    # alfa 0 -> sem tinta; alfa 255 -> igual à tabela opaca.
    opaque_small, opaque_large = Rip._opaque_cutoffs(0.4, (1.0, 1.0, 1.0, 1.0), "flexiprint")
    assert not small[:, :256].any() and not large[:, :256].any()
    np.testing.assert_array_equal(small[:, 255 * 256:], opaque_small)
    np.testing.assert_array_equal(large[:, 255 * 256:], opaque_large)
