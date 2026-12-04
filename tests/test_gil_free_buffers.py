"""Buffers da tira sem segurar o GIL: conversão direto no array, halo zerado à parte."""
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageCms

from autorip import engine
from autorip.config import Settings
from autorip.engine import Rip, _image_array, _plane_with_zero_halo


def _rgba(h, w, seed=0):
    rng = np.random.default_rng(seed)
    return Image.fromarray(rng.integers(0, 256, (h, w, 4), dtype=np.uint8), "RGBA")


@pytest.mark.parametrize("source_mode,mode", [("RGB", "CMYK"), ("RGBa", "RGBA"), ("RGBA", "RGBA"),
                                              ("L", "L"), ("RGB", "RGBX"), ("RGBA", "RGB")])
@pytest.mark.parametrize("size", [(1, 1), (37, 5), (513, 129)])
def test_igual_ao_asarray_do_pillow(source_mode, mode, size):
    image = _rgba(size[1], size[0]).convert(source_mode)
    got = _image_array(image, mode)
    with image.convert(mode) as converted:
        expected = np.asarray(converted)
    np.testing.assert_array_equal(got, expected)
    assert got.dtype == np.uint8 and got.flags.c_contiguous and not got.flags.writeable


def test_sem_modo_usa_o_da_imagem():
    image = _rgba(9, 11).getchannel("A")
    np.testing.assert_array_equal(_image_array(image), np.asarray(image))


@pytest.mark.skipif(not hasattr(Image.new("L", (1, 1)).im, "convert_into"),
                    reason="Pillow sem convert_into: só a cópia de antes")
def test_converte_direto_na_memoria_do_array(monkeypatch):
    """Com convert_into, o raster convertido não passa por tobytes."""
    image = _rgba(64, 300).convert("RGB")
    monkeypatch.setattr(Image.Image, "tobytes", lambda *a, **k: pytest.fail("tobytes chamado"))
    raw = _image_array(image, "CMYK")
    assert raw.shape == (64, 300, 4)


def test_icc_escreve_no_array_igual_ao_apply_transform():
    srgb = ImageCms.createProfile("sRGB")
    lab = ImageCms.createProfile("LAB")
    transform = ImageCms.buildTransform(srgb, lab, "RGB", "LAB")
    image = _rgba(33, 47, 3).convert("RGB")
    with ImageCms.applyTransform(image, transform) as converted:
        expected = np.frombuffer(converted.tobytes(), np.uint8).reshape(33, 47, 3)
    # LAB não é mapeável: caminho da cópia, mesma conta.
    np.testing.assert_array_equal(_image_array(image, "LAB", transform), expected)


ICC = Path(__file__).resolve().parents[1] / "Sublinks_DTF_E602 LM720x2400 8Pass .icc"


@pytest.mark.skipif(not ICC.is_file(), reason="perfil CMYK do repositório ausente")
def test_icc_cmyk_igual_ao_apply_transform():
    rip = Rip(Settings(label_enabled=False, icc_path=str(ICC)))
    assert rip.transform is not None
    image = _rgba(41, 53, 4).convert("RGB")
    with ImageCms.applyTransform(image, rip.transform) as converted:
        expected = np.asarray(converted)
    np.testing.assert_array_equal(_image_array(image, "CMYK", rip.transform), expected)


@pytest.mark.parametrize("start,stop", [(0, 7), (3, 7), (3, 10), (0, 10), (5, 5)])
def test_plano_com_halo_zerado(monkeypatch, start, stop):
    real_empty = np.empty
    monkeypatch.setattr(engine.np, "empty", lambda shape, dtype=float: np.full(shape, 0xAB, dtype))
    plane = _plane_with_zero_halo(10, 6, start, stop)
    monkeypatch.setattr(engine.np, "empty", real_empty)
    assert plane.shape == (10, 6) and plane.dtype == np.uint8
    assert not plane[:start].any() and not plane[stop:].any()
    assert (plane[start:stop] == 0xAB).all()          # o meio fica para o chamador


def test_alfa_vem_da_passada_vertical_sem_banda_da_arte(tmp_path, monkeypatch):
    rng = np.random.default_rng(8)
    pixels = rng.integers(0, 256, (640, 200, 4), dtype=np.uint8)
    source = tmp_path / "alta.png"
    Image.fromarray(pixels, "RGBA").save(source, dpi=(150, 150))
    calls, resizes = [], []
    original, original_resize = Image.Image.getchannel, Image.Image.resize

    def spy(self, channel):
        calls.append((self.mode, channel, self.size))
        return original(self, channel)

    def spy_resize(self, size, *args, **kwargs):
        resizes.append((self.mode, self.size, size))
        return original_resize(self, size, *args, **kwargs)

    monkeypatch.setattr(Image.Image, "getchannel", spy)
    monkeypatch.setattr(Image.Image, "resize", spy_resize)
    rip = Rip(Settings(label_enabled=False, dpi_x=360, dpi_y=720, auto_rotate=False))
    rip.process(str(source), str(tmp_path / "a.PRT"), width_cm=10)
    if Rip._pillow_vertical_first():
        # Nada de banda da arte inteira (200 × 640) nem resize L a partir dela:
        # o alfa é a banda "a" de cada passada vertical (largura da arte).
        assert ("RGBa", "a", (200, 640)) not in calls
        bands = [c for c in calls if c[:2] == ("RGBa", "a") and c[2][0] == 200]
        assert bands and all(height < 640 for _, _, (_, height) in bands)
        assert not [r for r in resizes if r[0] == "L" and r[1] == (200, 640)]
        # Cada banda vertical só é ampliada na horizontal (altura preservada).
        assert all(size[1] == shape[1] for mode, shape, size in resizes
                   if mode == "L" and shape[0] == 200)
    assert "_split_alpha" not in rip.__dict__


@pytest.mark.parametrize("dtype", [np.uint8, np.int64])
@pytest.mark.parametrize("kind", ["vazio", "niveis"])
@pytest.mark.parametrize("dots", [1, 4, 37, 64])
def test_pack2_escreve_na_vista_do_bloco(dtype, kind, dots):
    from autorip.prt import pack2, plane_bytes_for
    rng = np.random.default_rng(dots)
    pb = plane_bytes_for(dots)
    levels = (np.zeros((5, dots), dtype) if kind == "vazio"
              else rng.choice(np.array([0, 1, 2, 3], dtype), (5, dots)))
    block = np.full((5, 3, pb), 0xCD, np.uint8)        # lixo onde o plano vai
    view = block[:, 1, :]
    assert pack2(levels, pb, out=view) is view
    np.testing.assert_array_equal(block[:, 1, :], pack2(levels, pb))
    assert (block[:, 0] == 0xCD).all() and (block[:, 2] == 0xCD).all()
