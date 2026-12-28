"""Relatório de produção em CSV (um arquivo por mês, filtrado por dia)."""
import multiprocessing
import csv
import io
import os
import threading
import time

import pytest

from autorip import report
from test_server import panel, request  # noqa: F401 - fixture
from test_job_queue import drain, idle_app  # noqa: F401 - fixture


def rows(text):
    return list(csv.reader(io.StringIO(text.lstrip("﻿")), delimiter=";"))


def _hold_report_lock(path, ready, release):
    with report._process_lock(path):
        ready.send(True)
        release.recv()


def test_registra_e_filtra_por_dia(tmp_path):
    day1 = time.mktime((2026, 12, 8, 10, 0, 0, 0, 0, -1))
    day2 = time.mktime((2026, 12, 9, 11, 30, 0, 0, 0, -1))
    report.record(str(tmp_path), "RIP", "arte.png", "arte.PRT", 30.5, 12.25, 4.4, now=day1)
    report.record(str(tmp_path), "Impresso", "arte.PRT", "arte.PRT", now=day2)
    text = report.day_csv(str(tmp_path), "2026-12-08")
    assert text.startswith("﻿")
    table = rows(text)
    assert table[0] == list(report.HEADER)
    assert table[1:] == [["2026-12-08 10:00:00", "RIP", "arte.png", "arte.PRT", "30,50", "12,25", "4,40", "", ""]]
    assert len(rows(report.day_csv(str(tmp_path), "2026-12-09"))) == 2
    assert rows(report.day_csv(str(tmp_path), "2025-01-01")) == [list(report.HEADER)]
    with open(tmp_path / "relatorios" / "2026-12.csv", encoding="utf-8-sig") as source:
        assert source.read().count("Data e hora") == 1            # cabeçalho uma vez só
    with pytest.raises(ValueError):
        report.day_csv(str(tmp_path), "../../etc")


def test_relatorio_serializa_processos_distintos(tmp_path):
    lock_path = str(tmp_path / "relatorios" / "2026-12.csv.lock")
    context = multiprocessing.get_context("spawn")
    ready_receiver, ready_sender = context.Pipe(duplex=False)
    release_receiver, release_sender = context.Pipe(duplex=False)
    process = context.Process(
        target=_hold_report_lock, args=(lock_path, ready_sender, release_receiver)
    )
    process.start()
    assert ready_receiver.poll(5), "o processo filho não adquiriu o lock"

    finished = threading.Event()
    stamp = time.mktime((2026, 12, 8, 10, 0, 0, 0, 0, -1))
    writer = threading.Thread(
        target=lambda: (report.record(str(tmp_path), "RIP", "processo.png", now=stamp), finished.set()),
        daemon=True,
    )
    writer.start()
    try:
        assert not finished.wait(0.2)
        assert process.is_alive()
        release_sender.send(True)
        writer.join(5)
        assert finished.is_set()
    finally:
        if process.is_alive():
            release_sender.send(True)
        process.join(5)
        if process.is_alive():
            process.terminate()
            process.join()


@pytest.mark.parametrize("day", ["2026-13-01", "2026-04-31", "2025-02-29"])
def test_data_com_formato_valido_mas_inexistente_e_rejeitada(tmp_path, day):
    with pytest.raises(ValueError, match="data real"):
        report.day_csv(str(tmp_path), day)
    with pytest.raises(ValueError, match="data real"):
        report.day_summary(str(tmp_path), day)


