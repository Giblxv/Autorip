"""Rolo de filme, arte de prova, primeiros passos, encher a folha, bordas vazias, pasta do pedido e valor a cobrar."""
import json
import os

from PIL import Image, ImageDraw
import pytest

from autorip import proof_art, report, server
from autorip.film_roll import ROLL_FILE, FilmRoll
from autorip.first_steps import FirstSteps


@pytest.fixture
def idle_app(app_home):
    class IdleApp(server.App):
        def _worker(self):
            pass

        def _watch(self):
            pass

    return IdleApp()


def art(path, size=(600, 300), box=None, dpi=300):
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(image).rectangle(box or (0, 0, size[0] - 1, size[1] - 1), fill=(200, 40, 30, 255))
    image.save(path, dpi=(dpi, dpi))


# --- rolo ------------------------------------------------------------------

def test_rolo_desconta_cada_impressao_e_sobrevive_a_reabertura(tmp_path):
    roll = FilmRoll(str(tmp_path))
    assert roll.status() is None and roll.use(100) is None      # sem rolo informado, nada acontece
    roll.set_left(10)
    assert roll.use(250) == (10.0, 7.5)
    assert FilmRoll(str(tmp_path)).status()["left_m"] == 7.5
    assert roll.use(99_999) == (7.5, 0.0)                       # nunca fica negativo
    for bad in (0, -3, 5001, True, "10", float("nan"), float("inf")):
        with pytest.raises(ValueError):
            roll.set_left(bad)
    assert roll.use(None) is None and roll.use(float("nan")) is None
    roll.set_left(None)
    assert FilmRoll(str(tmp_path)).status() is None
    roll.set_left(None)                                         # parar duas vezes não é erro


@pytest.mark.parametrize("content", ["", "{", "[]", '{"length_m": 10}', '{"length_m": 10, "left_m": "x"}',
                                     '{"length_m": -1, "left_m": 3}', '{"length_m": 10, "left_m": NaN}'])
def test_arquivo_do_rolo_estragado_nao_impede_abrir(tmp_path, content):
    (tmp_path / ROLL_FILE).write_text(content, encoding="utf-8")
    assert FilmRoll(str(tmp_path)).status() is None


def test_so_impressao_confirmada_gasta_o_rolo_e_o_aviso_sai_uma_vez(idle_app):
    app = idle_app
    app.film_roll.set_left(4)
    app._report("RIP", "a.png", "a.PRT", 30, 100)
    app._report("Reimpressão", "a.PRT", "a.PRT", 30, 100)
    assert app.film_roll.status()["left_m"] == 4
    app._report("Impresso", "a.PRT", "a.PRT", 30, 150)
    app._report("Impresso (agente)", "b.PRT", "b.PRT", 30, 50)
    assert app.film_roll.status()["left_m"] == 2
    warnings = [line for line in app.log_lines if "rolo de filme está no fim" in line]
    assert len(warnings) == 1 and "restam 2,5 m." in warnings[0]


def test_disco_cheio_nao_perde_o_desconto_nem_derruba_a_baixa(idle_app, monkeypatch):
    idle_app.film_roll.set_left(10)

    def full(*_args, **_kwargs):
        raise OSError(28, "cheio")
    monkeypatch.setattr("autorip.film_roll.write_json_atomic", full)
    idle_app._report("Impresso", "a.PRT", "a.PRT", 30, 100)
    assert idle_app.film_roll.status()["left_m"] == 9


# --- prova -----------------------------------------------------------------

def test_arte_de_prova_mede_10_cm_e_vai_para_a_fila(idle_app, tmp_path):
    path = tmp_path / "prova.png"
    with open(path, "wb") as target:
        proof_art.save(target, "dtf_uv")
    with Image.open(path) as image:
        assert image.mode == "RGBA" and image.size == (1181, 1181)
        assert round(image.info["dpi"][0]) == 300
        assert image.getchannel("A").getbbox() == (0, 0, 1181, 1181)      # a régua chega às bordas
        assert image.getpixel((round(8.95 / 2.54 * 300), round(6.87 / 2.54 * 300)))[3] == 0     # furo de 8 mm
    job = idle_app.enqueue_proof()
    assert job["name"] == "arte-de-prova.png" and "Prova" in job["note"]
    source = idle_app.job_controls[job["id"]]["item"][1]
    assert idle_app._read_request(source) == (None, job["note"])          # volta sozinha depois de uma queda
    info = idle_app.rip.process(source, str(tmp_path / "prova.PRT"))
    assert info["width_cm"] == pytest.approx(10, abs=.02) and info["height_cm"] == pytest.approx(10, abs=.02)


