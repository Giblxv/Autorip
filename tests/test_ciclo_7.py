"""Integrações com contas em português: testar, achar listas, coluna "Nome", tipo "Tarefa" e o cartão como observação."""
import json
import os
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from PIL import Image
import pytest

from autorip import integration_check, integrations, server
from autorip.config import Settings
from autorip.hot_notes import HotNotes
from tests.test_ciclo_6 import ask
from tests.test_server import panel                               # noqa: F401


@pytest.fixture
def cloud(tmp_path):
    """Trello, Notion e Jira de mentira, com as regras que os de verdade aplicam."""
    Image.new("RGB", (40, 30), "red").save(tmp_path / "arte.png", dpi=(100, 100))
    art = (tmp_path / "arte.png").read_bytes()
    state = {"requests": [], "token": "T", "column": "Nome", "kinds": [
        {"id": "9", "name": "Epic", "hierarchyLevel": 1}, {"id": "8", "name": "Subtarefa", "subtask": True},
        {"id": "7", "name": "Tarefa", "subtask": False, "hierarchyLevel": 0}], "nested": True}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def answer(self, status, value):
            body = value if isinstance(value, bytes) else json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def handle_all(self):
            path = urlsplit(self.path).path
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            state["requests"].append((self.command, path))
            if state["token"] != "T" and path != "/hook":
                return self.answer(401, {})
            lists = [{"id": "L1", "name": "Pedidos"}, {"id": "L2", "name": "Prontos"}]
            if path == "/1/members/me/boards":
                assert parse_qs(urlsplit(self.path).query)["filter"] == ["open"]
                return self.answer(200, [{"id": "B1", "name": "Produção", **({"lists": lists} if state["nested"] else {})}])
            if path == "/1/boards/B1/lists":
                return self.answer(200, lists)
            if path == "/1/lists/L1/cards":
                return self.answer(200, [{"name": "Ana  camisetas", "attachments": [
                    {"id": "a1", "name": "arte.png", "url": f"{state['base']}/file/arte.png"}]}])
            if path == "/file/arte.png":
                return self.answer(200, art)
            if path == "/notion/databases/DB":
                return self.answer(200, {"properties": {"Data": {"type": "date"}, state["column"]: {"type": "title"}}})
            if path == "/notion/pages":
                return self.answer(200 if list(body["properties"]) == [state["column"]] else 400, {})
            if path == "/rest/api/3/project/DTF":
                return self.answer(200, {"name": "Oficina", "issueTypes": state["kinds"]})
            if path == "/rest/api/3/issue":
                kind = body["fields"]["issuetype"]
                ok = any(kind.get("id") == item["id"] or kind.get("name") == item["name"] for item in state["kinds"])
                return self.answer(201 if ok else 400, {})
            return self.answer(200 if path == "/hook" else 404, {})

        do_GET = do_POST = handle_all

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state["base"] = f"http://127.0.0.1:{http.server_address[1]}"
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    integrations._TARGETS.clear()
    yield state
    http.shutdown()
    http.server_close()
    thread.join(timeout=2)


def configure(settings, base):
    settings.offline_mode = False
    settings.trello_base, settings.trello_key, settings.trello_token = base + "/1", "K", "T"
    settings.trello_in_list, settings.trello_out_list = "L1", "L2"
    settings.notion_base, settings.notion_token, settings.notion_db = base + "/notion", "N", "DB"
    settings.jira_url, settings.jira_email, settings.jira_token, settings.jira_project = base, "a@b.test", "J", "DTF"
    settings.webhook_url = base + "/hook"
    return settings


def test_accounts_in_portuguese_receive_the_finished_job(cloud):
    settings = configure(Settings(), cloud["base"])
    settings.trello_key = ""
    job, info, log = {"name": "a.png", "out": "a.PRT"}, {"width_cm": 1.0, "height_cm": 1.0}, []
    assert integrations.notify_done(settings, job, info, log.append) == {"webhook": True, "Notion": True, "Jira": True}
    first = [path for _, path in cloud["requests"]]
    assert first.count("/notion/pages") == 2 and first.count("/rest/api/3/issue") == 2     # recusado e refeito uma vez
    cloud["requests"].clear()
    assert all(integrations.notify_done(settings, job, info, log.append).values())
    assert sorted(path for _, path in cloud["requests"]) == ["/hook", "/notion/pages", "/rest/api/3/issue"]
    cloud["token"] = "outro"
    log.clear()
    assert integrations.notify_done(settings, job, info, log.append) == {"webhook": True, "Notion": False, "Jira": False}
    assert "Notion recusou a conta. Confira o token." in log[1] and "a@b.test" not in "".join(log)


