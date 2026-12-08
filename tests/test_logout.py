"""Sair do painel: neste aparelho ou em todos (celular perdido)."""
import json

from autorip.server import SessionTokens
from tests.test_server import panel, request  # noqa: F401  (fixture)


def test_contagem_so_de_sessoes_validas():
    now = [0.0]
    tokens = SessionTokens(idle_seconds=10, clock=lambda: now[0])
    tokens.add("a"); tokens.add("b")
    assert tokens.active_count() == 2
    now[0] = 11
    tokens.add("c")
    assert tokens.active_count() == 1 and "a" not in tokens


def test_sair_deste_aparelho(panel, app):  # noqa: F811
    app.tokens.add("t1"); app.tokens.add("t2")
    assert request(panel, "/api/logout", method="POST", data=b"{}")[0] == 401
    status, body, _ = request(panel, "/api/logout", method="POST", data=b"{}", headers={"X-Token": "t1"})
    assert status == 200 and json.loads(body)["sessions"] == 1
    assert "t1" not in app.tokens and "t2" in app.tokens
    assert request(panel, "/api/settings", headers={"X-Token": "t1"})[0] == 401


def test_sair_de_todos(panel, app):  # noqa: F811
    for token in ("t1", "t2", "t3"):
        app.tokens.add(token)
    status, body, _ = request(panel, "/api/settings", headers={"X-Token": "t2"})
    assert status == 200 and json.loads(body)["_sessions"] == 3
    status, body, _ = request(panel, "/api/logout", method="POST", data=b'{"all":true}', headers={"X-Token": "t2"})
    assert status == 200 and json.loads(body)["sessions"] == 0
    assert all(token not in app.tokens for token in ("t1", "t2", "t3"))


def test_all_precisa_ser_true_de_verdade(panel, app):  # noqa: F811
    app.tokens.add("t1"); app.tokens.add("t2")
    request(panel, "/api/logout", method="POST", data=b'{"all":"sim"}', headers={"X-Token": "t1"})
    assert "t2" in app.tokens