# --- primeiros passos --------------------------------------------------------

def test_primeiros_passos_somem_na_primeira_impressao(tmp_path):
    home = str(tmp_path)
    steps = FirstSteps(home)
    assert steps.status(icc_ok=False, phone_ok=False, now=0) == dict(icc=False, rip=False, printed=False, phone=False)
    report.record(home, "RIP", "a.png", "a.PRT", 10, 10)
    assert steps.status(icc_ok=True, phone_ok=False, now=1)["rip"] is False       # consulta espaçada
    assert steps.status(icc_ok=True, phone_ok=False, now=9) == dict(icc=True, rip=True, printed=False, phone=False)
    report.record(home, "Impresso (agente)", "a.PRT", "a.PRT", 10, 10)
    assert steps.status(icc_ok=True, phone_ok=False, now=20) is None
    assert FirstSteps(home).status(icc_ok=False, phone_ok=False) is None


def test_quem_ja_usa_nao_ve_os_primeiros_passos_e_dispensar_vale_para_sempre(tmp_path):
    old = tmp_path / "antigo"
    old.mkdir()
    report.record(str(old), "Impresso", "a.PRT", "a.PRT", 10, 10)
    assert FirstSteps(str(old)).status(icc_ok=False, phone_ok=False) is None
    new = tmp_path / "novo"
    new.mkdir()
    FirstSteps(str(new)).finish()
    assert FirstSteps(str(new)).status(icc_ok=False, phone_ok=False) is None


# --- folha -------------------------------------------------------------------

def sheet(items, **options):
    return dict({"items": items, "sheet_width_cm": 58, "margin_cm": .2, "gap_cm": .2, "allow_rotation": True}, **options)


def test_encher_da_o_maior_numero_que_cabe(idle_app):
    art(os.path.join(idle_app.s.hot_folder, "logo.png"), (1181, 591))              # 10 × 5 cm
    art(os.path.join(idle_app.s.hot_folder, "nome.png"), (591, 236))               # 5 × 2 cm
    data = sheet([{"name": "logo.png", "quantity": 1, "width_cm": 10}, {"name": "nome.png", "quantity": 2, "width_cm": 5}])
    times = idle_app.fill_layout(dict(data, fill_cm=50))["times"]

    def height(count):
        items = [dict(item, quantity=item["quantity"] * count) for item in data["items"]]
        return idle_app.plan_layout(dict(data, items=items))["sheet_height_cm"]
    assert times > 20 and height(times) <= 50 < height(times + 1)
    assert idle_app.fill_layout(dict(data, fill_cm=3000)) == {"times": 100, "limit": True}
    with pytest.raises(ValueError, match=r"não cabem em 2,0 cm\.$"):
        idle_app.fill_layout(dict(data, fill_cm=2))
    for bad in (None, 0, True, "100", 3001):
        with pytest.raises(ValueError):
            idle_app.fill_layout(dict(data, fill_cm=bad))


def test_bordas_vazias_saem_da_conta_e_da_folha(idle_app):
    app = idle_app
    # 10 × 10 cm de tela, desenho de 5 × 2,5 cm no meio.
    art(os.path.join(app.s.hot_folder, "sobra.png"), (1200, 1200), (300, 300, 899, 599), dpi=304.8)
    items = [{"name": "sobra.png", "quantity": 1, "width_cm": None}]
    whole = app.plan_layout(sheet(items, allow_rotation=False))
    cut = app.plan_layout(sheet(items, allow_rotation=False, trim=True))
    assert whole["items"][0]["height_cm"] == pytest.approx(10, abs=.01)
    assert (cut["items"][0]["width_cm"], cut["items"][0]["height_cm"]) == (pytest.approx(5, abs=.01), pytest.approx(2.5, abs=.01))
    asked = app.plan_layout(sheet([dict(items[0], width_cm=20)], allow_rotation=False, trim=True))
    assert asked["items"][0]["height_cm"] == pytest.approx(10, abs=.01)           # a largura vale para o desenho
    result = app.compose_layout(sheet(items, allow_rotation=False, trim=True, note="Ana · camisetas"))
    source = app.job_controls[app.jobs[0]["id"]]["item"][1]
    with Image.open(source) as made:
        left, top, right, bottom = made.getchannel("A").getbbox()
        scale = result["dpi"] / 2.54
        assert (right - left) / scale == pytest.approx(5, abs=.02) and (bottom - top) / scale == pytest.approx(2.5, abs=.02)
    assert app.jobs[0]["note"].startswith("Ana · camisetas · Folha com 1 peça")
    assert app.last_sheet()["trim"] is True
    Image.new("RGBA", (50, 50), (0, 0, 0, 0)).save(os.path.join(app.s.hot_folder, "vazia.png"))
    with pytest.raises(ValueError, match="vazia"):
        app.plan_layout(sheet([{"name": "vazia.png", "quantity": 1}], trim=True))