def test_data_bissexta_valida_e_aceita(tmp_path):
    assert rows(report.day_csv(str(tmp_path), "2024-02-29")) == [list(report.HEADER)]


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), float("-inf")])
def test_valores_numericos_nao_finitos_sao_campos_vazios_no_csv(tmp_path, invalid):
    stamp = time.mktime((2026, 12, 8, 10, 0, 0, 0, 0, -1))

    report.record(str(tmp_path), "RIP", "arte.png", "arte.PRT", invalid, 12.5,
                  invalid, now=stamp)

    table = rows(report.day_csv(str(tmp_path), "2026-12-08"))
    assert table[1] == ["2026-12-08 10:00:00", "RIP", "arte.png", "arte.PRT",
                        "", "12,50", "", "", ""]
    # Um número finito continua com a formatação localizada anterior.
    report.record(str(tmp_path), "RIP", "finito.png", "finito.PRT", 1.25, 2.5,
                  3.75, now=stamp)
    assert rows(report.day_csv(str(tmp_path), "2026-12-08"))[2][4:7] == ["1,25", "2,50", "3,75"]


def test_leitura_tolera_linhas_legadas_e_registros_csv_danificados(tmp_path):
    folder = tmp_path / "relatorios"
    folder.mkdir()
    path = folder / "2026-12.csv"
    path.write_text(
        ";".join(report.HEADER) + "\n"
        "2026-12-08 10:00:00;RIP;legado.png;legado.PRT;30,00;20,00;3,00\n"
        "2026-12-08 10:01:00;RIP;curto.png\n"
        "2026-12-08 10:02:00;Impresso;novo.PRT;novo.PRT;30,00;20,00;3,00;ok\n"
        '2026-12-08 10:03:00;RIP;"registro sem fechamento\n'
        "2026-12-08 10:04:00;RIP;depois.png;depois.PRT;30,00;20,00;3,00;ok\n",
        encoding="utf-8",
    )

    result = rows(report.day_csv(str(tmp_path), "2026-12-08"))

    assert result[1:] == [
        ["2026-12-08 10:00:00", "RIP", "legado.png", "legado.PRT", "30,00", "20,00", "3,00", "", ""],
        ["2026-12-08 10:02:00", "Impresso", "novo.PRT", "novo.PRT", "30,00", "20,00", "3,00", "ok", ""],
        ["2026-12-08 10:04:00", "RIP", "depois.png", "depois.PRT", "30,00", "20,00", "3,00", "ok", ""],
    ]


def test_leitura_preserva_primeiro_registro_sem_cabecalho(tmp_path):
    folder = tmp_path / "relatorios"
    folder.mkdir()
    path = folder / "2026-12.csv"
    path.write_text(
        "2026-12-08 10:00:00;RIP;primeiro.png;primeiro.PRT;30,00;20,00;3,00;ok\n"
        "2026-12-08 10:01:00;RIP;segundo.png;segundo.PRT;30,00;20,00;3,00;ok\n",
        encoding="utf-8",
    )

    result = rows(report.day_csv(str(tmp_path), "2026-12-08"))

    assert [row[2] for row in result[1:]] == ["primeiro.png", "segundo.png"]


@pytest.mark.parametrize("prefix", [b"\xef", b"\xef\xbb"])
def test_leitura_tolera_bom_utf8_parcial(tmp_path, prefix):
    folder = tmp_path / "relatorios"
    folder.mkdir()
    path = folder / "2026-12.csv"
    content = ";".join(report.HEADER) + "\r\n" + (
        "2026-12-08 10:00:00;RIP;parcial.png;parcial.PRT;1;2;3;ok\r\n"
    )
    path.write_bytes(prefix + content.encode("utf-8"))

    result = rows(report.day_csv(str(tmp_path), "2026-12-08"))

    assert result[1][2] == "parcial.png"


def test_leitura_limita_campos_csv_e_restaura_limite_global(tmp_path):
    folder = tmp_path / "relatorios"
    folder.mkdir()
    path = folder / "2026-12.csv"
    valid = "2026-12-08 10:00:00;RIP;antes.png;antes.PRT;30,00;20,00;3,00;ok\n"
    oversized = "2026-12-08 10:01:00;RIP;" + "x" * (report.CSV_MAX_FIELD_SIZE + 1) + ";a.PRT;1;1;1;ok\n"
    path.write_text(";".join(report.HEADER) + "\n" + valid + oversized, encoding="utf-8")
    original_limit = csv.field_size_limit()

    result = rows(report.day_csv(str(tmp_path), "2026-12-08"))

    assert result[1:] == [["2026-12-08 10:00:00", "RIP", "antes.png", "antes.PRT", "30,00", "20,00", "3,00", "ok", ""]]
    assert csv.field_size_limit() == original_limit


