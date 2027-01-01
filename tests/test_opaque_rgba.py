"""PNG RGBA com o alfa todo 255: caminho opaco, mesmo PRT do RGB equivalente."""
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageCms

from autorip import engine
from autorip.config import Settings
from autorip.engine import Rip

ICC = Path(__file__).resolve().parents[1] / "Sublinks_DTF_E602 LM720x2400 8Pass .icc"


def _pair(tmp_path, size=(500, 380), icc=None, exif_orientation=None):
    rng = np.random.default_rng(21)
    h, w = size
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    rgb = np.stack([xx / w * 255, yy / h * 255, (xx * 3 + yy) % 256], -1) + rng.normal(0, 20, (h, w, 3))
    rgb = np.clip(rgb, 0, 255).astype(np.uint8)
    extra = {"dpi": (150, 150)}
    if icc is not None:
        extra["icc_profile"] = icc
    if exif_orientation is not None:
        exif = Image.Exif()
        exif[274] = exif_orientation
        extra["exif"] = exif
    opaque = tmp_path / "rgb.png"
    Image.fromarray(rgb, "RGB").save(opaque, **extra)
    with_alpha = tmp_path / "rgba.png"
    Image.fromarray(np.dstack([rgb, np.full((h, w), 255, np.uint8)]), "RGBA").save(with_alpha, **extra)
    return opaque, with_alpha


def _spy(monkeypatch):
    """Respostas da detecção de alfa cheio (True = caminho opaco)."""
    answers = []
    original = engine._fully_opaque_rgba

    def spy(image):
        answers.append(original(image))
        return answers[-1]

    monkeypatch.setattr(engine, "_fully_opaque_rgba", spy)
    return answers


def _render(tmp_path, source, settings, name, width_cm=10):
    info = Rip(settings).process(str(source), str(tmp_path / name), width_cm=width_cm)
    return (tmp_path / name).read_bytes(), info


@pytest.mark.parametrize("options", [
    dict(),
    dict(mirror=False),
    dict(white_density=.45, small_drop_ratio=.25),
    dict(white_alpha_threshold=1.0),
    dict(white_enabled=False),
    dict(white_drop_size="small", white_planes=[4, 7]),
    dict(icc_path=str(ICC)),
    dict(channel_screens=False, ink_curve="linear"),
    dict(legacy_edges=True),
    dict(experimental_fast_rip=True),
    dict(channel_order=["C", "M", "Y", "K"], ink_limit=dict(C=40, M=100, Y=0, K=77.5)),
])
def test_prt_igual_ao_da_arte_rgb(tmp_path, monkeypatch, options):
    opaque, with_alpha = _pair(tmp_path)
    settings = Settings(label_enabled=False, auto_rotate=False, dpi_x=720, dpi_y=1200, **options)
    expected, _ = _render(tmp_path, opaque, settings, "rgb.PRT")
    answers = _spy(monkeypatch)
    actual, info = _render(tmp_path, with_alpha, settings, "rgba.PRT")
    assert answers == [True]            # foi pelo caminho opaco
    assert info["has_alpha"] is True    # o arquivo continua declarado com alfa
    assert actual == expected


@pytest.mark.parametrize("width_cm", [None, 3.0, 40.0])
def test_prt_igual_em_ampliacao_reducao_e_1_para_1(tmp_path, width_cm):
    opaque, with_alpha = _pair(tmp_path, size=(64, 90))
    # 1:1 em 720 × 720: largura e altura do PRT iguais às da arte.
    settings = Settings(label_enabled=False, auto_rotate=False, dpi_x=720, dpi_y=720)
    if width_cm is None:
        width_cm = 90 / 720 * 2.54
    expected, _ = _render(tmp_path, opaque, settings, "rgb.PRT", width_cm)
    actual, _ = _render(tmp_path, with_alpha, settings, "rgba.PRT", width_cm)
    assert actual == expected


def test_prt_igual_com_perfil_embutido_e_rotacao(tmp_path):
    srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    opaque, with_alpha = _pair(tmp_path, icc=srgb, exif_orientation=6)
    settings = Settings(label_enabled=False, dpi_x=720, dpi_y=1200)
    expected, _ = _render(tmp_path, opaque, settings, "rgb.PRT", width_cm=60)   # gira (> 58 cm)
    actual, _ = _render(tmp_path, with_alpha, settings, "rgba.PRT", width_cm=60)
    assert actual == expected


@pytest.mark.parametrize("alpha_value", [0, 254])
def test_um_pixel_transparente_mantem_o_caminho_rgba(tmp_path, monkeypatch, alpha_value):
    rng = np.random.default_rng(4)
    pixels = rng.integers(0, 256, (80, 60, 4), dtype=np.uint8)
    pixels[..., 3] = 255
    pixels[40, 30, 3] = alpha_value
    source = tmp_path / "quase.png"
    Image.fromarray(pixels, "RGBA").save(source, dpi=(150, 150))
    answers = _spy(monkeypatch)
    Rip(Settings(label_enabled=False)).process(str(source), str(tmp_path / "q.PRT"), width_cm=5)
    assert answers == [False]


