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


def _art_bordas(tmp_path):
    """Arte quase toda opaca, com furos (alfa 0) e bordas finas de alfa parcial."""
    rng = np.random.default_rng(9)
    h, w = 1200, 1800
    base = rng.integers(0, 256, (24, 36, 3), dtype=np.uint8)
    rgb = np.asarray(Image.fromarray(base).resize((w, h), Image.BICUBIC))
    yy, xx = np.mgrid[0:h, 0:w]
    r = np.hypot(yy - h / 2, xx - w / 2)
    alpha = np.full((h, w), 255, np.uint8)
    alpha[r > 560] = 0
    ring = (r > 540) & (r <= 560)
    alpha[ring] = (255 * (560 - r[ring]) / 20).astype(np.uint8)
    alpha[(yy // 150 + xx // 150) % 5 == 0] = 0
    path = tmp_path / "bordas.png"
    Image.fromarray(np.dstack([rgb, alpha]), "RGBA").save(path, dpi=(150, 150))
    return path


@pytest.mark.parametrize("kw", [
    {},
    {"ink_curve": "linear", "small_drop_ratio": 0.25},
    {"ink_limit": {"C": 70, "M": 100, "Y": 90, "K": 55}, "mirror": False},
    {"channel_screens": False},
])
@pytest.mark.parametrize("opaque", [False, True])
def test_grade_inversa_igual_ao_caminho_direto(tmp_path, monkeypatch, kw, opaque):
    source = _art_bordas(tmp_path)
    if opaque:
        rgb = tmp_path / "opaca.png"
        Image.open(source).convert("RGB").save(rgb, dpi=(150, 150))
        source = rgb
    used = []
    original = Rip._inverse_screens

    def spy(self, *args):
        result = original(self, *args)
        used.append(result is not None)
        return result

    monkeypatch.setattr(Rip, "_inverse_screens", spy)
    fast = _bytes(tmp_path, source, "inversa", **kw)
    assert used and all(used)
    monkeypatch.undo()
    direct = _bytes(tmp_path, source, "direto", direct=True, monkeypatch=monkeypatch, **kw)
    assert fast == direct


def test_corte_nao_monotonico_usa_tabela(tmp_path):
    rip = Rip(Settings(label_enabled=False))
    rip._threshold_ranks(4, 4, 0)
    cut = np.array([0, 5, 3] + [9] * 253, np.uint32)
    assert rip._inverse_screens(("x",), 0, False, cut, cut) is None
    ok = np.arange(256, dtype=np.uint32) * 256
    small, large = rip._inverse_screens(("y",), 0, False, ok, ok)
    base = rip._opaque_ranks
    v = np.arange(256, dtype=np.uint8)
    for k in (0, 1, 255, 256, 65535):
        pos = np.argwhere(base == k)
        if len(pos):
            y, x = pos[0]
            np.testing.assert_array_equal(v > small[y, x], ok[v] > k)


@pytest.mark.parametrize("y0,height", [(0, 1), (0, 256), (255, 2), (100, 700), (513, 300)])
def test_comparacao_ladrilhada(y0, height):
    rng = np.random.default_rng(y0 + height)
    band = rng.integers(0, 256, (256, 37), dtype=np.uint8)
    values = rng.integers(0, 256, (height, 37), dtype=np.uint8)
    rows = (y0 + np.arange(height)) % 256
    np.testing.assert_array_equal(engine._greater_tiled(values, band, y0), values > band[rows])


def test_faixas_inversas_liberadas_ao_fim_do_trabalho(tmp_path):
    rip = Rip(Settings(label_enabled=False, dpi_x=360, dpi_y=720, auto_rotate=False))
    source = tmp_path / "opaca.png"
    Image.open(_art_bordas(tmp_path)).convert("RGB").save(source, dpi=(150, 150))
    seen = []
    original = Rip._inverse_band

    def spy(self, grid, width):
        seen.append(width)
        return original(self, grid, width)

    Rip._inverse_band = spy
    try:
        rip.process(str(source), str(tmp_path / "a.PRT"), width_cm=20)
    finally:
        Rip._inverse_band = original
    assert seen
    assert not rip.__dict__.get("_inverse_bands")


@pytest.mark.parametrize("opaque", [False, True])
def test_grade_inversa_nao_monta_tela_da_tira(tmp_path, monkeypatch, opaque):
    """Com grade inversa, a tela uint16 da tira (altura × largura) nem é montada."""
    source = _art_bordas(tmp_path)
    if opaque:
        rgb = tmp_path / "opaca.png"
        Image.open(source).convert("RGB").save(rgb, dpi=(150, 150))
        source = rgb
    sizes = []
    original = Rip._threshold_ranks

    def spy(self, height, width, y0):
        sizes.append(height * width)
        return original(self, height, width, y0)

    monkeypatch.setattr(Rip, "_threshold_ranks", spy)
    _bytes(tmp_path, source, "adiada")
    assert sizes and max(sizes) == 1


def test_tela_adiada_igual_a_tela_da_tira():
    """Fallback da tabela: a tela montada sob demanda = fatia da grade alta de antes."""
    rip = Rip(Settings(label_enabled=False))
    a0, h, n_dots, o = 300, 700, 1000, 89
    tall = rip._threshold_ranks(h + engine.CHANNEL_SCREEN_SPAN, n_dots, a0)
    for name in "CMYK":
        shift = engine.CHANNEL_SCREEN_ROWS[name]
        expected = tall[o + shift:][:h - 2 * o]
        got = rip._threshold_ranks(h - 2 * o, n_dots, a0 + o + shift)
        np.testing.assert_array_equal(got, expected)


def test_bordas_com_tela_fora_de_256_igual_ao_caminho_direto(tmp_path, monkeypatch):
    """Índice uint16 só vale na tela 256 × 256; outra tela usa o módulo por pixel."""
    source = _art_bordas(tmp_path)
    rng = np.random.default_rng(3)
    ranks = rng.permutation(65536)[:96 * 160].reshape(96, 160)
    noise = ((ranks + .5) / 65536).astype(np.float64)
    noise.setflags(write=False)
    settings = dict(label_enabled=False, dpi_x=360, dpi_y=720, auto_rotate=False)

    def run(name, direct):
        rip = Rip(Settings(**settings))
        rip.noise = rip._opaque_noise = noise
        if direct:
            monkeypatch.setattr(Rip, "_threshold_ranks", lambda self, *a: None)
        out = rip.process(str(source), str(tmp_path / f"{name}.PRT"), width_cm=20)["output_path"]
        monkeypatch.undo()
        assert isinstance(rip._opaque_ranks, np.ndarray) is (not direct)
        with open(out, "rb") as f:
            return f.read()

    assert run("tabela", False) == run("direto", True)


@pytest.mark.parametrize("opaque", [False, True])
def test_niveis_escritos_direto_no_plano_da_tira(tmp_path, monkeypatch, opaque):
    """Caminho por tabela: os níveis de cor são vistas do plano final (sem cópia do núcleo)."""
    import threading
    source = _art_bordas(tmp_path)
    if opaque:
        rgb = tmp_path / "opaca.png"
        Image.open(source).convert("RGB").save(rgb, dpi=(150, 150))
        source = rgb
    produced, checked = {}, []      # tiras renderizadas em paralelo: uma entrada por thread
    original_levels, original_rows = Rip._opaque_color_levels, Rip._render_rows
    original_sparse = Rip._sparse_color_levels

    def levels_spy(self, rgb, ranks, alpha=None):
        result = original_levels(self, rgb, ranks, alpha)
        produced[threading.get_ident()] = result
        return result

    def sparse_spy(self, rgb, ranks, alpha):
        # A cor por blocos chama _opaque_color_levels em buffers compactos; o que
        # chega ao plano da tira é o retorno daqui (registrado por último).
        result = original_sparse(self, rgb, ranks, alpha)
        produced[threading.get_ident()] = result
        return result

    def rows_spy(self, *args):
        produced.pop(threading.get_ident(), None)
        planes = original_rows(self, *args)
        levels = produced.pop(threading.get_ident(), None)
        if levels is not None:
            names = {"C": 0, "M": 1, "Y": 2, "K": 3}
            for plane, name in zip(planes, self.s.channel_order):
                level = levels[names[name]]
                assert level.base is plane or level is plane
                checked.append(level.shape[0] < plane.shape[0])
        return planes

    monkeypatch.setattr(Rip, "_opaque_color_levels", levels_spy)
    monkeypatch.setattr(Rip, "_sparse_color_levels", sparse_spy)
    monkeypatch.setattr(Rip, "_render_rows", rows_spy)
    _bytes(tmp_path, source, "direto-no-plano")
    assert checked and any(checked)       # inclui tiras com halo