def test_leitura_usa_teto_proprio_mesmo_com_limite_global_menor(tmp_path, monkeypatch):
    folder = tmp_path / "relatorios"
    folder.mkdir()
    path = folder / "2026-12.csv"
    value = "x" * (report.CSV_MAX_FIELD_SIZE // 2)
    path.write_text(
        ";".join(report.HEADER) + "\n"
        + "2026-12-08 10:00:00;RIP;" + value + ";arte.PRT;1;1;1;ok\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(csv, "field_size_limit", _limited_csv_field_size(1024))

    result = rows(report.day_csv(str(tmp_path), "2026-12-08"))

    assert len(result) == 2
    assert result[1][2] == value
    assert csv.field_size_limit() == 1024


def _limited_csv_field_size(current_limit):
    def field_size_limit(new_limit=None):
        nonlocal current_limit
        if new_limit is None:
            return current_limit
        previous = current_limit
        current_limit = new_limit
        return previous

    return field_size_limit


def test_leitura_respeita_orcamento_total_e_preserva_linhas_completas(tmp_path, monkeypatch):
    folder = tmp_path / "relatorios"
    folder.mkdir()
    path = folder / "2026-12.csv"
    header = ";".join(report.HEADER) + "\n"
    valid = "2026-12-08 10:00:00;RIP;antes.png;antes.PRT;30,00;20,00;3,00;ok\n"
    later = "2026-12-08 10:01:00;RIP;depois.png;depois.PRT;30,00;20,00;3,00;ok\n"
    budget = len((header + valid).encode("utf-8"))
    # Bytes, não write_text: no Windows o modo texto grava \r\n e estoura o orçamento.
    path.write_bytes((header + valid + later).encode("utf-8"))
    monkeypatch.setattr(report, "CSV_MAX_READ_BYTES", budget)

    result = rows(report.day_csv(str(tmp_path), "2026-12-08"))

    assert result[1:] == [["2026-12-08 10:00:00", "RIP", "antes.png", "antes.PRT", "30,00", "20,00", "3,00", "ok", ""]]


def test_limite_total_que_corta_utf8_nao_perde_registro_previo(tmp_path, monkeypatch):
    folder = tmp_path / "relatorios"
    folder.mkdir()
    path = folder / "2026-12.csv"
    header = ";".join(report.HEADER) + "\n"
    valid = "2026-12-08 10:00:00;RIP;antes.png;antes.PRT;30,00;20,00;3,00;ok\n"
    later = "2026-12-08 10:01:00;RIP;arte-ç.png;depois.PRT;30,00;20,00;3,00;ok\n"
    budget = len((header + valid).encode("utf-8")) + 1
    # Bytes, não write_text: no Windows o modo texto grava \r\n e estoura o orçamento.
    path.write_bytes((header + valid + later).encode("utf-8"))
    monkeypatch.setattr(report, "CSV_MAX_READ_BYTES", budget)

    result = rows(report.day_csv(str(tmp_path), "2026-12-08"))

    assert len(result) == 2
    assert result[1][2] == "antes.png"


def test_limite_total_nao_aceita_prefixo_de_registro_completo_em_campos(tmp_path, monkeypatch):
    folder = tmp_path / "relatorios"
    folder.mkdir()
    path = folder / "2026-12.csv"
    header = ";".join(report.HEADER) + "\n"
    valid = "2026-12-08 10:00:00;RIP;antes.png;antes.PRT;30,00;20,00;3,00;ok\n"
    # O prefixo já tem oito campos, mas não contém o terminador do registro.
    # Sem a guarda, ele seria exportado como se fosse uma linha completa.
    partial = "2026-12-08 10:01:00;RIP;parcial.png;parcial.PRT;30,00;20,00;3,00;ok"
    raw = (header + valid + partial).encode("utf-8")
    path.write_bytes(raw)
    monkeypatch.setattr(report, "CSV_MAX_READ_BYTES", len(raw) - 1)

    result = rows(report.day_csv(str(tmp_path), "2026-12-08"))

    assert result[1:] == [["2026-12-08 10:00:00", "RIP", "antes.png", "antes.PRT",
                           "30,00", "20,00", "3,00", "ok", ""]]


def test_producao_gera_linhas(app, sample_png):
    from conftest import wait_for_job
    job = app.enqueue(sample_png, move_to_done=False)
    wait_for_job(job)
    name = os.path.basename(job["out"])
    app.mark_printed(name)
    app.reprint(name)
    table = rows(report.day_csv(app.home, time.strftime("%Y-%m-%d")))
    assert [row[1] for row in table[1:]] == ["RIP", "Impresso", "Reimpressão"]
    assert table[1][3] == name and float(table[1][4].replace(",", ".")) > 0


def test_falha_no_relatorio_nao_para_producao(app, monkeypatch):
    monkeypatch.setattr(report, "record", lambda *a, **k: (_ for _ in ()).throw(OSError("disco cheio")))
    app._report("RIP", "x.png")
    assert any("relatório não atualizado" in line for line in app.log_lines)


def test_endpoint(panel, app):  # noqa: F811
    app.tokens.add("r")
    assert request(panel, "/api/report?day=2026-12-08")[0] == 401
    status, body, headers = request(panel, "/api/report?day=2026-12-08", headers={"X-Token": "r"})
    assert status == 200 and headers["Content-Type"].startswith("text/csv")
    assert body.decode("utf-8").lstrip("﻿").startswith("Data e hora")
    assert headers["Content-Disposition"] == 'attachment; filename="autorip-2026-12-08.csv"'
    assert request(panel, "/api/report?day=ontem", headers={"X-Token": "r"})[0] == 400
    assert request(panel, "/api/report?day=2026-02-30", headers={"X-Token": "r"})[0] == 400
    # sem ?day= vale o dia do computador do AutoRIP, e o nome do arquivo diz qual foi
    import time
    status, _, headers = request(panel, "/api/report", headers={"X-Token": "r"})
    assert status == 200
    assert headers["Content-Disposition"] == f'attachment; filename="autorip-{time.strftime("%Y-%m-%d")}.csv"'


def test_erro_inesperado_em_get_vira_500_com_log(panel, app, monkeypatch):  # noqa: F811
    app.tokens.add("g")
    monkeypatch.setattr(app, "list_prints", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    status, body, _ = request(panel, "/api/prints", headers={"X-Token": "g"})
    assert status == 500 and b"log" in body
    assert any("falha em GET /api/prints" in line for line in app.log_lines)
    monkeypatch.setattr(app, "list_prints", lambda: (_ for _ in ()).throw(FileNotFoundError("x")))
    assert request(panel, "/api/prints", headers={"X-Token": "g"})[0] == 404


def test_nomes_nao_viram_formula_no_excel(tmp_path):
    report.record(str(tmp_path), "RIP", "=HYPERLINK(\"http://x\")", "+cmd.PRT", now=0)
    report.record(str(tmp_path), "RIP", "@soma\nlinha", "-1.PRT", now=0)
    report.record(str(tmp_path), "RIP", "  =1+1", "\n@SUM(1)", now=0, note=" \t+cmd")
    report.record(str(tmp_path), "RIP", "\ttexto", now=0)
    day = time.strftime("%Y-%m-%d", time.localtime(0))
    table = rows(report.day_csv(str(tmp_path), day))[1:]
    assert [row[2] for row in table] == ["'=HYPERLINK(\"http://x\")", "'@soma linha", "'  =1+1", "'\ttexto"]
    assert [row[3] for row in table] == ["'+cmd.PRT", "'-1.PRT", "' @SUM(1)", ""]
    assert table[2][7] == "' \t+cmd"


def test_exportacao_preserva_nomes_unicode_no_arquivo_e_no_endpoint(tmp_path, panel, app):  # noqa: F811
    """Nomes reais de arte não podem ser corrompidos ao baixar o relatório."""
    stamp = time.mktime((2026, 12, 10, 13, 0, 0, 0, 0, -1))
    name = "客户—ação-日本語-🎨.png"
    prt = "客户—ação-日本語-🎨.PRT"
    note = "Pedido São Paulo / 東京"
    report.record(str(tmp_path), "RIP", name, prt, 30, 20, 1.5, now=stamp, note=note)

    table = rows(report.day_csv(str(tmp_path), "2026-12-10"))

    assert table[1][2:] == [name, prt, "30,00", "20,00", "1,50", note, ""]

    report.record(app.home, "RIP", name, prt, now=stamp, note=note)
    app.tokens.add("unicode-report")
    status, body, headers = request(
        panel,
        "/api/report?day=2026-12-10",
        headers={"X-Token": "unicode-report"},
    )

    assert status == 200
    assert headers["Content-Type"].startswith("text/csv; charset=utf-8")
    decoded = body.decode("utf-8")
    assert decoded.count(name) == 1
    assert note in decoded


def test_impressos_movidos_pelo_agente_entram_no_relatorio(idle_app, sample_png):  # noqa: F811
    import shutil
    app = idle_app                                              # sem threads disputando a varredura
    folder = app.s.printed_folder
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "antigo.PRT"), "wb") as old:
        old.write(b"x")
    assert app._watch_printed(now=0.0) == 0                     # só memoriza
    job = app.enqueue(sample_png, move_to_done=False)
    drain(app)
    name = os.path.basename(job["out"])
    app.mark_printed(name)                                      # pelo painel: já registrado
    shutil.copyfile(os.path.join(folder, name), os.path.join(folder, "agente.PRT"))
    assert app._watch_printed(now=10.0) == 0                    # antes do intervalo
    assert app._watch_printed(now=100.0) == 0                   # visto uma vez: espera confirmar
    assert app._watch_printed(now=200.0) == 1
    events = [(row[1], row[2]) for row in rows(report.day_csv(app.home, time.strftime("%Y-%m-%d")))[1:]]
    assert ("Impresso (agente)", "agente.PRT") in events
    agent_row = next(row for row in rows(report.day_csv(app.home, time.strftime("%Y-%m-%d")))[1:]
                     if row[1] == "Impresso (agente)")
    assert float(agent_row[4].replace(",", ".")) > 0           # sem .meta.json: medidas do cabeçalho
    assert [e for e in events if e[0].startswith("Impresso")].count(("Impresso", name)) == 1
    assert ("Impresso (agente)", name) not in events            # sem duplicar o do painel
    assert app._watch_printed(now=300.0) == 0


def test_marcado_no_meio_da_varredura_nao_duplica(idle_app, sample_png):  # noqa: F811
    app = idle_app
    os.makedirs(app.s.printed_folder, exist_ok=True)
    app._watch_printed(now=0.0)
    job = app.enqueue(sample_png, move_to_done=False)
    drain(app)
    name = os.path.basename(job["out"])
    import shutil
    shutil.move(job["out"], os.path.join(app.s.printed_folder, name))  # aparece sem dono ainda
    assert app._watch_printed(now=100.0) == 0
    with app.lock:
        app._printed_by_panel.add(name)                         # o painel registra logo depois
    assert app._watch_printed(now=200.0) == 0
    events = [row[1] for row in rows(report.day_csv(app.home, time.strftime("%Y-%m-%d")))[1:]]
    assert "Impresso (agente)" not in events


def test_agente_leva_o_meta_orfao_junto(idle_app, sample_png):  # noqa: F811
    import shutil
    app = idle_app
    os.makedirs(app.s.printed_folder, exist_ok=True)
    app._watch_printed(now=0.0)
    job = app.enqueue(sample_png, move_to_done=False)
    drain(app)
    name = os.path.basename(job["out"])
    meta = job["out"] + ".meta.json"
    assert os.path.isfile(meta)
    shutil.move(job["out"], os.path.join(app.s.printed_folder, name))   # como o agente: só o .PRT
    app._watch_printed(now=100.0)
    assert app._watch_printed(now=200.0) == 1
    assert not os.path.exists(meta)
    assert os.path.isfile(os.path.join(app.s.printed_folder, name + ".meta.json"))
    assert app._read_output_metadata(os.path.join(app.s.printed_folder, name)) is not None


def test_meta_nao_e_adotado_se_o_prt_ainda_esta_na_saida(idle_app, sample_png):  # noqa: F811
    app = idle_app
    job = app.enqueue(sample_png, move_to_done=False)
    drain(app)
    name = os.path.basename(job["out"])
    os.makedirs(app.s.printed_folder, exist_ok=True)
    assert app._adopt_orphan_metadata(app.s.output_folder, app.s.printed_folder, name) is False
    assert os.path.isfile(job["out"] + ".meta.json")


def test_resumo_do_dia(tmp_path):
    home = str(tmp_path)
    now = time.mktime(time.strptime("2026-12-08 10:00", "%Y-%m-%d %H:%M"))
    report.record(home, "RIP", "a.png", "a.PRT", 50, 100, 3.2, now=now)
    report.record(home, "RIP", "b.png", "b.PRT", 50, 100, 3.2, now=now)
    report.record(home, "Impresso", "a.PRT", "a.PRT", 50, 100, now=now)
    report.record(home, "Impresso (agente)", "b.PRT", "b.PRT", 60, 50, now=now)
    report.record(home, "Impresso", "c.PRT", "c.PRT", None, None, now=now)     # sem medidas
    report.record(home, "Reimpressão", "a.PRT", "a-1.PRT", now=now)
    report.record(home, "RIP", "ontem.png", now=now - 86400)
    summary = report.day_summary(home, "2026-12-08")
    assert summary == dict(day="2026-12-08", rips=2, printed=3, reprints=1, errors=0, cancelled=0, film_m2=0.8, film_m=1.5, by_account={})
    assert report.day_summary(home, "2026-12-01")["rips"] == 0
    with pytest.raises(ValueError):
        report.day_summary(home, "../x")


def test_resumo_ignora_medidas_nao_finitas_e_area_com_overflow(tmp_path):
    home = str(tmp_path)
    now = time.mktime(time.strptime("2026-12-08 10:00", "%Y-%m-%d %H:%M"))
    report.record(home, "Impresso", "valido.PRT", "valido.PRT", 50, 100, now=now)
    report.record(home, "Impresso", "largura-infinita.PRT", "largura-infinita.PRT",
                  float("inf"), 100, now=now)
    report.record(home, "Impresso", "altura-infinita.PRT", "altura-infinita.PRT",
                  50, float("inf"), now=now)
    report.record(home, "Impresso", "nan.PRT", "nan.PRT", float("nan"), 100, now=now)
    report.record(home, "Impresso", "overflow.PRT", "overflow.PRT", 1e308, 1e308, now=now)

    summary = report.day_summary(home, "2026-12-08")

    assert summary["printed"] == 5
    assert summary["film_m2"] == 0.5


def test_endpoint_resumo(panel, app):  # noqa: F811
    app.tokens.add("s")
    assert request(panel, "/api/report/summary")[0] == 401
    status, body, _ = request(panel, "/api/report/summary", headers={"X-Token": "s"})
    import json
    data = json.loads(body)
    assert status == 200 and data["day"] == time.strftime("%Y-%m-%d") and data["rips"] >= 0
    assert request(panel, "/api/report/summary?day=x", headers={"X-Token": "s"})[0] == 400
    assert request(panel, "/api/report/summary?day=2026-02-30", headers={"X-Token": "s"})[0] == 400


def test_erro_e_cancelado_entram_no_relatorio(idle_app, sample_png):  # noqa: F811
    import shutil
    app = idle_app
    os.makedirs(app.processing_folder, exist_ok=True)
    broken = os.path.join(app.processing_folder, "quebrada.png")
    with open(broken, "wb") as handle:
        handle.write(b"\x89PNG\r\n\x1a\nlixo")
    app.enqueue(broken)
    ok = os.path.join(app.processing_folder, "boa.png")
    shutil.copyfile(sample_png, ok)
    job = app.enqueue(ok)
    app.control_job(job["id"], "cancel")
    gone = os.path.join(app.processing_folder, "sumiu.png")
    shutil.copyfile(sample_png, gone)
    app.enqueue(gone)
    os.remove(gone)                                             # some antes do worker: erro antes do RIP
    drain(app)
    events = [row[1] for row in rows(report.day_csv(app.home, time.strftime("%Y-%m-%d")))[1:]]
    assert events.count("Erro") == 2 and events.count("Cancelado") == 1
    summary = report.day_summary(app.home, time.strftime("%Y-%m-%d"))
    assert summary["errors"] == 2 and summary["cancelled"] == 1


def test_resumo_do_dia_por_conta(tmp_path):
    """Ciclo 62: o resumo separa RIPs e impressos por conta; linhas sem conta só entram no total."""
    home = str(tmp_path)
    now = time.mktime(time.strptime("2026-12-08 10:00", "%Y-%m-%d %H:%M"))
    report.record(home, "RIP", "a.png", "a.PRT", 50, 100, 3.2, now=now, operator="Thomas")
    report.record(home, "RIP", "b.png", "b.PRT", 50, 100, 3.2, now=now, operator="Gabriel")
    report.record(home, "RIP", "c.png", "c.PRT", 50, 100, 3.2, now=now, operator="Thomas")
    report.record(home, "Impresso", "a.PRT", "a.PRT", 50, 100, now=now, operator="Gabriel")
    report.record(home, "Erro", "d.png", now=now, operator="Jhonatan")          # erro não conta como produção
    report.record(home, "RIP", "e.png", now=now)                                  # sem conta (versão antiga)
    report.record(home, "RIP", "f.png", now=now, operator="=Formula")
    summary = report.day_summary(home, "2026-12-08")
    assert summary["rips"] == 5 and summary["printed"] == 1
    assert summary["by_account"] == {"=Formula": {"rips": 1, "printed": 0, "film_m": 0},
                                     "Gabriel": {"rips": 1, "printed": 1, "film_m": 1},
                                     "Thomas": {"rips": 2, "printed": 0, "film_m": 0}}


def test_linhas_antes_da_coluna_conta_continuam_no_relatorio(tmp_path):
    """Merge com o Manus: arquivos de 7 (antes de Observação) e 8 campos (antes de Conta) seguem válidos."""
    folder = tmp_path / "relatorios"
    folder.mkdir()
    (folder / "2026-12.csv").write_text(
        ";".join(report.HEADER[:8]) + "\n"
        "2026-12-08 10:00:00;RIP;sete.png;sete.PRT;30,00;20,00;3,00\n"
        "2026-12-08 10:01:00;RIP;oito.png;oito.PRT;30,00;20,00;3,00;pedido 12\n"
        "2026-12-08 10:02:00;RIP;nove.png;nove.PRT;30,00;20,00;3,00;;Gabriel\n",
        encoding="utf-8")
    result = rows(report.day_csv(str(tmp_path), "2026-12-08"))
    assert [row[2] for row in result[1:]] == ["sete.png", "oito.png", "nove.png"]
    assert all(len(row) == len(report.HEADER) for row in result)
    assert result[2][7:] == ["pedido 12", ""] and result[3][8] == "Gabriel"
    assert report.day_summary(str(tmp_path), "2026-12-08")["rips"] == 3
