"""Tira em duas passadas: horizontal RGBa só no núcleo, halo só com o alfa (bytes iguais)."""
import numpy as np
import pytest
from PIL import Image

from autorip.config import Settings
from autorip.engine import Rip, _SplitStrip

vertical_first = pytest.mark.skipif(not Rip._pillow_vertical_first(),
                                    reason="este Pillow não faz a vertical primeiro: resize único")


def _image(mode, w, h, seed):
    rng = np.random.default_rng(seed)
    base = rng.integers(0, 256, (max(2, h // 6), max(2, w // 6), 4), dtype=np.uint8)
    pixels = np.asarray(Image.fromarray(base, "RGBA").resize((w, h), Image.BICUBIC)).copy()
    pixels[..., :3] ^= rng.integers(0, 24, (h, w, 3), dtype=np.uint8)   # textura fina
    pixels[..., 3][rng.random((h, w)) < .1] = 0
    rgba = Image.fromarray(pixels, "RGBA")
    return rgba.convert("RGB") if mode == "RGB" else rgba.convert("RGBa")


def test_prova_distingue_a_ordem_das_passadas():
    """As duas ordens dão bytes diferentes na prova; o resize é uma delas e a prova diz qual."""
    rng = np.random.default_rng(7)
    source = Image.fromarray(rng.integers(0, 256, (61, 23, 4), dtype=np.uint8), "RGBa")
    box, size = (0, 10.37, 23, 14.91), (57, 11)
    whole = source.resize(size, Image.LANCZOS, box=box).tobytes()
    horizontal = source.resize((57, 61), Image.LANCZOS)
    horizontal_first = horizontal.resize(size, Image.LANCZOS, box=(0, 10.37, 57, 14.91)).tobytes()
    vertical = source.resize((23, 11), Image.LANCZOS, box=box)
    vertical_first = vertical.resize(size, Image.LANCZOS).tobytes()
    assert horizontal_first != vertical_first
    assert whole in (horizontal_first, vertical_first)
    assert Rip._pillow_vertical_first() is (whole == vertical_first)


@vertical_first
@pytest.mark.parametrize("mode", ["RGBa", "RGB"])
@pytest.mark.parametrize("mirror", [False, True])
@pytest.mark.parametrize("seed", range(4))
def test_igual_ao_resize_unico(mode, mirror, seed):
    rng = np.random.default_rng(seed)
    w, h = int(rng.integers(20, 90)), int(rng.integers(60, 200))
    im = _image(mode, w, h, seed)
    n_dots, art_rows = int(w * rng.uniform(1.3, 3.1)), int(h * rng.uniform(2.5, 8))
    rip = Rip(Settings(label_enabled=False))
    for _ in range(6):
        row0 = int(rng.integers(0, art_rows - 30))
        row1 = min(art_rows, row0 + int(rng.integers(12, 60)))
        core0 = row0 + int(rng.integers(0, 5)) * (row0 > 0)
        core1 = row1 - int(rng.integers(0, 5)) * (row1 < art_rows)
        if (core0, core1) == (row0, row1):
            core1 -= 1
        split = rip._split_strip(im, n_dots, art_rows, row0, row1, core0, core1)
        assert isinstance(split, _SplitStrip)
        whole = Rip._resample_strip(im, n_dots, art_rows, row0, row1)
        if mirror:
            whole, split = whole.transpose(Image.FLIP_LEFT_RIGHT), split.transpose(Image.FLIP_LEFT_RIGHT)
        if mode == "RGBa":
            np.testing.assert_array_equal(split.alpha(), Rip._strip_alpha(whole))
        box = (0, core0 - row0, n_dots, core1 - row0)
        with whole.crop(box) as expected, split.crop(box) as color:
            assert color.mode == expected.mode and color.size == expected.size
            assert color.tobytes() == expected.tobytes()
        split.close()


@pytest.mark.parametrize("case", ["mesma largura", "sem halo", "rgba 1:1", "largura encolhe"])
def test_fora_do_regime_usa_resize_unico(case):
    rip = Rip(Settings(label_enabled=False))
    im = _image("RGBa", 40, 120, 1)
    args = {"mesma largura": (im, 40, 600, 10, 50, 12, 48),
            "sem halo": (im, 90, 600, 10, 50, 10, 50),
            "rgba 1:1": (im.convert("RGBA"), 90, 600, 10, 50, 12, 48),
            "largura encolhe": (_image("RGBa", 400, 60, 2), 20, 61, 10, 50, 12, 48)}[case]
    assert rip._split_strip(*args) is None


def _bytes(tmp_path, source, name, disable=False, monkeypatch=None, **kw):
    if disable:
        monkeypatch.setattr(Rip, "_split_strip", lambda self, *a: None)
    settings = Settings(label_enabled=False, dpi_x=360, dpi_y=720, auto_rotate=False, **kw)
    out = Rip(settings).process(str(source), str(tmp_path / f"{name}.PRT"), width_cm=10)["output_path"]
    if disable:
        monkeypatch.undo()
    with open(out, "rb") as f:
        return f.read()


@vertical_first
@pytest.mark.parametrize("opaque", [False, True])
@pytest.mark.parametrize("kw", [{}, {"mirror": False}, {"white_enabled": False}, {"legacy_edges": True}])
def test_prt_igual_com_e_sem_tira_em_duas_passadas(tmp_path, monkeypatch, opaque, kw):
    im = _image("RGBa", 200, 640, 11).convert("RGBA")   # alta: tiras com menos linhas que a arte
    source = tmp_path / "arte.png"
    (im.convert("RGB") if opaque else im).save(source, dpi=(150, 150))
    used = []
    original = Rip._split_strip

    def spy(self, *args):
        result = original(self, *args)
        used.append(result is not None)
        return result

    monkeypatch.setattr(Rip, "_split_strip", spy)
    split = _bytes(tmp_path, source, "duas", **kw)
    monkeypatch.undo()
    assert any(used)
    assert split == _bytes(tmp_path, source, "uma", disable=True, monkeypatch=monkeypatch, **kw)


@vertical_first
@pytest.mark.parametrize("mirror", [False, True])
def test_alfa_da_vertical_com_bordas_duras(mirror):
    # Alfa 0/255 em blocos: o Lanczos oscila e corta em 0 e 255 nas bordas.
    rng = np.random.default_rng(11)
    pixels = rng.integers(0, 256, (240, 70, 4), dtype=np.uint8)
    pixels[..., 3] = np.where((np.arange(240)[:, None] // 9 + np.arange(70) // 7) % 3 == 0, 0, 255)
    im = Image.fromarray(pixels, "RGBA").convert("RGBa")
    n_dots, art_rows = 173, 1111
    rip = Rip(Settings(label_enabled=False))
    for row0, row1 in [(0, 57), (300, 377), (1040, 1111)]:
        core0, core1 = row0 + (row0 > 0) * 3, row1 - (row1 < art_rows) * 3 - (row1 == art_rows)
        split = rip._split_strip(im, n_dots, art_rows, row0, row1, core0, core1)
        whole = Rip._resample_strip(im, n_dots, art_rows, row0, row1)
        if mirror:
            whole, split = whole.transpose(Image.FLIP_LEFT_RIGHT), split.transpose(Image.FLIP_LEFT_RIGHT)
        alpha = split.alpha()
        assert alpha.shape == (row1 - row0, n_dots)
        np.testing.assert_array_equal(alpha, Rip._strip_alpha(whole))
        split.close()
