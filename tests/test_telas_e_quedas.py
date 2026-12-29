"""Nenhuma tela do painel responde sem login, inclusive as que forem criadas depois."""
import io
import json
import time
import urllib.error
import urllib.request

from autorip import backup, report, server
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


def test_line_cut_by_a_power_failure_costs_only_itself(tmp_path):
    """A linha cortada fica sozinha: a seguinte entra inteira, e o mês, o resumo e a cópia de segurança seguem valendo."""
    noon = 1_782_000_000
    month = time.strftime("%Y-%m", time.localtime(noon))
    for index in range(3):
        report.record(str(tmp_path), "Impresso", f"antes{index}.png", now=noon + index, width_cm=50, height_cm=100)
    path = tmp_path / "relatorios" / f"{month}.csv"
    whole = path.read_bytes()
    line = "2026-06-21 00:00:09;Impresso;coração".encode()
    for damage in (line[:-3], line, b"\0" * 40, bytes(range(128, 200)), b'2026-06-21 00:00:09;"aberta'):
        path.write_bytes(whole + damage)
        for index in range(2):
            report.record(str(tmp_path), "Impresso", f"depois{index}.png", now=noon + 60 + index, width_cm=50, height_cm=100)
        text = report.month_csv(str(tmp_path), month)
        assert [name in text for name in ("antes0", "antes2", "depois0", "depois1")] == [True] * 4, damage
        package = io.BytesIO()
        backup.write(package, str(tmp_path), {}, "1")
        other = tmp_path / f"outro-{len(damage)}"
        other.mkdir()
        assert backup.restore(str(other), package)[0]["rows"] == 5, damage
        assert backup.restore(str(tmp_path), package)[0]["rows"] == 0          # nada se repete
