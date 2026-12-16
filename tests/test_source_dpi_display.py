"""DPI do arquivo de origem informado no resultado, no log e no card do trabalho."""
import pytest
from PIL import Image

from autorip import engine, server
from autorip.config import Settings
from tests.test_job_queue import drain, idle_app, source  # noqa: F401


def _png(path, dpi=None, size=(40, 20)):
    image = Image.new("RGB", size, (200, 30, 30))
    options = {"dpi": dpi} if dpi else {}
    image.save(path, **options)
    return str(path)


def _settings():
    return Settings(dpi_x=360, dpi_y=720, margin_top_in=0, margin_bottom_in=0,
                    label_enabled=False, white_enabled=False)


def test_resultado_informa_dpi_lido_do_arquivo(tmp_path):
    info = engine.Rip(_settings()).process(_png(tmp_path / "a.png", (150, 150)), str(tmp_path / "a.PRT"))
    assert (info["source_dpi_x"], info["source_dpi_y"]) == pytest.approx((150, 150), abs=0.1)
    assert info["source_dpi_assumed"] is False
    # 40 px a 150 dpi = 0,677 cm: a largura segue o DPI do arquivo.
    assert abs(info["width_cm"] - 40 / 150 * 2.54) < 0.01


def test_arquivo_sem_dpi_marca_o_padrao(tmp_path):
    info = engine.Rip(_settings()).process(_png(tmp_path / "b.png"), str(tmp_path / "b.PRT"))
    assert (info["source_dpi_x"], info["source_dpi_y"]) == (300, 300)
    assert info["source_dpi_assumed"] is True


def test_dpi_invalido_tambem_usa_o_padrao(tmp_path):
    path = _png(tmp_path / "c.png")
    rip = engine.Rip(_settings())
    original = Image.open

    def corrupt(*args, **kwargs):
        image = original(*args, **kwargs)
        image.info["dpi"] = (0, float("nan"))
        return image

    try:
        engine.Image.open = corrupt
        info = rip.process(path, str(tmp_path / "c.PRT"))
    finally:
        engine.Image.open = original
    assert info["source_dpi_assumed"] is True and info["source_dpi_x"] == 300


def test_dpi_inteiro_extremo_nao_aborta_o_rip(tmp_path, monkeypatch):
    path = _png(tmp_path / "extreme.png")
    original = Image.open

    def corrupt(*args, **kwargs):
        image = original(*args, **kwargs)
        image.info["dpi"] = (10 ** 10000, 300)
        return image

    monkeypatch.setattr(engine.Image, "open", corrupt)
    info = engine.Rip(_settings()).process(path, str(tmp_path / "extreme.PRT"))

    assert info["source_dpi_assumed"] is True
    assert (info["source_dpi_x"], info["source_dpi_y"]) == (300, 300)
    assert (tmp_path / "extreme.PRT").is_file()


def test_carregador_personalizado_continua_compativel(tmp_path):
    rip = engine.Rip(_settings())
    load = rip._load_source
    rip._load_source = lambda path: load(path)
    info = rip.process(_png(tmp_path / "d.png", (200, 100)), str(tmp_path / "d.PRT"))
    assert (info["source_dpi_x"], info["source_dpi_y"]) == pytest.approx((200, 100), abs=0.1)


def test_resumo_e_log_do_dpi():
    info = {"width_cm": 30.0, "height_cm": 12.345, "source_dpi_x": 300.0, "source_dpi_y": 300.0,
            "source_dpi_assumed": False}
    assert server.job_size_summary(info) == {"width_cm": 30.0, "height_cm": 12.35, "source_dpi_x": 300.0,
                                             "source_dpi_y": 300.0, "source_dpi_assumed": False}
    assert server.source_dpi_note(info) == "  (arquivo 300 dpi)"
    info.update(source_dpi_y=150.0)
    assert server.source_dpi_note(info) == "  (arquivo 300 x 150 dpi)"
    info.update(source_dpi_y=300.0, source_dpi_assumed=True)
    assert server.source_dpi_note(info) == "  (arquivo sem DPI; usado 300 dpi)"
    assert server.source_dpi_note({"width_cm": 1, "height_cm": 1}) == ""
    assert server.job_size_summary({"width_cm": 1, "height_cm": 2}) == {"width_cm": 1.0, "height_cm": 2.0}


def test_card_do_trabalho_recebe_tamanho_e_dpi(idle_app, sample_png):  # noqa: F811
    job = idle_app.enqueue(source(idle_app, sample_png), move_to_done=False)
    drain(idle_app)
    assert job["status"] == "pronto"
    size = job["size"]
    assert size["width_cm"] > 0 and size["height_cm"] > 0
    assert size["source_dpi_x"] > 0 and isinstance(size["source_dpi_assumed"], bool)


def test_painel_exibe_dpi_do_arquivo():
    with open(server.os.path.join(server.os.path.dirname(server.__file__), "ui", "index.html"),
              encoding="utf-8") as page:
        html = page.read()
    assert "formatJobSize(j.size)" in html and "arquivo sem DPI" in html
