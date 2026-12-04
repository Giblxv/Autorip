"""Passada vertical só nas colunas com arte: bytes iguais ao resize da largura inteira."""
import numpy as np
import pytest
from PIL import Image

from autorip.config import Settings
from autorip.engine import Rip, _column_runs


def _sheet(h, w, seed, empty):
    rng = np.random.default_rng(seed)
    pixels = rng.integers(0, 256, (h, w, 4), dtype=np.uint8)
    for x0, x1 in empty:
        pixels[:, x0:x1] = 0
    with Image.fromarray(pixels, "RGBA") as rgba:
        return rgba.convert("RGBa")


def test_column_runs_une_buracos_pequenos():
    used = np.zeros(200, bool)
    used[[3, 4, 5, 20, 60, 61, 199]] = True
    assert _column_runs(used, 32) == [(3, 21), (60, 62), (199, 200)]
    assert _column_runs(used, 0) == [(3, 6), (20, 21), (60, 62), (199, 200)]
    assert _column_runs(np.zeros(9, bool), 4) == []
    assert _column_runs(np.ones(9, bool), 4) == [(0, 9)]


def test_prova_do_pillow_aceita():
    assert Rip._pillow_column_runs() is True


@pytest.mark.parametrize("seed", range(6))
def test_igual_a_vertical_inteira(seed):
    rng = np.random.default_rng(100 + seed)
    w = int(rng.integers(300, 900))
    h = int(rng.integers(150, 400))
    # Faixas vazias em posições aleatórias (algumas com borda na imagem).
    cuts = sorted(rng.choice(np.arange(1, w), size=8, replace=False).tolist())
    empty = [(cuts[i], cuts[i + 1]) for i in range(0, 8, 2)] + [(0, int(rng.integers(0, 60)))]
    im = _sheet(h, w, seed, empty)
    for _ in range(5):
        rows = int(rng.integers(20, 300))
        art_rows = int(h * rng.uniform(1.5, 9))
        row0 = int(rng.integers(0, art_rows - rows))
        sy = h / art_rows
        box = (0, row0 * sy, w, (row0 + rows) * sy)
        expected = im.resize((w, rows), Image.LANCZOS, box=box)
        got = Rip._vertical_pass(im, rows, box)
        assert got.mode == "RGBa" and got.size == expected.size
        assert got.tobytes() == expected.tobytes()


def test_tira_toda_transparente_sem_resize(monkeypatch):
    im = _sheet(120, 400, 1, [(0, 400)])
    calls = []
    original = Image.Image.resize
    monkeypatch.setattr(Image.Image, "resize", lambda self, *a, **k: calls.append(a) or original(self, *a, **k))
    got = Rip._vertical_pass(im, 50, (0, 10.5, 400, 40.25))
    assert not calls and got.size == (400, 50) and not got.getbbox(alpha_only=False)


def test_usa_trechos_so_quando_compensa(monkeypatch):
    sparse = _sheet(120, 600, 2, [(0, 250), (300, 600)])
    dense = _sheet(120, 600, 3, [(10, 20)])
    sizes = []
    original = Image.Image.resize

    def spy(self, size, *a, **k):
        sizes.append(size)
        return original(self, size, *a, **k)

    monkeypatch.setattr(Image.Image, "resize", spy)
    box = (0, 20.3, 600, 70.9)
    Rip._vertical_pass(sparse, 100, box)
    assert sizes == [(50, 100)]
    sizes.clear()
    Rip._vertical_pass(dense, 100, box)
    assert sizes == [(600, 100)]          # ocupação alta: resize inteiro, como antes
    sizes.clear()
    with sparse.convert("RGB") as rgb:
        Rip._vertical_pass(rgb, 100, box)
    assert sizes == [(600, 100)]          # opaco: sem atalho


def test_prova_recusada_mantem_resize_inteiro(monkeypatch):
    monkeypatch.setattr(Rip, "_pillow_column_runs", staticmethod(lambda: False))
    im = _sheet(120, 600, 4, [(0, 500)])
    box = (0, 20.3, 600, 70.9)
    assert Rip._vertical_pass(im, 100, box).tobytes() == im.resize((600, 100), Image.LANCZOS, box=box).tobytes()


def test_prt_igual_em_folha_com_logos(tmp_path, monkeypatch):
    rng = np.random.default_rng(9)
    pixels = np.zeros((900, 700, 4), np.uint8)
    for y, x in [(40, 30), (40, 400), (420, 200), (700, 520)]:
        logo = rng.integers(0, 256, (120, 140, 4), dtype=np.uint8)
        logo[..., 3] = np.where(rng.random((120, 140)) < .2, 0, 255)
        pixels[y:y + 120, x:x + 140] = logo
    source = tmp_path / "folha.png"
    Image.fromarray(pixels, "RGBA").save(source, dpi=(150, 150))
    settings = Settings(label_enabled=False, dpi_x=360, dpi_y=1200, auto_rotate=False)
    fast = Rip(settings).process(str(source), str(tmp_path / "trechos.PRT"), width_cm=10)
    monkeypatch.setattr(Rip, "VERTICAL_RUNS_MAX_OCCUPANCY", -1.0)   # nunca por trechos
    whole = Rip(settings).process(str(source), str(tmp_path / "inteira.PRT"), width_cm=10)
    with open(fast["output_path"], "rb") as a, open(whole["output_path"], "rb") as b:
        assert a.read() == b.read()


@pytest.mark.parametrize("projection", [True, False])
def test_colunas_usadas_contam_todas_as_bandas(projection):
    from autorip.engine import _used_columns
    pixels = np.zeros((4, 9, 4), np.uint8)
    pixels[1, 2] = (9, 0, 0, 0)          # só cor (alfa 0): ainda é conteúdo
    pixels[3, 5] = (0, 0, 0, 7)          # só alfa
    pixels[0, 8] = (0, 0, 3, 0)
    image = Image.frombuffer("RGBa", (9, 4), pixels.tobytes(), "raw", "RGBa", 0, 1)
    if not projection:
        class Raster:                    # Pillow sem getprojection: leitura do raster
            im, width = object(), 9

            def __array__(self, dtype=None, copy=None):
                return pixels
        image = Raster()
    used = _used_columns(image)
    assert used.tolist() == [False, False, True, False, False, True, False, False, True]
