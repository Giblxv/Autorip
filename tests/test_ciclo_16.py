"""Nenhuma tela do painel responde sem login, inclusive as que forem criadas depois."""
import json
import urllib.error
import urllib.request

from autorip import server
from tests.test_server import panel                               # noqa: F401

# O que a tela de entrada precisa antes do login: nomes das contas, marca e versão. Nada da produção.
OPEN = {"GET /api/state", "GET /api/brand-logo"}


def routes():
    found = set()
    for name, table in vars(server.H).items():
        if isinstance(table, dict) and table and all(isinstance(key, str) and key.startswith("/") for key in table):
            found.update((("POST" if "post" in name.lower() else "GET"), path) for path in table)
    return sorted(found)


def answer(base, method, path):
    request = urllib.request.Request(base + path, b"{}" if method == "POST" else None,
                                     {"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as reply:
            return reply.status, reply.read()
    except urllib.error.HTTPError as error:
        return error.code, b""


def test_every_route_asks_for_login(panel, app):                   # noqa: F811
    app.accounts.create("Dono", "senha-de-teste-1")
    found = routes()
    assert len(found) > 60                                         # a lista não pode ficar vazia sem ninguém notar
    opened = {f"{method} {path}" for method, path in found if answer(panel, method, path)[0] not in (401, 403)}
    assert opened <= OPEN


def test_state_without_login_tells_nothing_about_the_work(panel, app):      # noqa: F811
    app.accounts.create("Dono", "senha-de-teste-1")
    shown = json.loads(answer(panel, "GET", "/api/state")[1])
    assert not {"jobs", "log", "hot_folder", "output_folder", "sale_price", "film_roll"} & set(shown)
