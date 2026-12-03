"""Tela de meio-tom deslocada por tinta: sem ponto sobre ponto entre C, M, Y e K."""
import numpy as np
import pytest
from PIL import Image

from autorip.config import Settings
from autorip.engine import CHANNEL_SCREEN_INVERTED, CHANNEL_SCREEN_ROWS, Rip
from autorip.prt import read_header, read_rows

ORDER = ["K", "C", "M", "Y"]


def _source(tmp_path, mode, size=(300, 260)):
    rng = np.random.default_rng(8)
    base = rng.integers(0, 256, (12, 10, 4), dtype=np.uint8)
    pixels = np.asarray(Image.fromarray(base, "RGBA").resize(size, Image.BICUBIC))
    if mode == "RGB":
        pixels = pixels[..., :3]
    path = tmp_path / f"arte-{mode}.png"
    Image.fromarray(pixels, mode).save(path, dpi=(150, 150))
    return path


def _planes(tmp_path, source, name, noise=None, width_cm=6, **kw):
    settings = Settings(label_enabled=False, dpi_x=360, dpi_y=720, white_enabled=False,
                        channel_order=ORDER, **kw)
    rip = Rip(settings)
    if noise is not None:
        rip.noise = noise
    out = rip.process(str(source), str(tmp_path / f"{name}.PRT"), width_cm=width_cm)["output_path"]
    return read_rows(out, 0, read_header(out)["n_rows"])


def test_padrao_ligado():
    assert Settings().channel_screens is True


@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
@pytest.mark.parametrize("fast", [False, True])
def test_cada_tinta_usa_a_tela_deslocada(tmp_path, mode, fast):
    """Oráculo: tinta X = RIP de tela única com o ruído deslocado das linhas de X."""
    source = _source(tmp_path, mode)
    planes = _planes(tmp_path, source, "telas", experimental_fast_rip=fast)
    base = Rip(Settings(dpi_x=360, dpi_y=720)).noise
    for plane, ink in enumerate(ORDER):
        rolled = np.roll(base, -CHANNEL_SCREEN_ROWS[ink], axis=0)
        if ink in CHANNEL_SCREEN_INVERTED:
            rolled = 1 - rolled
        rolled.setflags(write=False)
        oracle = _planes(tmp_path, source, f"oraculo-{ink}", noise=rolled, channel_screens=False,
                         experimental_fast_rip=fast)
        np.testing.assert_array_equal(planes[plane], oracle[plane])


def test_caminho_por_tabela_usa_telas_por_tinta(tmp_path, monkeypatch):
    """Arte opaca grande usa a tabela de probabilidades; o resultado é o mesmo do oráculo."""
    source = _source(tmp_path, "RGB", size=(2400, 1600))
    calls = []
    original = Rip._opaque_color_levels
    monkeypatch.setattr(Rip, "_opaque_color_levels",
                        lambda self, rgb, ranks: calls.append(len(ranks)) or original(self, rgb, ranks))
    planes = _planes(tmp_path, source, "tabela", width_cm=20)
    assert calls and set(calls) == {4}          # uma tela por tinta no caminho por tabela
    base = Rip(Settings(dpi_x=360, dpi_y=720)).noise
    for plane, ink in enumerate(ORDER):
        rolled = np.roll(base, -CHANNEL_SCREEN_ROWS[ink], axis=0)
        if ink in CHANNEL_SCREEN_INVERTED:
            rolled = 1 - rolled
        rolled.setflags(write=False)
        oracle = _planes(tmp_path, source, f"or-{ink}", noise=rolled, channel_screens=False, width_cm=20)
        np.testing.assert_array_equal(planes[plane], oracle[plane])


def test_desligado_mantem_tela_unica_e_mesma_tinta(tmp_path):
    source = tmp_path / "cinza.png"
    Image.new("RGB", (300, 260), (150, 120, 130)).save(source, dpi=(150, 150))
    on = _planes(tmp_path, source, "on")
    off = _planes(tmp_path, source, "off", channel_screens=False)
    for a, b in zip(on, off):
        assert abs(int((a > 0).sum()) - int((b > 0).sum())) <= 0.01 * a.size
    # Tela única: as gotas de C e M coincidem muito mais que com telas deslocadas.
    def overlap(planes):
        c, m = planes[1] > 0, planes[2] > 0
        return (c & m).mean() / (c.mean() * m.mean())
    assert overlap(off) > overlap(on) + 0.3