def test_conversor_substituido_continua_recebendo_rgba(tmp_path):
    _, with_alpha = _pair(tmp_path, size=(40, 30))
    seen = []

    class Custom(Rip):
        def _source_rgba(self, source, *, in_place=False):
            seen.append(source.mode)
            return super()._source_rgba(source, in_place=in_place)

    Custom(Settings(label_enabled=False)).process(str(with_alpha), str(tmp_path / "c.PRT"), width_cm=4)
    assert seen == ["RGBA"]


@pytest.mark.parametrize("y,x", [(0, 0), (0, 33), (79, 59), (40, 0), (12, 59), (40, 30)])
def test_deteccao_do_alfa_cheio(y, x):
    from autorip.engine import _fully_opaque_rgba
    pixels = np.full((80, 60, 4), 255, np.uint8)
    with Image.fromarray(pixels, "RGBA") as full:
        assert _fully_opaque_rgba(full)
    pixels[y, x, 3] = 254                         # bordas e miolo
    with Image.fromarray(pixels, "RGBA") as almost:
        assert not _fully_opaque_rgba(almost)
    with Image.fromarray(pixels[..., :3], "RGB") as rgb:
        assert not _fully_opaque_rgba(rgb)
    assert not _fully_opaque_rgba(None)


def test_deteccao_opaca_fecha_canal_temporario_e_rejeita_borda_sem_extrair(monkeypatch):
    from autorip.engine import _fully_opaque_rgba

    original = Image.Image.getchannel
    original_close = Image.Image.close
    channels = []
    closed_channels = []

    def track_channel(image, channel):
        band = original(image, channel)
        channels.append(band)
        return band

    def track_close(image):
        if any(image is band for band in channels):
            closed_channels.append(image)
        return original_close(image)

    monkeypatch.setattr(Image.Image, "getchannel", track_channel)
    monkeypatch.setattr(Image.Image, "close", track_close)
    pixels = np.full((8, 9, 4), 255, np.uint8)
    pixels[0, 0, 3] = 254
    with Image.fromarray(pixels, "RGBA") as transparent_edge:
        assert not _fully_opaque_rgba(transparent_edge)
    assert channels == []

    pixels[0, 0, 3] = 255
    with Image.fromarray(pixels, "RGBA") as opaque:
        assert _fully_opaque_rgba(opaque)
    assert len(channels) == 1
    assert closed_channels == channels


def _modes(tmp_path):
    rng = np.random.default_rng(8)
    base = Image.fromarray(rng.integers(0, 256, (300, 240, 3), dtype=np.uint8), "RGB")
    gray = base.convert("L")
    palette = base.quantize(200)               # índices 0..199
    return {
        "P": (palette, {}, palette.convert("RGB")),
        "P_chave_sem_uso": (palette, {"transparency": 255}, palette.convert("RGB")),
        "L": (gray, {}, gray.convert("RGB")),
        "LA": (gray.convert("LA"), {}, gray.convert("RGB")),
        "RGB_chave_sem_uso": (base, {"transparency": (1, 2, 3)}, base),
    }


@pytest.mark.parametrize("mode", ["P", "P_chave_sem_uso", "L", "LA", "RGB_chave_sem_uso"])
@pytest.mark.parametrize("options", [dict(), dict(white_density=.5, mirror=False)])
def test_outros_modos_sem_transparencia(tmp_path, monkeypatch, mode, options):
    image, extra, reference = _modes(tmp_path)[mode]
    if mode == "RGB_chave_sem_uso":
        pixels = np.asarray(image).copy()
        pixels[(pixels == (1, 2, 3)).all(-1)] = (1, 2, 4)        # a cor da chave não aparece
        image = reference = Image.fromarray(pixels, "RGB")
    source = tmp_path / f"{mode}.png"
    image.save(source, dpi=(150, 150), **extra)
    rgb = tmp_path / "rgb.png"
    reference.save(rgb, dpi=(150, 150))
    settings = Settings(label_enabled=False, auto_rotate=False, dpi_x=720, dpi_y=1200, **options)
    expected, _ = _render(tmp_path, rgb, settings, "rgb.PRT")
    answers = _spy(monkeypatch)
    actual, info = _render(tmp_path, source, settings, "modo.PRT")
    assert answers == [True]
    assert actual == expected


def test_paleta_com_transparencia_usada_mantem_o_caminho_rgba(tmp_path, monkeypatch):
    rng = np.random.default_rng(2)
    palette = Image.fromarray(rng.integers(0, 256, (90, 70, 3), dtype=np.uint8), "RGB").quantize(64)
    pixels = np.asarray(palette).copy()
    pixels[10:20, 10:20] = 7
    source = tmp_path / "p.png"
    with Image.fromarray(pixels, "P") as keyed:
        keyed.putpalette(palette.getpalette())
        keyed.save(source, transparency=7, dpi=(150, 150))
    answers = _spy(monkeypatch)
    Rip(Settings(label_enabled=False)).process(str(source), str(tmp_path / "p.PRT"), width_cm=5)
    assert answers == [False]
