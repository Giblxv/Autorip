"""Buscas na pasta inteira, relatório por período, arquivos que não entram no RIP e troca de IP do PC."""
import json
import os
import shutil
from datetime import datetime
from types import SimpleNamespace

import pytest

from autorip import report
from autorip.engine import Rip
from autorip.journal import write_output_metadata
from autorip.mobile_access import MobileAccess
from test_mobile_access import FakeServer
from test_server import panel, request  # noqa: F401 - fixture


@pytest.fixture
def printed(app, sample_png):
    model = os.path.join(app.home, "modelo.PRT")
    Rip(app.s).process(sample_png, model, 2)
    os.makedirs(app.s.printed_folder, exist_ok=True)
    for index in range(60):
        path = os.path.join(app.s.printed_folder, "camisa São João.PRT" if index == 1 else f"pedido-{index:02}.PRT")
        shutil.copyfile(model, path)
        if index == 2:
            write_output_metadata(path, {"width_cm": 2, "height_cm": 2}, note="Cliente Açaí", operator="Bia")
        os.utime(path, (1_000_000 + index,) * 2)
    return app


@pytest.mark.parametrize("query, expected", [
    ("sao joao", ["camisa São João.PRT"]), ("JOAO camisa", ["camisa São João.PRT"]), ("acai", ["pedido-02.PRT"]),
    ("bia pedido", ["pedido-02.PRT"]), ("nada disso", [])])
def test_busca_acha_impressos_antigos(printed, query, expected):
    assert not set(expected) & {item["name"] for item in printed.list_printed()}      # fora dos 40 mais recentes
    assert [item["name"] for item in printed.list_printed(query=query)] == expected


def test_busca_pela_api_nas_duas_listas(panel, printed, sample_png):  # noqa: F811
    printed.tokens.add("t")
    os.makedirs(printed.s.done_folder, exist_ok=True)
    for index in range(70):
        path = os.path.join(printed.s.done_folder, "única.png" if index == 0 else f"arte {index}.png")
        shutil.copyfile(sample_png, path)
        os.utime(path, (1_000_000 + index,) * 2)
    headers = {"X-Token": "t"}
    status, body, _ = request(panel, "/api/prints/history?q=s%C3%A3o", headers=headers)
    assert status == 200 and [item["name"] for item in json.loads(body)] == ["camisa São João.PRT"]
    status, body, _ = request(panel, "/api/done-files?q=unica", headers=headers)
    assert status == 200 and [item["file"] for item in json.loads(body)] == ["única.png"]
    assert len(json.loads(request(panel, "/api/done-files", headers=headers)[1])) == 60


def test_relatorio_do_mes_soma_os_dias(panel, app):  # noqa: F811
    app.tokens.add("t")
    for day, event in ((3, "RIP"), (3, "Impresso"), (28, "Impresso")):
        report.record(app.home, event, "a.png", "a.PRT", 100, 50, now=datetime(2026, 11, day, 10).timestamp())
    report.record(app.home, "RIP", "b.png", now=datetime(2026, 12, 1, 0, 5).timestamp())
    headers = {"X-Token": "t"}
    summary = json.loads(request(panel, "/api/report/summary?month=2026-11", headers=headers)[1])
    assert (summary["month"], summary["rips"], summary["printed"], summary["film_m2"]) == ("2026-11", 1, 2, 1.0)
    status, body, got = request(panel, "/api/report?month=2026-11", headers=headers)
    assert status == 200 and 'filename="autorip-2026-11.csv"' in got["Content-Disposition"]
    assert body.decode("utf-8").count("\r\n") == 4
    assert json.loads(request(panel, "/api/report/summary?day=2026-11-28", headers=headers)[1])["printed"] == 1
    for month in ("2026-13", "2026", "../../x", "2026-1"):
        assert request(panel, f"/api/report?month={month}", headers=headers)[0] == 400


def test_arquivo_que_nao_entra_no_rip_e_avisado_uma_vez(panel, app):  # noqa: F811
    app.tokens.add("t")
    for name in ("cartaz.pdf", "logo.CDR", "arte.png", ".oculto.pdf", "~$x.ai", "nota.txt"):
        with open(os.path.join(app.s.hot_folder, name), "wb") as target:
            target.write(b"x")
    app._check_unsupported_files(now=1e9)
    app._check_unsupported_files(now=2e9)
    assert app.unsupported_files == ["cartaz.pdf", "logo.CDR"]
    assert sum("cartaz.pdf não entra no RIP" in line for line in app.log_lines) == 1
    state = json.loads(request(panel, "/api/state", headers={"X-Token": "t"})[1])
    assert state["unsupported"] == ["cartaz.pdf", "logo.CDR"]
    assert "unsupported" not in json.loads(request(panel, "/api/state")[1])
    os.remove(os.path.join(app.s.hot_folder, "cartaz.pdf"))
    app._check_unsupported_files(now=3e9)
    assert app.unsupported_files == ["logo.CDR"]


def mobile(app, addresses):
    found = [{"address": address, "interface": "Wi-Fi"} for address in addresses]
    app._mobile_check_at = float("inf")       # só o teste chama follow: o observador do app chegaria antes
    app.mobile_access = MobileAccess(SimpleNamespace(server_address=("127.0.0.1", 8766)), None,
                                     discover=lambda: found, server_factory=FakeServer)
    app.apply_settings({"mobile_enabled": True, "mobile_host": "192.168.1.20"})
    return found


def test_ip_novo_do_roteador_reabre_o_acesso_do_celular(app):
    found = mobile(app, ["192.168.1.20"])
    assert app.follow_mobile_address() and app.mobile_access.url() == "http://192.168.1.20:8766/"
    first = app.mobile_access.server
    found[:] = [{"address": "192.168.1.37", "interface": "Wi-Fi"}]
    assert app.follow_mobile_address()
    assert app.mobile_access.url() == "http://192.168.1.37:8766/" and first.closed
    assert app.s.mobile_host == "192.168.1.37" and any("Leia o QR Code de novo" in line for line in app.log_lines)
    assert not app.follow_mobile_address()


@pytest.mark.parametrize("addresses", [[], ["10.0.0.5"], ["192.168.2.20"], ["192.168.1.30", "192.168.1.31"]])
def test_outra_rede_ou_duvida_nao_abre_o_painel(app, addresses):
    mobile(app, addresses)
    assert not app.follow_mobile_address()
    assert app.mobile_access.url() is None and app.s.mobile_host == "192.168.1.20"


def test_acesso_desativado_continua_desativado(app):
    mobile(app, ["192.168.1.20"])
    app.apply_settings({"mobile_enabled": False})
    assert not app.follow_mobile_address() and app.mobile_access.url() is None
