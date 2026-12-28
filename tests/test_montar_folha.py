"""Montar folha: as artes do planejamento viram uma folha só, no lugar, tamanho e cor certos."""
import os

import numpy as np
from PIL import Image
import pytest

from autorip import server
from autorip.layout import LayoutItem, sheet_height
from autorip.nesting import check_layout, nest_layout
from autorip.sheet_compose import MIN_DPI, sheet_dpi

COLORS = {"a": (230, 20, 40), "b": (20, 200, 60), "c": (30, 60, 220)}


@pytest.fixture
def idle_app(app_home):
    class IdleApp(server.App):
        def _worker(self):
            pass

        def _watch(self):
            pass

    return IdleApp()


def put(app, name, size, dpi=300, mode="RGBA"):
    """Retângulo da cor da arte com um canto marcado, para conferir o giro."""
    color = COLORS[name[0]]
    image = Image.new(mode, size, color + ((255,) if mode == "RGBA" else ()))
    image.paste((255, 255, 255) + ((255,) if mode == "RGBA" else ()), (0, 0, size[0] // 4, size[1] // 4))
    image.save(os.path.join(app.s.hot_folder, name), dpi=(dpi, dpi))


def order(items, **extra):
    return {"items": [dict(name=name, quantity=quantity, width_cm=width) for name, quantity, width in items],
            "sheet_width_cm": 30, "margin_cm": .2, "gap_cm": .2, "allow_rotation": False, **extra}


def test_folha_tem_cada_peca_no_lugar_e_no_tamanho(idle_app):
    app = idle_app
    put(app, "a.png", (1181, 591))          # 10 × 5 cm
    put(app, "b.jpg", (591, 591), mode="RGB")
    data = order([("a.png", 3, None), ("b.jpg", 2, "4")])
    plan = app.plan_layout(data)
    result = app.compose_layout(data)
    job = app.jobs[0]
    assert result["pieces"] == 5 and result["dpi"] == 375 and job["note"] == "Folha com 5 peça(s) de 2 arte(s)"
    _, path, width, move = app.job_controls[job["id"]]["item"]
    assert width == 30 and move is True and job["name"].startswith("folha-")
    with Image.open(path) as opened:
        sheet = np.asarray(opened.convert("RGBA")).astype(int)
        assert opened.info["dpi"][0] == pytest.approx(375, abs=.1)
    scale = 375 / 2.54
    assert sheet.shape[1] == round(30 * scale) and sheet.shape[0] == round(plan["sheet_height_cm"] * scale)
    covered = 0
    for item in plan["items"]:
        x, y = item["x_cm"] * scale, item["y_cm"] * scale
        w, h = item["width_cm"] * scale, item["height_cm"] * scale
        center = sheet[int(y + h * .6), int(x + w * .6)]
        assert np.abs(center[:3] - COLORS[item["name"][0]]).max() < 6 and center[3] == 255
        corner = sheet[int(y + h * .1), int(x + w * .1)]
        assert corner[:3].min() > 245, "o canto marcado tem de continuar em cima à esquerda"
        covered += w * h
    assert (sheet[..., 3] > 127).sum() == pytest.approx(covered, rel=.01), "sobrou ou faltou tinta fora das peças"
    assert sorted(name for name in os.listdir(app.s.hot_folder) if not name.startswith(".")) == ["a.png", "b.jpg"]


def test_peca_girada_gira_a_imagem(idle_app):
    app = idle_app
    put(app, "a.png", (2362, 1181))         # 20 × 10 cm em folha de 21: três cabem deitadas uma ao lado da outra
    data = order([("a.png", 2, None)], sheet_width_cm=21, allow_rotation=True)
    plan = app.plan_layout(data)
    assert {item["rotation"] % 180 for item in plan["items"]} == {90} and plan["sheet_height_cm"] < 20.5
    app.compose_layout(data)
    path = app.job_controls[app.jobs[0]["id"]]["item"][1]
    with Image.open(path) as opened:
        sheet = np.asarray(opened.convert("RGBA")).astype(int)
    scale = sheet.shape[1] / 21
    for item in plan["items"]:
        x, y = item["x_cm"] * scale, item["y_cm"] * scale
        # Giro horário: o canto de cima à esquerda vai para cima à direita (10 cm de largura).
        assert sheet[int(y + scale), int(x + 9 * scale)][:3].min() > 245
        assert np.abs(sheet[int(y + scale), int(x + scale)][:3] - COLORS["a"]).max() < 6


def test_tirar_da_pasta_so_depois_da_folha_pronta(idle_app, monkeypatch):
    app = idle_app
    put(app, "a.png", (300, 300))
    monkeypatch.setattr(server, "save_sheet", lambda *a: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    with pytest.raises(OSError):
        app.compose_layout(order([("a.png", 1, None)], archive=True))
    assert os.path.exists(os.path.join(app.s.hot_folder, "a.png")) and not app.jobs
    assert not os.listdir(os.path.join(app.s.hot_folder, ".autorip_processing"))
    monkeypatch.undo()
    assert app.compose_layout(order([("a.png", 1, None)], archive=True))["left"] == []
    assert os.path.exists(os.path.join(app.s.done_folder, "a.png"))
    assert not os.path.exists(os.path.join(app.s.hot_folder, "a.png"))


def test_folha_passa_pelo_rip_sem_girar(app):
    put(app, "a.png", (591, 1181))          # 5 × 10 cm: sozinha, a folha em pé seria deitada
    app.s.auto_rotate = True
    app.compose_layout(order([("a.png", 1, None)], sheet_width_cm=8))
    job = app.jobs[0]
    import time
    limit = time.monotonic() + 30
    while job["status"] not in ("pronto", "erro") and time.monotonic() < limit:
        time.sleep(.05)
    assert job["status"] == "pronto", job
    assert job["size"]["width_cm"] == pytest.approx(8, abs=.02) and job["size"]["height_cm"] == pytest.approx(10.4, abs=.03)
    assert "rotated" not in job["size"] and "warnings" not in job


@pytest.mark.parametrize("change,message", [({"archive": "sim"}, "sim ou não"), ({"items": []}, "1 a 300"), ({"sheet_width_cm": 90}, "limites|máximo|largura|Largura")])
def test_pedido_errado_nao_monta(idle_app, change, message):
    put(idle_app, "a.png", (300, 300))
    with pytest.raises(ValueError, match=message):
        idle_app.compose_layout({**order([("a.png", 1, None)]), **change})
    assert not idle_app.jobs


def test_folha_comprida_demais_explica_o_limite():
    item = LayoutItem("0:0", "a", "", 3000, 3000, 58, 58)
    assert sheet_dpi([item], 58, 100) == MIN_DPI
    sharp = LayoutItem("0:0", "a", "", 9000, 9000, 20, 20)
    assert sheet_dpi([sharp], 58, 40) == 600
    assert 300 < sheet_dpi([sharp], 58, 200) < 600
    with pytest.raises(ValueError, match=r"30,0 m, e o máximo por folha é 10,\d m"):
        sheet_dpi([sharp], 58, 3000)


def test_copias_iguais_giram_juntas_quando_gasta_menos_filme():
    items = [LayoutItem(str(i), "a", "", 100, 100, 18.2, 12.5) for i in range(5)]
    packed = nest_layout(items, 30, .2, .2, True)
    assert sheet_height(packed, .2, .2) == pytest.approx(55.4) and check_layout(packed, 30, .2, .2)
    assert sheet_height(nest_layout(items, 30, .2, .2, False), .2, .2) == pytest.approx(63.7)