def test_folha_guardada_por_versao_anterior_continua_valendo(idle_app):
    with open(os.path.join(idle_app.home, server.LAST_SHEET_FILE), "w", encoding="utf-8") as target:
        json.dump({"sheet_width_cm": 30, "margin_cm": .5, "gap_cm": .3, "allow_rotation": False}, target)
    assert idle_app.last_sheet() == {"sheet_width_cm": 30, "margin_cm": .5, "gap_cm": .3, "allow_rotation": False, "trim": True}


def test_aviso_de_borda_vazia_so_quando_gasta_filme_de_verdade():
    info = {"height_cm": 30.0}
    preview = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
    ImageDraw.Draw(preview).rectangle((0, 25, 99, 74), fill="red")
    assert server.empty_film_cm(preview, info) == pytest.approx(15)
    assert server.empty_film_cm(preview, {"height_cm": 3.0}) == 0                 # 1,5 cm não vale um aviso
    assert server.empty_film_cm(preview, dict(info, rotated=True)) == 0           # girada, a sobra fica na largura
    assert server.empty_film_cm(None, info) == 0 and server.empty_film_cm(Image.new("RGBA", (9, 9)), info) == 0
    assert any("15,0 cm de borda vazia" in text for text in server.art_warnings({}, empty_cm=15.0))


# --- pasta do pedido, valor a cobrar --------------------------------------------

def test_trazer_a_pasta_do_pedido(idle_app, monkeypatch):
    app, hot = idle_app, idle_app.s.hot_folder
    monkeypatch.setattr(server, "_stable_files", lambda paths, wait=0: [(path, None) for path in paths])
    os.makedirs(os.path.join(hot, "Pedido Ana"))
    for name in ("frente.png", "costas.png"):
        art(os.path.join(hot, "Pedido Ana", name))
    art(os.path.join(hot, "Pedido Ana - frente.png"))                             # nome já usado: não sobrescreve
    app._check_unsupported_files(now=1e9)
    assert app.hot_subfolders == ["Pedido Ana"]
    assert app.bring_hot_subfolder("Pedido Ana") == {"moved": 2, "left": 0}
    names = sorted(name for name in os.listdir(hot) if name.endswith(".png"))
    assert len(names) == 3 and "Pedido Ana - costas.png" in names
    assert not os.path.exists(os.path.join(hot, "Pedido Ana")) and app.hot_subfolders == []
    for bad in ("Pedido Ana", "..", "", None, "../fora", ".autorip_processing"):
        with pytest.raises(FileNotFoundError):
            app.bring_hot_subfolder(bad)


def test_pasta_do_pedido_com_outros_arquivos_fica_no_lugar(idle_app, monkeypatch):
    app, folder = idle_app, os.path.join(idle_app.s.hot_folder, "Loja")
    monkeypatch.setattr(server, "_stable_files", lambda paths, wait=0: [(path, None) for path in paths])
    os.makedirs(folder)
    art(os.path.join(folder, "a.png"))
    with open(os.path.join(folder, "pedido.txt"), "w") as target:
        target.write("20 camisetas")
    app._check_unsupported_files(now=1e9)
    app.bring_hot_subfolder("Loja")
    assert os.listdir(folder) == ["pedido.txt"]


