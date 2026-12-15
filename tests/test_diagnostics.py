"""Pacote de diagnóstico para o suporte, sem segredos."""
import json

from autorip import integrations
from autorip import server
from tests.test_server import panel, request  # noqa: F401  (fixture)


def test_diagnostico_sem_segredos(app, monkeypatch):
    monkeypatch.setattr(integrations, "TRELLO_METRICS", integrations.TrelloMetrics())
    app.s.trello_token = "SEGREDO-TRELLO"
    app.s.anthropic_key = "sk-ant-SEGREDO"
    app.s.jira_email = "pessoa@exemplo.com"
    app.s.webhook_url = "https://hooks.exemplo.com/abc/SEGREDO-HOOK"
    app.s.ai_accounts = [{"provider": "x", "key": "SEGREDO-IA"}]
    app.log("linha de teste")
    data = app.diagnostics()
    text = json.dumps(data, ensure_ascii=False)
    for secret in ("SEGREDO", "pessoa@exemplo.com", "sk-ant"):
        assert secret not in text
    assert data["settings"]["trello_token"] == "(definido)" and data["settings"]["notion_token"] == ""
    assert data["settings"]["webhook_url"].startswith("https://hooks.exemplo.com/")
    assert data["settings"]["ai_accounts"] == "1 conta(s)"
    assert data["trello"] == {"invalid_payloads": 0, "api_failures": 0,
                               "attachment_download_failures": 0}
    assert data["version"] == server.__version__ and data["python"]
    assert "output_folder" in data["disk"] and any("linha de teste" in line for line in data["log"])
    assert data["queue"]["limit"] == server.MAX_PENDING_JOBS


def test_diagnostico_identifica_perfil_icc_removido_sem_expor_caminho(app, tmp_path):
    missing = tmp_path / "perfil-privado.icc"
    app.s.icc_path = str(missing)

    diagnostic = app.diagnostics()

    assert diagnostic["icc_profile"] == {"configured": True, "available": False}
    assert str(missing) not in json.dumps(diagnostic)
    assert diagnostic["settings"]["icc_path"] == "(definido)"


def test_diagnostico_identifica_perfil_icc_disponivel_ou_nao_configurado(app, tmp_path):
    profile = tmp_path / "perfil.icc"
    profile.write_bytes(b"profile")
    app.s.icc_path = str(profile)
    assert app.diagnostics()["icc_profile"] == {"configured": True, "available": True}

    app.s.icc_path = ""
    assert app.diagnostics()["icc_profile"] == {"configured": False, "available": None}


def test_endpoint_diagnostico(panel, app):  # noqa: F811
    app.tokens.add("dg")
    assert request(panel, "/api/diagnostics")[0] == 401
    status, body, headers = request(panel, "/api/diagnostics", headers={"X-Token": "dg"})
    assert status == 200 and json.loads(body)["version"] == server.__version__
    assert headers["Content-Disposition"].startswith('attachment; filename="autorip-diagnostico-')


def test_diagnostico_expoe_metricas_de_servidor_sem_segredos(app, monkeypatch):
    metrics = server.ServerMetrics()
    monkeypatch.setattr(server, "SERVER_METRICS", metrics)
    metrics.begin()
    metrics.response(200)
    metrics.end()
    metrics.begin()
    metrics.client_disconnect()
    metrics.end()
    metrics.internal_error()

    diagnostic = app.diagnostics()
    assert diagnostic["hot_folder"] == {
        "events_lost": 0,
        "reconciliation_scans": 0,
        "last_reconciliation_at": None,
    }
    data = diagnostic["server"]

    assert data == {
        "started": 2,
        "completed": 2,
        "in_flight": 0,
        "client_disconnects": 1,
        "header_timeouts": 0,
        "incomplete_bodies": 0,
        "premature_eof_bodies": 0,
        "body_timeouts": 0,
        "internal_errors": 1,
        "responses": {"200": 1},
        "assets": {
            "requests": 0,
            "cache_hits": 0,
            "coalesced": 0,
            "read_failures": 0,
            "size_rejections": 0,
        },
    }


def test_diagnostico_registra_apenas_instante_da_ultima_reconciliacao(app, monkeypatch):
    metrics = server.HOT_FOLDER_METRICS.__class__()
    monkeypatch.setattr(server, "HOT_FOLDER_METRICS", metrics)
    monkeypatch.setattr(server.time, "gmtime",
                        lambda: (2026, 12, 10, 6, 17, 0, 3, 344, 0))

    metrics.event_lost()
    metrics.reconciliation_scan()
    metrics.reconciliation_scan()

    hot_folder = app.diagnostics()["hot_folder"]
    assert hot_folder == {
        "events_lost": 1,
        "reconciliation_scans": 2,
        "last_reconciliation_at": "2026-12-10T06:17:00Z",
    }
    assert not any(key in hot_folder for key in ("path", "filename", "payload", "ip"))


def test_pasta_inacessivel_nao_quebra(app, monkeypatch):
    monkeypatch.setattr(server.shutil, "disk_usage", lambda folder: (_ for _ in ()).throw(OSError("rede")))
    assert app.diagnostics()["disk"]["output_folder"] == {"error": "OSError"}


def test_diagnostico_redige_caminhos_urls_e_observacoes_do_log(app):
    app.log(r"ERRO C:\Users\Gabriel\arte.png: https://hooks.exemplo.com/segredo/123")
    app.log("Observação em cliente-final.png: telefone 5511999999999")
    app.log("Falha ao notificar operador pessoa.final+dtf@exemplo.com")

    diagnostic = app.diagnostics()
    text = "\n".join(diagnostic["log"])

    assert r"C:\Users\Gabriel" not in text
    assert "https://hooks.exemplo.com/segredo/123" not in text
    assert "https://hooks.exemplo.com/… (URL oculta)" in text
    assert "telefone 5511999999999" not in text
    assert "Observação em cliente-final.png: (observação oculta)" in text
    assert "pessoa.final+dtf@exemplo.com" not in text
    assert "(e-mail oculto)" in text
    assert r"C:\Users\Gabriel" in "\n".join(app.log_lines)


def test_redator_de_diagnostico_preserva_texto_sem_email_e_mascara_dominios_validos():
    assert server._redact_diagnostic_log("contato pessoa@example.com recebido") == \
        "contato (e-mail oculto) recebido"
    assert server._redact_diagnostic_log("literal @ sem domínio e a@localhost") == \
        "literal @ sem domínio e a@localhost"
