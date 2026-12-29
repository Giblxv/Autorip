"""Prévia lida do PRT, limpeza dos impressos, conta por cliente e arte tirada da entrada."""
import io
import os
import time

import numpy as np
from PIL import Image, ImageDraw
import pytest

from autorip import prt_preview, report, server
from tests.test_server import panel, request                     # noqa: F401

@pytest.fixture
def idle_app(app_home):
    class IdleApp(server.App):
        def _worker(self):
            pass

        def _watch(self):
            pass

    return IdleApp()


def make_prt(app, name="logo.PRT", mode="dtf", draw=None, size=(600, 300)):
    app.s.print_mode, app.s.auto_rotate, app.s.label_enabled = mode, False, False
    app.s.mirror = mode == "dtf"
    app.s.margin_top_in = app.s.margin_bottom_in = .5
    source = os.path.join(app.home, "fonte.png")
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    (draw or (lambda d: d.rectangle((0, 0, 199, 299), fill=(0, 174, 239, 255))))(ImageDraw.Draw(image))
    image.save(source, dpi=(300, 300))
    target = os.path.join(app.s.output_folder, name)
    app.rip.process(source, target)
    return target


def picture(app, name="logo.PRT", layer="tudo"):
    render, options = app.prt_preview(name, layer)
    return np.asarray(Image.open(io.BytesIO(render(*options))).convert("RGBA")).astype(int)


def test_previa_mostra_lado_cor_e_tamanho_do_prt(idle_app):
    make_prt(idle_app)                                                       # 5,08 × 2,54 cm + 2,54 de margens
    seen = picture(idle_app)
    height, width = seen.shape[:2]
    assert width / height == pytest.approx(5.08 / 5.08, rel=.02)
    middle = seen[height // 2]
    right, left = middle[-width // 6], middle[width // 6]                    # DTF vai espelhado: a faixa sai à direita
    assert right[3] > 200 and left[3] == 0
    assert right[0] < 90 and right[2] > 180                                  # ciano: pouco vermelho, muito azul
    assert seen[5, -width // 6][3] == 0                                      # margem vazia
    white = picture(idle_app, layer="branco")
    assert (white[height // 2, -width // 6][:3] == 255).all() and white[height // 2, -width // 6][3] > 200
    assert picture(idle_app, layer="verniz")[:, :, 3].max() == 0             # DTF não tem verniz


def test_previa_uv_tem_verniz_e_nao_espelha(idle_app):
    make_prt(idle_app, mode="dtf_uv")
    varnish = picture(idle_app, layer="verniz")
    height, width = varnish.shape[:2]
    assert varnish[height // 2, width // 6][3] > 200 and varnish[height // 2, -width // 6][3] == 0


def test_previa_segue_o_arquivo_e_recusa_o_que_nao_e_prt(idle_app):
    path = make_prt(idle_app)
    first = picture(idle_app)
    make_prt(idle_app, name="outra.PRT", draw=lambda d: d.rectangle((400, 0, 599, 299), fill=(0, 0, 0, 255)))
    os.replace(os.path.join(idle_app.s.output_folder, "outra.PRT"), path)    # mesmo nome, arte nova
    assert not np.array_equal(first, picture(idle_app))
    with pytest.raises(ValueError):
        picture(idle_app, layer="x")
    with pytest.raises(FileNotFoundError):
        idle_app.prt_preview("../autorip.json", "tudo")
    with open(path, "r+b") as target:
        target.truncate(os.path.getsize(path) - 10)
    with pytest.raises(ValueError):
        picture(idle_app)


def test_previa_de_folha_comprida_cabe_na_tela(tmp_path):
    from autorip.prt import PrtWriter
    path = str(tmp_path / "longa.PRT")
    writer = PrtWriter(path, 720, 2400, 40000, 1000)
    block = [np.full((500, 1000), 3 if channel in (0, 4) else 0, np.uint8) for channel in range(12)]
    for _ in range(80):
        writer.write_block(block)
    writer.close()
    cover, header = prt_preview.coverage(path)
    assert header["n_rows"] == 40000 and cover.shape[0] <= 2400 and cover.shape[1] <= 900
    assert cover[:, :-1, 0].min() == 1 and cover[:, :, 1].max() == 0


def _printed(app, name, days, size=1000):
    path = os.path.join(app.s.printed_folder, name)
    with open(path, "wb") as target:
        target.write(b"x" * size)
    moment = time.time() - days * 86400
    os.utime(path, (moment, moment))
    return path


def test_apagar_impressos_antigos_so_quando_pedido_e_so_os_antigos(idle_app):
    app = idle_app
    old, new = _printed(app, "velho.PRT", 10), _printed(app, "novo.PRT", 2, 500)
    other = _printed(app, "nota.txt", 90)
    assert app.printed_storage(7) == {"count": 2, "bytes": 1500, "old_count": 1, "old_bytes": 1000, "days": 7}
    for bad in (0, -1, "7", None, True, 7.5):
        with pytest.raises(ValueError):
            app.clean_old_printed(bad)
    assert os.path.exists(old)
    assert app.clean_old_printed(7) == {"removed": 1, "freed": 1000}
    assert not os.path.exists(old) and os.path.exists(new) and os.path.exists(other)


def test_conta_por_cliente_junta_folha_e_artes_soltas(tmp_path):
    home, now = str(tmp_path), time.mktime(time.strptime("2026-12-08 10:00", "%Y-%m-%d %H:%M"))
    for name, note, cm in (("a.PRT", "Ana", 100), ("folha.PRT", "Ana · Folha com 8 peça(s) de 2 arte(s)", 50),
                           ("b.PRT", "ana", 50), ("solta.PRT", "", 10), ("f2.PRT", "Folha com 3 peça(s) de 1 arte(s)", 10)):
        report.record(home, "Impresso", name, name, 50, cm, now=now, note=note)
    lines = report.customers_csv(home, "2026-12", 10, 60).lstrip("\ufeff").splitlines()
    assert lines[0].startswith("Cliente ou observação;Artes;Impressões")
    assert lines[1:] == ["Ana;3;3;2,00;1,00;10,00;120,00", "(sem observação);2;2;0,20;0,10;1,00;12,00"]


def test_tirar_da_entrada_guarda_nos_concluidos(idle_app):
    app = idle_app
    Image.new("RGB", (9, 9)).save(os.path.join(app.s.hot_folder, "errada.png"))
    assert app.remove_hot_file("errada.png") == {"name": "errada.png"}
    assert os.path.exists(os.path.join(app.s.done_folder, "errada.png")) and not app.jobs
    for bad in ("errada.png", "../autorip.json", "nota.txt"):
        with pytest.raises(FileNotFoundError):
            app.remove_hot_file(bad)
    with pytest.raises(ValueError):
        app.remove_hot_file(None)


def test_rotas_novas_pedem_login(panel):                   # noqa: F811
    for path in ("/api/prints/preview?name=a.PRT", "/api/prints/storage?days=7", "/api/report?by=cliente"):
        assert request(panel, path)[0] == 401
    for path in ("/api/prints/clean", "/api/hot-files/remove", "/api/proof", "/api/film-roll", "/api/hot-files/bring",
                 "/api/layout/fill", "/api/first-steps/hide"):
        assert (path, request(panel, path, "POST", b"{}", {"Content-Type": "application/json"})[0]) == (path, 401)