def test_valor_a_cobrar_no_relatorio_por_arte(tmp_path):
    home = str(tmp_path)
    for _ in range(2):
        report.record(home, "Impresso", "logo.PRT", "logo.PRT", 56, 125, note="Ana")
    month = report.day_summary(home, __import__("time").strftime("%Y-%m-%d"))["day"][:7]
    line = report.arts_csv(home, month, 10.0, 60.0).splitlines()[1]
    assert line.split(";") == ["logo", "Ana", "2", "2,50", "1,40", "14,00", "150,00"]
    assert report.arts_csv(home, month).splitlines()[1].endswith(";;")


def test_rolo_e_fila_contam_a_margem_de_cada_prt(idle_app, tmp_path):
    app = idle_app
    source, name = str(tmp_path / "logo.png"), "logo.PRT"
    art(source, (591, 1181))                                                      # 5 × 10 cm
    app.s.auto_rotate = False
    app.s.margin_top_in = app.s.margin_bottom_in = .5
    info = app.rip.process(source, os.path.join(app.s.output_folder, name))
    app._write_output_metadata(os.path.join(app.s.output_folder, name), info)
    margins = (app.s.margin_top_in + app.s.margin_bottom_in) * 2.54
    assert margins == pytest.approx(2.54)
    item = app.list_prints()[0]
    assert item["height_cm"] == pytest.approx(10, abs=.02) and item["film_cm"] == pytest.approx(10 + margins, abs=.02)
    app.s.sale_price_per_m = 50.0
    assert app.ink_estimate(name)["sale_value"] == pytest.approx(5, abs=.02)      # cobra a arte, não a margem
    app.film_roll.set_left(1)
    app.mark_printed(name)
    assert app.film_roll.status()["left_m"] == pytest.approx(1 - (10 + margins) / 100, abs=.005)


# --- preto sem perfil ICC ------------------------------------------------------

def _inks(tmp_path, color, on, size=(300, 300), alpha=255, **options):
    from autorip import ink
    from autorip.config import Settings
    from autorip.engine import Rip
    settings = Settings(label_enabled=False, generic_black=on, output_folder=str(tmp_path), **options)
    source = tmp_path / f"cor-{on}.png"
    Image.new("RGBA", size, (*color, alpha)).save(source, dpi=(300, 300))
    target = tmp_path / f"cor-{on}-{color[0]}-{size[0]}-{alpha}.PRT"
    Rip(settings).process(str(source), str(target))
    counts = ink.cached_count(str(target))
    return {item["name"]: item["drops"] for item in
            ink.estimate(counts, ink.channel_names(settings, counts["n_channels"]))["channels"]}


@pytest.mark.parametrize("options", [{}, {"experimental_fast_rip": True}, {"legacy_edges": True}])
def test_preto_sem_perfil_usa_tinta_preta_quando_pedido(tmp_path, options):
    off, on = (_inks(tmp_path, (0, 0, 0), flag, **options) for flag in (False, True))
    assert "K" not in off and {"C", "M", "Y"} <= set(off)
    assert set(on) == {"K", "Branco"} and on["Branco"] == off["Branco"]
    light = [_inks(tmp_path, (190, 190, 190), flag, **options) for flag in (False, True)]
    assert light[0] == light[1]                                    # tom claro: nada muda, sem pontos pretos na pele
    dark = _inks(tmp_path, (40, 40, 40), True, **options)
    assert {"K", "C", "M", "Y"} <= set(dark)


def test_preto_sem_perfil_igual_nos_caminhos_rapido_e_direto(tmp_path, monkeypatch):
    from autorip.engine import Rip
    big = _inks(tmp_path, (20, 60, 30), True, size=(2400, 900), alpha=255)
    faded = _inks(tmp_path, (20, 60, 30), True, size=(2400, 900), alpha=140)
    original = Rip._to_cmyk
    monkeypatch.setattr(Rip, "_to_cmyk", lambda self, rgb: original(self, rgb))      # desliga o caminho por tabela
    direct = tmp_path / "direto"
    direct.mkdir()
    assert _inks(direct, (20, 60, 30), True, size=(2400, 900), alpha=255) == big
    assert _inks(direct, (20, 60, 30), True, size=(2400, 900), alpha=140) == faded


def test_perfil_icc_manda_no_preto(app_home):
    from autorip.config import Settings
    from autorip.engine import Rip
    rip = Rip(Settings(generic_black=True))
    assert rip._generic_black
    rip.transform = object()
    assert not rip._generic_black