def test_check_creates_nothing_and_says_what_is_missing(cloud):
    settings = configure(Settings(), cloud["base"])
    assert "entrada em Produção › Pedidos; prontos em Produção › Prontos" in integration_check.check(settings, "trello")
    assert "coluna Nome" in integration_check.check(settings, "notion")
    assert "Oficina" in integration_check.check(settings, "jira") and "Tarefa" in integration_check.check(settings, "jira")
    assert all(method == "GET" for method, _ in cloud["requests"])
    cloud["nested"] = False
    assert [code for code, _ in integration_check.trello_lists(settings)] == ["L1", "L2"]
    settings.trello_out_list = "apagada"
    with pytest.raises(ValueError, match="lista de prontos"):
        integration_check.check(settings, "trello")
    settings.jira_token = ""
    with pytest.raises(ValueError, match="falta preencher: API token"):
        integration_check.check(settings, "jira")
    settings.offline_mode = True
    with pytest.raises(ValueError, match="Modo offline"):
        integration_check.check(settings, "webhook")


def test_pasted_links_become_what_the_services_expect():
    code = "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d"
    for text in (code, f"https://www.notion.so/loja/Pedidos-de-DTF-{code}?v={'f' * 32}",
                 f"https://www.notion.so/{code}", f" https://www.notion.so/{code[:8]}-{code[8:12]}-{code[12:16]}-{code[16:20]}-{code[20:]} "):
        assert integration_check.notion_id(text) == code
    settings = integration_check.tidy(Settings(jira_url="https://loja.atlassian.net/jira/software/projects/DTF?x=1 ", jira_project=" DTF "))
    assert (settings.jira_url, settings.jira_project) == ("https://loja.atlassian.net", "DTF")
    assert integration_check.tidy(Settings(jira_url="https://jira.loja.com/base")).jira_url == "https://jira.loja.com/base"


def test_the_trello_card_follows_the_art_into_the_queue(cloud, app, monkeypatch):
    configure(app.s, cloud["base"])
    app._pull_trello(app.s, set(), lambda: False)
    source = os.path.join(app.s.hot_folder, "arte.png")
    job = app._enqueue_hot_source(source, app.processing_folder)
    assert job["note"] == "Ana camisetas"
    cloud["token"] = "trocado"
    said = []
    monkeypatch.setattr(app, "log", lambda text: said.append(text) if text.startswith("Entrada") else None)
    for _ in range(3):
        app._pull_trello(app.s, set(), lambda: False)
    assert said == ["Entrada pelo Trello: Trello recusou a conta. Confira a API key ou o token."]
    assert not integrations.trello_ready(app.s)
    cloud["token"] = "T"
    app._pull_trello(app.s, {"a1"}, lambda: False)
    assert said[-1] == "Entrada pelo Trello: voltou a funcionar." and integrations.trello_ready(app.s)


def test_hot_note_belongs_to_one_file(tmp_path):
    notes, art = HotNotes(str(tmp_path)), tmp_path / "a.png"
    art.write_bytes(b"12345")
    notes.put(str(art), "Ana")
    assert notes.take(str(art)) == "Ana" and notes.take(str(art)) == ""
    notes.put(str(art), "Ana")
    art.write_bytes(b"outra arte")
    assert notes.take(str(art)) == ""
    (tmp_path / "notas-da-entrada.json").write_text("[1, 2")
    assert notes.take(str(art)) == ""


def test_retry_keeps_the_customer(app, monkeypatch):
    archived = os.path.join(app.s.error_folder, "a.png")
    os.makedirs(app.s.error_folder, exist_ok=True)
    Image.new("RGB", (40, 30), "red").save(archived)
    job = {"id": "x", "name": "a.png", "status": "erro", "note": "Ana", "retryable": True}
    app.jobs.append(job)
    app.__dict__.setdefault("_retry_sources", {})["x"] = (archived, 5.0, app.s.error_folder)
    assert app.retry_job("x")["note"] == "Ana"


def test_check_route_uses_the_screen_and_protects_the_saved_token(cloud, panel):            # noqa: F811
    configure(server.APP.s, cloud["base"])
    assert ask(panel, "/api/integrations/check", data={"service": "jira"})[0] == 401
    server.APP.tokens.add("t")
    assert "Tarefa" in ask(panel, "/api/integrations/check", "t", {"service": "jira"})[1]["message"]
    assert len(ask(panel, "/api/integrations/check", "t", {"service": "trello", "lists": True})[1]["lists"]) == 2
    status, answer = ask(panel, "/api/integrations/check", "t", {"service": "jira", "jira_url": "https://outro.atlassian.net"})
    assert status == 400 and "falta preencher: API token" in answer["error"]
    cloud["token"] = "trocado"
    status, answer = ask(panel, "/api/integrations/check", "t", {"service": "notion"})
    assert status == 502 and answer["error"] == "Notion recusou a conta. Confira o token."
    assert server.APP.s.trello_in_list == "L1"


def test_reason_never_repeats_the_address():
    error = urllib.error.HTTPError("https://segredo.test/?token=abc", 500, "x", {}, None)
    for name in integration_check.SERVICES.values():
        for exc in (error, urllib.error.URLError("https://segredo.test"), ValueError("abc"), RuntimeError("abc")):
            assert "segredo" not in integration_check.reason(name, exc) and "abc" not in integration_check.reason(name, exc)
