"""Giro automático: arte em pé é deitada para usar a maior largura da folha."""
import numpy as np
import pytest
from PIL import Image

from autorip import engine
from autorip.config import Settings
from autorip.prt import read_header, read_rows


@pytest.mark.parametrize("width,height,maximum,expected", [
    (15, 20, 58, True),       # exemplo: 15 x 20 vira 20 x 15
    (20, 15, 58, False),      # já deitada
    (20, 20, 58, False),      # quadrada
    (15, 70, 58, False),      # em pé, mas deitada não caberia
    (70, 40, 58, True),       # só cabe deitada
    (70, 65, 58, False),      # não cabe de nenhum jeito
    (15, 58, 58, True),       # altura exatamente no limite
    (float("nan"), 20, 58, False),
    (15, 20, 0, False),
])
def test_regra_de_giro(width, height, maximum, expected):
    assert engine.needs_rotation(width, height, maximum) is expected


def test_padrao_ligado_com_folha_de_58_cm():
    s = Settings()
    assert s.auto_rotate is True and s.max_print_width_cm == 58.0


@pytest.mark.parametrize("field,value", [("auto_rotate", 1), ("auto_rotate", "sim"),
                                         ("max_print_width_cm", 0), ("max_print_width_cm", float("inf")),
                                         ("max_print_width_cm", "58")])
def test_valores_invalidos_recusados(field, value):
    with pytest.raises(ValueError):
        Settings(**{field: value}).validate()


def _art(tmp_path, w=60, h=80, dpi=(30, 30)):
    """Arte em pé com um canto vermelho marcado (topo-esquerdo)."""
    pixels = np.zeros((h, w, 4), np.uint8)
    pixels[..., :3] = 255
    pixels[..., 3] = 255
    pixels[:h // 4, :w // 4, :3] = (255, 0, 0)
    path = tmp_path / "arte.png"
    Image.fromarray(pixels, "RGBA").save(path, dpi=dpi)
    return path


def _rip(tmp_path, name, width_cm=None, **kw):
    settings = Settings(label_enabled=False, dpi_x=72, dpi_y=72, margin_top_in=0,
                        margin_bottom_in=0, mirror=False, white_enabled=False, **kw)
    return engine.Rip(settings).process(str(_art(tmp_path)), str(tmp_path / f"{name}.PRT"), width_cm=width_cm)


@pytest.mark.parametrize("width_cm", [None, 15.0])
def test_arte_em_pe_e_deitada(tmp_path, width_cm):
    # 60 x 80 px a 30 dpi = 5,08 x 6,77 cm; com largura pedida 15 → 15 x 20 cm.
    natural = (5.08, 5.08 * 80 / 60) if width_cm is None else (15.0, 20.0)
    info = _rip(tmp_path, "girada", width_cm)
    assert info["rotated"] is True
    assert info["width_cm"] == pytest.approx(natural[1], abs=0.01)
    assert info["height_cm"] == pytest.approx(natural[0], abs=0.05)
    header = read_header(info["output_path"])
    assert header["n_dots"] > header["n_rows"]


def test_desligado_mantem_em_pe(tmp_path):
    info = _rip(tmp_path, "em-pe", 15.0, auto_rotate=False)
    assert info["rotated"] is False
    assert info["width_cm"] == pytest.approx(15.0)
    assert info["height_cm"] == pytest.approx(20.0, abs=0.05)


def test_largura_maxima_menor_impede_giro(tmp_path):
    info = _rip(tmp_path, "estreita", 15.0, max_print_width_cm=18)
    assert info["rotated"] is False


def test_giro_preserva_conteudo(tmp_path):
    """O PRT girado é o PRT em pé girado 90° no sentido horário."""
    upright = _rip(tmp_path, "a", None, auto_rotate=False)
    turned = _rip(tmp_path, "b", None)
    up = read_rows(upright["output_path"], 0, read_header(upright["output_path"])["n_rows"])
    tu = read_rows(turned["output_path"], 0, read_header(turned["output_path"])["n_rows"])
    # Canto vermelho: magenta/amarelo no topo-esquerdo em pé → topo-direito deitada.
    magenta_up, magenta_tu = up[2] > 0, tu[2] > 0
    assert magenta_up[:5, :5].all() and not magenta_up[-5:, -5:].any()
    assert magenta_tu[:5, -5:].all() and not magenta_tu[-5:, :5].any()
    assert magenta_tu.mean() == pytest.approx(magenta_up.mean(), abs=0.01)
