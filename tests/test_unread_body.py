"""Respostas antecipadas (401/429/400) drenam o corpo antes de fechar.

Fechar um socket com dados recebidos e não lidos faz o sistema enviar RST; no
Windows o cliente recebe ConnectionAbortedError (WinError 10053) em vez da
resposta (visto no CI em test_sheet_nesting). O teste verifica a causa: ao fim
da requisição, nenhum byte do corpo pode ter ficado no socket.
"""
import socket
import time

import pytest

from autorip import server
from tests.test_server import panel, request  # noqa: F401


@pytest.fixture
def leftovers(monkeypatch):
    seen = []
    original = server.H.finish

    def finish(self):
        try:
            self.connection.setblocking(False)
            try:
                seen.append(len(self.connection.recv(1 << 20, socket.MSG_PEEK)))
            except (BlockingIOError, InterruptedError):
                seen.append(0)
            finally:
                self.connection.setblocking(True)
        except OSError:
            seen.append(0)
        return original(self)

    monkeypatch.setattr(server.H, "finish", finish)
    return seen


def _post(base, path, body, headers=None):
    time.sleep(0.05)
    return request(base, path, "POST", body, headers=headers)[0]


def _last(seen, timeout=5):
    """finish() roda depois de a resposta sair: espere o servidor registrá-lo."""
    deadline = time.monotonic() + timeout
    while not seen and time.monotonic() < deadline:
        time.sleep(0.01)
    assert seen, "o servidor não concluiu a requisição"
    return seen[-1]


@pytest.mark.parametrize("size", [10, 64 * 1024, 512 * 1024])
def test_401_drena_o_corpo(panel, leftovers, size):  # noqa: F811
    assert _post(panel, "/api/layout/plan", b'{"items": [' + b" " * size + b"]}") == 401
    assert _last(leftovers) == 0


def test_429_drena_o_corpo(panel, app, leftovers):  # noqa: F811
    app.tokens.add("plan-token")
    with app._layout_lock:
        assert _post(panel, "/api/layout/plan", b'{"items": [' + b" " * 100000 + b"]}",
                     {"X-Token": "plan-token"}) == 429
    assert _last(leftovers) == 0


def test_corpo_acima_do_limite_fecha_sem_drenar_tudo(panel, leftovers, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server, "MAX_DRAIN_BYTES", 1024)
    status = _post(panel, "/api/layout/plan", b'{"items": [' + b" " * 300000 + b"]}")
    assert status == 401   # resposta entregue; o resto não é lido além do limite
