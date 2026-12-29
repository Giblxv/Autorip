"""Pedido mínimo nas Configurações e no estado que o painel lê."""
import pytest

from autorip import server
from autorip.config import Settings
from tests.test_ciclo_6 import ask
from tests.test_server import panel                               # noqa: F401


def test_minimum_order_is_saved_and_reaches_the_panel(panel, app):     # noqa: F811
    app.s.sale_minimum = 25.0
    server.APP.tokens.add("sessao")
    status, body = ask(panel, "/api/state", "sessao")
    assert status == 200 and body["sale_minimum"] == 25.0


@pytest.mark.parametrize("value", [-1, float("nan"), "vinte"])
def test_impossible_minimum_is_refused(value):
    with pytest.raises((ValueError, TypeError)):
        Settings(sale_minimum=value).validate()
