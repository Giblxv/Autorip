"""Observação por trabalho (cliente, pedido): painel, relatório e integrações."""
import json
import os

import pytest

from autorip import integrations, report, server
from tests.test_job_queue import drain, idle_app  # noqa: F401  (fixture)
from tests.test_server import panel, request  # noqa: F401  (fixture)


@pytest.mark.parametrize("raw,clean", [("  Pedido  123 ", "Pedido 123"), ("a\nb\tc", "a b c"), ("", ""), (None, "")])
def test_limpa_a_observacao(raw, clean):
    assert server._clean_note(raw) == clean


def test_recusa_longa_ou_nao_texto():
    with pytest.raises(ValueError):
        server._clean_note("x" * 121)
    with pytest.raises(ValueError):
        server._clean_note(5)


def test_observacao_vai_para_o_relatorio(idle_app, sample_png):
    job = idle_app.enqueue(str(sample_png), 3)
    idle_app.set_job_note(job["id"], "Cliente Ana · pedido 77")
    drain(idle_app)
    assert job["status"] == "pronto" and job["note"] == "Cliente Ana · pedido 77"
    text = report.day_csv(idle_app.home, __import__("time").strftime("%Y-%m-%d"))
    header, *rows = [line.split(";") for line in text.strip().splitlines()]
    assert header[-2:] == ["Observação", "Conta"]
    assert any(row[1] == "RIP" and row[-2] == "Cliente Ana · pedido 77" for row in rows)


def test_apagar_e_trabalho_inexistente(idle_app, sample_png):
    job = idle_app.enqueue(str(sample_png), 3)
    idle_app.set_job_note(job["id"], "x")
    assert "note" not in idle_app.set_job_note(job["id"], "   ")
    with pytest.raises(KeyError):
        idle_app.set_job_note("nao-existe", "x")


def test_integracoes_levam_a_observacao(tmp_path, monkeypatch):
    from autorip.config import Settings
    sent = []
    monkeypatch.setattr(integrations, "_req", lambda url, payload, *a, **k: sent.append(payload))
    settings = Settings(webhook_url="https://exemplo.invalid/h", offline_mode=False)
    job = {"id": "j1", "name": "a.png", "out": "/x/a.prt", "note": "Pedido 9"}
    results = integrations.notify_done(settings, job, {"width_cm": 1, "height_cm": 2}, log=lambda *_: None)
    assert results == {"webhook": True} and sent[0]["note"] == "Pedido 9"
    integrations.outbox_add(str(tmp_path), job, {"width_cm": 1}, services={"webhook"})
    assert integrations.outbox_load(str(tmp_path))[0]["job"]["note"] == "Pedido 9"


def test_endpoint(panel, app, sample_png):  # noqa: F811
    app.tokens.add("nt")
    assert request(panel, "/api/jobs/note", method="POST", data=b'{"id":"x","note":"a"}')[0] == 401
    assert request(panel, "/api/jobs/note", method="POST", data=b'{"id":"x","note":"a"}',
                   headers={"X-Token": "nt"})[0] == 404
    # Segura o trabalho: a amostra é pequena e o RIP podia terminar antes da
    # observação chegar (status "pronto" recusa a edição com 400).
    app.s.hold_new_jobs = True
    job = app.enqueue(str(sample_png), 3)
    assert job["status"] == "pausado"
    status, body, _ = request(panel, "/api/jobs/note", method="POST",
                              data=json.dumps({"id": job["id"], "note": "Loja X"}).encode(), headers={"X-Token": "nt"})
    assert status == 200 and json.loads(body)["note"] == "Loja X"
    assert request(panel, "/api/jobs/note", method="POST",
                   data=json.dumps({"id": job["id"], "note": "y" * 200}).encode(), headers={"X-Token": "nt"})[0] == 400


def test_observacao_no_csv_nao_vira_formula(tmp_path):
    report.record(str(tmp_path), "RIP", "a.png", note="=HYPERLINK(\"x\")")
    import time as _time
    text = report.day_csv(str(tmp_path), _time.strftime("%Y-%m-%d"))
    import csv
    import io
    row = list(csv.reader(io.StringIO(text.lstrip("\ufeff")), delimiter=";"))[1]
    assert row[-2] == "'=HYPERLINK(\"x\")"


def _upload(app, sample_png, note):
    from pathlib import Path
    raw = sample_png.read_bytes()

    class Handler:
        headers = {"Content-Length": str(len(raw))}

        def _save_request_body(self, path, maximum):
            Path(path).write_bytes(raw)
    return app.receive_upload(Handler(), "pedido.png", "", note)


