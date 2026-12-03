"""Modo experimental: ICC na resolução da arte, antes da reamostragem."""
import numpy as np
import pytest
from PIL import Image

from autorip import engine
from autorip.config import Settings
from autorip.prt import read_header, read_rows


def _art(tmp_path, mode, alpha=255):
    rng = np.random.default_rng(5)
    base = rng.integers(0, 256, (24, 40, 3), dtype=np.uint8)
    pixels = np.asarray(Image.fromarray(base).resize((240, 400), Image.BICUBIC))
    if mode == "RGBA":
        a = np.zeros(pixels.shape[:2], np.uint8)
        a[40:360, 30:210] = alpha
        pixels = np.dstack([pixels, a])
    path = tmp_path / f"arte-{mode}-{alpha}.png"
    Image.fromarray(pixels, mode).save(path, dpi=(150, 150))
    return path


def _coverage(path):
    header = read_header(path)
    planes = read_rows(path, 0, header["n_rows"])
    return np.array([plane.astype(np.float64).mean() / 3 for plane in planes])


def _rip(tmp_path, source, enabled, name, **kw):
    settings = Settings(label_enabled=False, dpi_x=360, dpi_y=720, experimental_fast_rip=enabled, **kw)
    return engine.Rip(settings).process(str(source), str(tmp_path / f"{name}.PRT"), width_cm=6)["output_path"]


@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
def test_cobertura_de_tinta_proxima_do_caminho_padrao(tmp_path, mode):
    source = _art(tmp_path, mode)
    default = _coverage(_rip(tmp_path, source, False, "padrao"))
    early = _coverage(_rip(tmp_path, source, True, "antes"))
    np.testing.assert_allclose(early, default, atol=0.01)   # 1 ponto percentual por plano


@pytest.mark.parametrize("legacy", [False, True])
def test_alfa_parcial_reduz_tinta_e_transparente_nao_imprime(tmp_path, legacy):
    half = _coverage(_rip(tmp_path, _art(tmp_path, "RGBA", 128), True, "meio", legacy_edges=legacy))
    full = _coverage(_rip(tmp_path, _art(tmp_path, "RGBA", 255), True, "cheio", legacy_edges=legacy))
    empty = _coverage(_rip(tmp_path, _art(tmp_path, "RGBA", 0), True, "vazio", legacy_edges=legacy))
    color = slice(0, 4)
    assert empty[color].sum() == 0
    if legacy:   # curva antes do alfa: metade do alfa = metade da tinta
        assert 0.3 * full[color].sum() < half[color].sum() < 0.7 * full[color].sum()
    else:        # alfa antes da curva (FlexiPrint): menos tinta nos tons médios
        assert 0.05 * full[color].sum() < half[color].sum() < 0.5 * full[color].sum()


def test_espelhamento_aplicado_ao_cmyk_e_ao_alfa(tmp_path):
    source = _art(tmp_path, "RGBA")
    mirrored = _rip(tmp_path, source, True, "espelho", mirror=True)
    straight = _rip(tmp_path, source, True, "reto", mirror=False)
    rows = read_header(mirrored)["n_rows"]
    a, b = read_rows(mirrored, 0, rows), read_rows(straight, 0, rows)
    # A tela de meio-tom fica fixa: compare a densidade da tinta, não cada gota.
    from scipy import ndimage as ndi
    for left, right in zip(a, b):
        dl = ndi.uniform_filter(left.astype(np.float32), 16)
        dr = ndi.uniform_filter(right[:, ::-1].astype(np.float32), 16)
        assert np.abs(dl - dr).mean() < 0.05


def test_desligado_por_padrao_e_ignorado_com_render_substituido(tmp_path, monkeypatch):
    assert Settings().experimental_fast_rip is False
    source = _art(tmp_path, "RGB")
    used = []
    monkeypatch.setattr(engine.Rip, "_cmyk_source", lambda self, im: used.append(1) or im)
    _rip(tmp_path, source, False, "desligado")
    assert used == []
    original = engine.Rip._to_cmyk
    monkeypatch.setattr(engine.Rip, "_to_cmyk", lambda self, rgb: original(self, rgb))
    _rip(tmp_path, source, True, "substituido")
    assert used == []


def test_validacao_exige_booleano():
    with pytest.raises(ValueError):
        Settings(experimental_fast_rip="sim").validate()


def test_modo_rapido_usa_tiras_altas_na_folha_larga(monkeypatch):
    monkeypatch.setattr(engine.resources, "available_memory", lambda: 16 * 1024**3)
    default = engine._render_plan(16441, 40000, 70)
    fast = engine._render_plan(16441, 40000, 70, engine.FAST_GEOMETRY_BUDGET_BYTES)
    assert default[1] < fast[1] == engine.STRIP


def test_pouca_ram_volta_para_a_geometria_padrao(tmp_path, monkeypatch):
    seen = []
    original = engine._render_plan

    def plan(n_dots, n_rows, halo, geometry_budget=None):
        if geometry_budget == engine.FAST_GEOMETRY_BUDGET_BYTES:
            seen.append("rapido")
            raise ValueError("RAM disponível insuficiente")
        seen.append("padrao")
        return original(n_dots, n_rows, halo, geometry_budget)

    monkeypatch.setattr(engine, "_render_plan", plan)
    out = _rip(tmp_path, _art(tmp_path, "RGB"), True, "pouca-ram")
    assert seen == ["rapido", "padrao"] and read_header(out)["n_rows"] > 0
