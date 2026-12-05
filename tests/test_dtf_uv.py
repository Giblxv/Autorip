"""DTF UV: o verniz é uma cópia da camada de branco no plano ``varnish_plane``."""
import json

import numpy as np
import pytest
from PIL import Image

from autorip import prt
from autorip.config import PRINT_MODES, Settings
from autorip.engine import Rip


def _art(path, alpha=True):
    rng = np.random.default_rng(3)
    h, w = 260, 200
    rgb = rng.integers(0, 256, (h, w, 3), dtype=np.uint8)
    if alpha:
        yy, xx = np.mgrid[0:h, 0:w]
        a = np.where(np.hypot(yy - h / 2, xx - w / 2) < 80, 255, 0).astype(np.uint8)
        a[(np.hypot(yy - h / 2, xx - w / 2) >= 80) & (np.hypot(yy - h / 2, xx - w / 2) < 90)] = 120
        Image.fromarray(np.dstack([rgb, a]), "RGBA").save(path, dpi=(150, 150))
    else:
        Image.fromarray(rgb, "RGB").save(path, dpi=(150, 150))
    return path


def _planes(tmp_path, source, name, **options):
    settings = Settings(label_enabled=False, auto_rotate=False, dpi_x=720, dpi_y=1200, **options)
    info = Rip(settings).process(str(source), str(tmp_path / name), width_cm=6)
    header = prt.read_header(info["output_path"])
    return prt.read_rows(info["output_path"], 0, header["n_rows"])


@pytest.mark.parametrize("alpha", [True, False])
@pytest.mark.parametrize("options", [
    dict(),
    dict(mirror=False),
    dict(white_density=.6, white_drop_size="medium"),
    dict(white_planes=[4, 6], varnish_plane=9),
    dict(white_choke_mm=0.0, white_fill_holes_mm=0.0),
])
def test_verniz_igual_ao_branco_e_resto_igual_ao_dtf(tmp_path, alpha, options):
    source = _art(tmp_path / "arte.png", alpha)
    dtf = _planes(tmp_path, source, "dtf.PRT", **options)
    uv = _planes(tmp_path, source, "uv.PRT", print_mode="dtf_uv", **options)
    varnish = options.get("varnish_plane", 5)
    white = options.get("white_planes", [4])
    assert uv[varnish].any()
    np.testing.assert_array_equal(uv[varnish], uv[white[0]])
    for index in range(12):
        if index != varnish:
            np.testing.assert_array_equal(uv[index], dtf[index])
    assert not dtf[varnish].any()


def test_padroes_continuam_dtf():
    s = Settings()
    assert s.print_mode == "dtf" and s.varnish_plane == 5 and s.mirror is True
    assert PRINT_MODES == ("dtf", "dtf_uv")


@pytest.mark.parametrize("changes,message", [
    (dict(print_mode="uv"), "print_mode"),
    (dict(print_mode=None), "print_mode"),
    (dict(varnish_plane=3), "varnish_plane"),
    (dict(varnish_plane=12), "varnish_plane"),
    (dict(varnish_plane=5.0), "varnish_plane"),
    (dict(varnish_plane=True), "varnish_plane"),
    (dict(print_mode="dtf_uv", white_enabled=False), "ative o branco"),
    (dict(print_mode="dtf_uv", varnish_plane=4), "diferente dos canais de branco"),
    (dict(print_mode="dtf_uv", white_planes=[4, 7], varnish_plane=7), "diferente dos canais de branco"),
])
def test_validacao(changes, message):
    with pytest.raises(ValueError, match=message):
        Settings(**changes).validate()


def test_dtf_aceita_verniz_no_canal_do_branco_sem_usar():
    Settings(print_mode="dtf", varnish_plane=4).validate()      # só vale no DTF UV


def test_configuracao_antiga_carrega_como_dtf(tmp_path):
    path = tmp_path / "autorip.json"
    data = {k: v for k, v in Settings().__dict__.items() if k not in ("print_mode", "varnish_plane")}
    path.write_text(json.dumps(data), encoding="utf-8")
    loaded = Settings.load(str(path))
    assert loaded.print_mode == "dtf" and loaded.varnish_plane == 5


def test_configuracao_dtf_uv_salva_e_carrega(tmp_path):
    path = tmp_path / "autorip.json"
    s = Settings(print_mode="dtf_uv", varnish_plane=8, mirror=False)
    s.validate()
    s.save(str(path))
    loaded = Settings.load(str(path))
    assert (loaded.print_mode, loaded.varnish_plane, loaded.mirror) == ("dtf_uv", 8, False)


def test_painel_tem_o_tipo_de_impressao_e_o_canal_do_verniz():
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "autorip" / "ui" / "index.html").read_text(encoding="utf-8")
    assert '["print_mode","Tipo de impressão","s"' in html
    assert '["varnish_plane","Canal do verniz' in html
    assert 'k==="print_mode"' in html