def test_envio_com_observacao_e_reinicio(app_home, sample_png, monkeypatch):
    """Ciclo 58: a observação do envio vai no trabalho e no sidecar (sobrevive a reinício)."""
    with monkeypatch.context() as scoped:
        scoped.setattr(server.threading.Thread, "start", lambda self: None)
        paused = server.App()
        job = _upload(paused, sample_png, "  Loja  Centro ")
        assert job["note"] == "Loja Centro"
        _, source, _, _ = paused.q.get_nowait()
        resumed = server.App()
        again = resumed._enqueue_manual_recovery(source)
    assert again["note"] == "Loja Centro"


def test_envio_recusa_observacao_longa_antes_de_ler_o_arquivo(idle_app, sample_png):
    with pytest.raises(ValueError):
        _upload(idle_app, sample_png, "x" * 121)
    assert not os.listdir(idle_app.inbox) if os.path.isdir(idle_app.inbox) else True


def test_endpoint_de_envio_com_observacao(panel, app, sample_png):  # noqa: F811
    from urllib.parse import quote
    app.tokens.add("up")
    status, body, _ = request(panel, "/api/upload?name=a.png&note=" + quote("Pedido Nº 5"), "POST",
                              sample_png.read_bytes(), {"X-Token": "up", "Content-Type": "application/octet-stream"})
    assert status == 202 and json.loads(body)["note"] == "Pedido Nº 5"


def test_nao_muda_depois_de_terminar(idle_app, sample_png):
    """Codex #152: relatório e integrações já gravados não podem divergir do cartão."""
    job = idle_app.enqueue(str(sample_png), 3)
    drain(idle_app)
    assert job["status"] == "pronto"
    with pytest.raises(ValueError):
        idle_app.set_job_note(job["id"], "tarde demais")


def test_edicao_no_cartao_sobrevive_a_reinicio(app_home, sample_png, monkeypatch):
    """Codex #152: a observação editada na fila vai para o sidecar de recuperação do envio."""
    with monkeypatch.context() as scoped:
        scoped.setattr(server.threading.Thread, "start", lambda self: None)
        paused = server.App()
        job = _upload(paused, sample_png, "antes")
        paused.set_job_note(job["id"], "depois")
        _, source, _, _ = paused.q.get_nowait()
        assert server.App()._enqueue_manual_recovery(source)["note"] == "depois"
        paused.set_job_note(job["id"], "")
        assert "note" not in server.App()._enqueue_manual_recovery(source)


def test_sair_limpa_o_campo_de_senha():
    """Codex #152 (P1): a senha não pode ficar no campo depois do login/saída."""
    from pathlib import Path
    html = (Path(server.__file__).parent / "ui" / "index.html").read_text(encoding="utf-8")
    clear = html.split("function clearPasswords(){", 1)[1].split("\n", 1)[0]
    assert 'for(const id of ["pw","pw2","pwOld","pwCur","pwNew","newAcctPw"])' in clear and 'field.value=""' in clear
    # Trancar limpa só se havia sessão: o painel já trancado recebe "locked" a cada segundo
    # e não pode apagar a senha que a pessoa está digitando (relato de 17/12).
    lock = html.split("function lockPanel(){", 1)[1].split("\n", 1)[0]
    assert "if(token)clearPasswords()" in lock
    assert "lockPanel();clearPasswords();token=r.d.token" in html     # depois de entrar, limpa sempre


def test_observacao_acompanha_o_prt_ate_os_impressos(idle_app, sample_png):
    """Ciclo 59: o .meta.json leva a observação; o histórico mostra e o relatório de impressão grava."""
    job = idle_app.enqueue(str(sample_png), 3, note="Cliente Bia")
    drain(idle_app)
    assert job["status"] == "pronto"
    assert idle_app._read_output_note(job["out"]) == "Cliente Bia"
    idle_app.mark_printed(os.path.basename(job["out"]))
    [row] = idle_app.list_printed()
    assert row["note"] == "Cliente Bia"
    text = report.day_csv(idle_app.home, __import__("time").strftime("%Y-%m-%d"))
    assert any(line.startswith(tuple("0123456789")) and ";Impresso;" in line and line.endswith(";Cliente Bia;")
               for line in text.splitlines())


def test_sem_observacao_o_historico_fica_igual(idle_app, sample_png):
    job = idle_app.enqueue(str(sample_png), 3)
    drain(idle_app)
    idle_app.mark_printed(os.path.basename(job["out"]))
    assert "note" not in idle_app.list_printed()[0]


def test_meta_json_invalido_nao_quebra(tmp_path):
    prt = tmp_path / "a.PRT"
    (tmp_path / "a.PRT.meta.json").write_text('{"note": 5}')
    assert server.App._read_output_note(str(prt)) == ""
    (tmp_path / "a.PRT.meta.json").write_text("nao é json")
    assert server.App._read_output_note(str(prt)) == ""
