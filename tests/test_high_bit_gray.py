"""Cinza de 16/32 bits não pode virar branco (o Pillow satura acima de 255 ao converter)."""
import hashlib
import os

import numpy as np
import pytest
from PIL import Image

from autorip import engine
from autorip.config import Settings
from autorip.engine import Rip


def _digest(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def _rip_pair(tmp_path, save_wide, gray8, alpha=None):
    """Mesmo nome de arquivo em pastas separadas (o nome entra no pontilhado)."""
    wide_dir, narrow_dir = tmp_path / "wide", tmp_path / "narrow"
    wide_dir.mkdir(); narrow_dir.mkdir()
    save_wide(str(wide_dir / "arte.png"))
    if alpha is None:
        Image.fromarray(gray8, "L").save(narrow_dir / "arte.png", dpi=(300, 300))
    else:
        Image.fromarray(np.dstack([gray8, alpha]), "LA").save(narrow_dir / "arte.png", dpi=(300, 300))
    rip = Rip(Settings())
    a = rip.process(str(wide_dir / "arte.png"), str(wide_dir / "arte.PRT"), 5.0)["output_path"]
    b = rip.process(str(narrow_dir / "arte.png"), str(narrow_dir / "arte.PRT"), 5.0)["output_path"]
    return _digest(a), _digest(b)


@pytest.fixture
def gray8():
    return np.random.default_rng(3).integers(0, 256, (70, 90), dtype=np.uint8)


def test_png_16_bits_igual_ao_de_8(tmp_path, gray8, monkeypatch):
    monkeypatch.setattr(engine, "_HIGH_BIT_ROWS", 7)                 # força várias faixas
    wide = gray8.astype(np.uint16) * 257
    def save(path):
        Image.fromarray(wide).save(path, dpi=(300, 300))
        assert Image.open(path).mode == "I;16"
    a, b = _rip_pair(tmp_path, save, gray8)
    assert a == b


def test_reducao_arredonda():
    values = np.array([[0, 128, 129, 32767, 32768, 65407, 65535]], dtype=np.uint16)
    out = np.asarray(engine._high_bit_gray_to_8bit(Image.fromarray(values)))
    assert out.tolist() == [[0, 0, 1, 127, 128, 255, 255]]


def test_reducao_uint16_preserva_arredondamento_em_toda_a_faixa():
    values = np.arange(65536, dtype=np.uint16).reshape(256, 256)
    with Image.fromarray(values) as source:
        actual = np.asarray(engine._high_bit_gray_to_8bit(source))
    expected = ((values.astype(np.uint32) * 255 + 32767) // 65535).astype(np.uint8)
    np.testing.assert_array_equal(actual, expected)


def test_chave_de_transparencia_vira_alfa():
    values = np.array([[0, 1000, 65535]], dtype=np.uint16)
    image = Image.fromarray(values)
    image.info["transparency"] = 1000
    out = engine._high_bit_gray_to_8bit(image)
    assert out.mode == "LA" and np.asarray(out)[0, :, 1].tolist() == [255, 0, 255]
    assert "transparency" not in out.info


def test_float_de_0_a_1_e_modo_i():
    floats = Image.fromarray(np.array([[0.0, 0.5, 1.0, np.nan]], dtype=np.float32), "F")
    assert np.asarray(engine._high_bit_gray_to_8bit(floats)).tolist() == [[0, 128, 255, 0]]
    ints = Image.fromarray(np.array([[0, 65535, 32768, -5]], dtype=np.int32), "I")   # "I" com dados de 16 bits
    assert np.asarray(engine._high_bit_gray_to_8bit(ints)).tolist() == [[0, 255, 128, 0]]


def test_preserva_perfil_icc(gray8):
    from PIL import ImageCms
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("LAB")).tobytes()  # qualquer bytes de perfil
    image = Image.fromarray(gray8.astype(np.uint16) * 257)
    image.info["icc_profile"] = profile
    out = engine._high_bit_gray_to_8bit(image)
    assert out.info["icc_profile"] == profile


def test_inteiro_de_32_bits_usa_a_faixa_inteira():
    top = 2 ** 31 - 1
    ints = Image.fromarray(np.array([[0, top // 2, top, 70000]], dtype=np.int32), "I")
    out = np.asarray(engine._high_bit_gray_to_8bit(ints)).tolist()
    assert out == [[0, 127, 255, 0]]                         # 70000 é escuro numa faixa de 32 bits, não branco


def test_miniatura_de_cinza_16_bits_nao_fica_branca(tmp_path):
    from autorip import server
    path = tmp_path / "cinza.png"
    Image.fromarray(np.full((40, 60), 16384, dtype=np.uint16)).save(path)   # 25% de cinza
    thumb = server._load_thumbnail(str(path), (30, 30))
    pixel = thumb.convert("RGB").getpixel((5, 5))
    assert pixel[0] == 64 and thumb.size == (30, 20)
