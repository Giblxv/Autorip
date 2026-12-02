"""Abrir pastas configuradas no Explorer, só pelo próprio computador e com login."""
import json

import pytest

from autorip import server
from tests.test_server import panel, request  # noqa: F401


@pytest.fixture
def opened(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "open_in_file_manager", calls.append)
    return calls


def _post(panel, body, token="sessao"):
    headers = {"X-Token": token} if token else {}
    return request(panel, "/api/open-folder", "POST", json.dumps(body).encode(), headers=headers)


def test_abre_pasta_configurada(panel, app, opened):
    app.tokens.add("sessao")
    status, body, _ = _post(panel, {"folder": "output_folder"})
    assert status == 200, body
    assert opened == [app.s.output_folder]


def test_pasta_temporaria_vazia_abre_a_saida(panel, app, opened):
    app.tokens.add("sessao")
    assert _post(panel, {"folder": "temp_folder"})[0] == 200
    assert opened == [app.s.output_folder]


def test_exige_login_e_nome_conhecido(panel, app, opened):
    assert _post(panel, {"folder": "output_folder"}, token=None)[0] == 401
    app.tokens.add("sessao")
    for bad in ("../../Windows", "C:\\Windows", "icc_path", None, 3):
        assert _post(panel, {"folder": bad})[0] == 400
    assert opened == []


def test_recusa_pedido_vindo_da_rede(panel, app, opened, monkeypatch):
    app.tokens.add("sessao")
    original = server.H.handle_one_request

    def from_lan(self):
        self.client_address = ("192.168.0.50", self.client_address[1])
        return original(self)

    monkeypatch.setattr(server.H, "handle_one_request", from_lan)
    status, body, _ = _post(panel, {"folder": "output_folder"})
    assert status == 403 and "computador" in json.loads(body)["error"]
    assert opened == []
