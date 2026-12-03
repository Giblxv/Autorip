"""Padrões medidos no PRT do FlexiPrint: recuo, branco proporcional ao alfa, alfa antes da curva."""
import json

import numpy as np
import pytest
from PIL import Image

from autorip import engine
from autorip.config import Settings
from autorip.prt import read_header, read_rows


def test_padroes():
    s = Settings()
    assert s.white_choke_mm == 0.30 and s.white_alpha_threshold == 0.02 and s.white_density == 1.0
    assert s.legacy_edges is False and s.defaults_version == 2


def _save(tmp_path, data):
    path = tmp_path / "autorip.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def test_config_antiga_no_padrao_antigo_migra(tmp_path):
    s = Settings.load(_save(tmp_path, {"white_choke_mm": 0.1, "white_density": 0.7}))
    assert s.white_choke_mm == 0.30 and s.white_density == 0.7 and s.defaults_version == 2


@pytest.mark.parametrize("data", [{"white_choke_mm": 0.15},
                                  {"white_choke_mm": 0.1, "defaults_version": 2},
                                  {"white_choke_mm": 0.0}])
def test_valor_do_usuario_e_config_nova_mantidos(tmp_path, data):
    assert Settings.load(_save(tmp_path, data)).white_choke_mm == data["white_choke_mm"]


def test_salvar_e_carregar_nao_migra_de_novo(tmp_path):
    path = str(tmp_path / "autorip.json")
    s = Settings(white_choke_mm=0.1)
    s.save(path)
    assert Settings.load(path).white_choke_mm == 0.1


@pytest.mark.parametrize("value", [0, -1, "2", 2.0, True])
def test_defaults_version_invalido(value):
    with pytest.raises(ValueError):
        Settings(defaults_version=value).validate()


def _alpha_ramp(tmp_path):
    a = np.repeat(np.linspace(0, 255, 400).round().astype(np.uint8)[None], 120, 0)
    rgba = np.zeros((120, 400, 4), np.uint8)
    rgba[..., :3] = (235, 110, 40)
    rgba[..., 3] = a
    path = tmp_path / "rampa.png"
    Image.fromarray(rgba, "RGBA").save(path, dpi=(150, 150))
    return path


def _profile(tmp_path, source, name, **kw):
    settings = Settings(label_enabled=False, dpi_x=360, dpi_y=720, mirror=False, **kw)
    out = engine.Rip(settings).process(str(source), str(tmp_path / f"{name}.PRT"), width_cm=6)["output_path"]
    planes = read_rows(out, 0, read_header(out)["n_rows"])
    vol = lambda p: ((p == 1) * 0.4 + (p == 3) * 1.0)
    rows = slice(planes[4].shape[0] // 3, 2 * planes[4].shape[0] // 3)
    cols = np.array_split(np.arange(planes[4].shape[1]), 10)
    return [[vol(p[rows])[:, c].mean() for c in cols] for p in planes[:5]]


@pytest.mark.parametrize("fast", [False, True])
def test_branco_proporcional_ao_alfa(tmp_path, fast):
    white = _profile(tmp_path, _alpha_ramp(tmp_path), f"w{fast}", experimental_fast_rip=fast)[4]
    alpha = (np.arange(10) + 0.5) / 10
    np.testing.assert_allclose(white[1:-1], alpha[1:-1], atol=0.04)


@pytest.mark.parametrize("fast", [False, True])
def test_alfa_antes_da_curva_reduz_tinta_nos_tons_medios(tmp_path, fast):
    source = _alpha_ramp(tmp_path)
    new = _profile(tmp_path, source, f"n{fast}", experimental_fast_rip=fast)
    old = _profile(tmp_path, source, f"o{fast}", experimental_fast_rip=fast, legacy_edges=True)
    y_new, y_old = new[3], old[3]          # plano 3 = Y na ordem padrão K, C, M, Y
    assert y_new[4] < 0.75 * y_old[4]      # meio da rampa: menos tinta, como o FlexiPrint
    assert abs(y_new[-1] - y_old[-1]) < 0.06   # opaco: igual


def test_legacy_edges_reproduz_branco_anterior(tmp_path):
    white = _profile(tmp_path, _alpha_ramp(tmp_path), "leg", legacy_edges=True)[4]
    alpha = (np.arange(10) + 0.5) / 10
    expected = np.where(alpha >= 0.9, 1.0, 0.5 * alpha / 0.9)
    np.testing.assert_allclose(white[1:-1], expected[1:-1], atol=0.05)
