"""Fila de impressão em ordem escolhida, resumo da fila, suspensão do Windows, filme por arte e artes guardadas."""
import os
import time

from PIL import Image
import pytest

from autorip import keep_awake, report, server


@pytest.fixture
def idle_app(app_home):
    class IdleApp(server.App):
        def _worker(self):
            pass

        def _watch(self):
            pass

    return IdleApp()


def put_prts(app, *names):
    art = os.path.join(app.home, "modelo.png")
    Image.new("RGBA", (40, 40), (200, 30, 30, 255)).save(art, dpi=(300, 300))
    model = os.path.join(app.home, "modelo.PRT")
    app.rip.process(art, model)
    with open(model, "rb") as source:
        content = source.read()
    start = time.time() - 100
    for index, name in enumerate(names):
        path = os.path.join(app.s.output_folder, name)
        with open(path, "wb") as target:
            target.write(content)
        os.utime(path, (start + index, start + index))


def order(app):
    folder = app.s.output_folder
    names = [name for name in os.listdir(folder) if name.lower().endswith(".prt")]
    return sorted(names, key=lambda name: os.stat(os.path.join(folder, name)).st_mtime_ns)


def test_imprimir_primeiro_passa_na_frente_do_painel_e_do_agente(idle_app):
    app = idle_app
    put_prts(app, "a.PRT", "b.PRT", "c.PRT")
    app.print_first("c.PRT")
    assert order(app) == ["c.PRT", "a.PRT", "b.PRT"]
    app.print_first("c.PRT")                             # já é a primeira: nada muda
    app.print_first("b.PRT")
    assert order(app) == ["b.PRT", "c.PRT", "a.PRT"]
    for name in ("nao-existe.PRT", ""):
        with pytest.raises((OSError, ValueError)):
            app.print_first(name)


def test_todos_impressos_so_leva_os_que_estavam_na_tela(idle_app):
    app = idle_app
    put_prts(app, "a.PRT", "b.PRT", "chegou-agora.PRT")
    assert app.mark_all_printed(["a.PRT", "b.PRT", "sumiu.PRT"]) == {"done": 2, "left": [], "gone": 1}      # outra tela já tinha dado baixa
    with pytest.raises(FileNotFoundError, match="a.PRT não está mais na fila de impressão"):
        app.mark_printed("a.PRT")
    with pytest.raises(FileNotFoundError, match="nunca.PRT não está mais no histórico de impressos"):
        app.reprint("nunca.PRT")
    assert order(app) == ["chegou-agora.PRT"]
    assert {"a.PRT", "b.PRT"} <= set(os.listdir(app.s.printed_folder))
    for wrong in ([], "a.PRT", [1], None, ["x"] * 501):
        with pytest.raises(ValueError):
            app.mark_all_printed(wrong)


def test_fila_avisa_uma_vez_quando_termina(app, monkeypatch):
    monkeypatch.setattr(server, "BATCH_IDLE_SECONDS", .3)
    for index in range(3):
        path = os.path.join(app.home, f"arte{index}.png")
        Image.new("RGBA", (60, 60), (200, 30, 30, 255)).save(path, dpi=(300, 300))
        app.enqueue(path, None)
    limit = time.monotonic() + 30
    while time.monotonic() < limit and (app.queue_done is None or any(j["status"] != "pronto" for j in app.jobs)):
        time.sleep(.02)
    assert app.queue_done["errors"] == 0 and app.queue_done["done"] == 3
    assert any("Fila terminada" in line for line in app.log_lines)


def test_uma_arte_so_nao_vira_resumo(idle_app):
    app = idle_app
    app._batch, app._batch_started = [{"status": "pronto"}], time.perf_counter() - 100
    app._close_batch()
    assert app._batch, "ainda trabalhando: o resumo espera"
    app._batch_finished = time.perf_counter() - 90
    app._close_batch()
    assert app.queue_done is None and app._batch == []


def test_windows_nao_suspende_com_trabalho_e_volta_depois(monkeypatch):
    calls = []
    monkeypatch.setattr(keep_awake, "_set_state", calls.append)
    awake = keep_awake.KeepAwake()
    awake.hold()
    awake.hold()
    awake.release()
    awake.release()
    assert calls == [0x80000001, 0x80000000], "um pedido para segurar e um para soltar, sem repetir"
    monkeypatch.setattr(keep_awake, "_set_state", lambda flags: (_ for _ in ()).throw(OSError()))
    with keep_awake.KeepAwake():
        pass                                                # sem a função do Windows, o RIP segue


def test_pasta_dentro_da_entrada_e_avisada_uma_vez(idle_app):
    app = idle_app
    pedido = os.path.join(app.s.hot_folder, "Pedido Ana")
    os.makedirs(pedido)
    os.makedirs(os.path.join(app.s.hot_folder, "vazia"))
    Image.new("RGB", (5, 5)).save(os.path.join(pedido, "a.png"))
    app.s.done_folder = os.path.join(app.s.hot_folder, "Prontas")          # pasta do próprio programa não conta
    os.makedirs(app.s.done_folder)
    Image.new("RGB", (5, 5)).save(os.path.join(app.s.done_folder, "a.png"))
    for now in (1000, 2000, 3000):
        app._check_unsupported_files(now=now)
    assert app.hot_subfolders == ["Pedido Ana"]
    assert sum("Pedido Ana" in line for line in app.log_lines) == 1


def test_filme_por_arte_para_cobrar(tmp_path):
    home, now = str(tmp_path), time.mktime(time.strptime("2026-12-08 10:00", "%Y-%m-%d %H:%M"))
    report.record(home, "Impresso", "camisa.PRT", "camisa.PRT", 50, 100, now=now, note="Ana")
    report.record(home, "Impresso (agente)", "camisa.PRT", "camisa.PRT", 50, 100, now=now, note="Ana")
    report.record(home, "Impresso", "logo.PRT", "logo.PRT", 58, 20, now=now)
    report.record(home, "RIP", "outra.png", "outra.PRT", 58, 90, now=now)
    lines = report.arts_csv(home, "2026-12", 20).lstrip("\ufeff").splitlines()
    assert lines[1:] == ["camisa;Ana;2;2,00;1,00;20,00;", "logo;;1;0,20;0,12;2,32;"]
    assert report.arts_csv(home, "2026-12-07").count("\n") == 1
    assert report.arts_csv(home, "2026-12-08").splitlines()[1] == "camisa;Ana;2;2,00;1,00;;"
    with pytest.raises(ValueError):
        report.arts_csv(home, "../segredo")


def test_guardar_na_entrada_exige_automatico_desligado(idle_app, tmp_path):
    app = idle_app
    art = tmp_path / "a.png"
    Image.new("RGB", (5, 5)).save(art)
    app.s.auto_mode = True
    with pytest.raises(ValueError, match="modo automático"):
        app._keep_in_hot_folder(str(art), "a.png")
    assert art.exists()
    app.s.auto_mode = False
    assert app._keep_in_hot_folder(str(art), "a.png") == {"kept": "a.png"}
    assert os.path.exists(os.path.join(app.s.hot_folder, "a.png")) and not app.jobs


def test_proximo_planejamento_comeca_com_o_mesmo_filme(idle_app):
    app = idle_app
    Image.new("RGB", (300, 300)).save(os.path.join(app.s.hot_folder, "a.png"), dpi=(300, 300))
    assert app.last_sheet() == {}
    app.plan_layout({"items": [{"name": "a.png"}], "sheet_width_cm": 30, "margin_cm": 0, "gap_cm": .5, "allow_rotation": True})
    expected = {"sheet_width_cm": 30, "margin_cm": 0, "gap_cm": .5, "allow_rotation": True, "trim": False}
    assert app.last_sheet() == expected
    path = os.path.join(app.home, server.LAST_SHEET_FILE)
    for broken in ("", "[]", '{"sheet_width_cm": "30"}', '{"sheet_width_cm": 0, "margin_cm": 0, "gap_cm": 0, "allow_rotation": true}'):
        with open(path, "w") as target:
            target.write(broken)
        assert app.last_sheet() == {}


def test_sobras_de_uma_queda_sao_apagadas_e_o_resto_fica(app_home):
    settings = server.Settings.load(str(app_home / "autorip.json")) if (app_home / "autorip.json").exists() else server.Settings()
    settings.output_folder, settings.hot_folder = str(app_home / "saida"), str(app_home / "entrada")
    processing = app_home / "entrada" / ".autorip_processing"
    processing.mkdir(parents=True)
    (app_home / "saida").mkdir()
    gone = [app_home / "saida" / ".arte 1.PRT.ab12cd_9.part", app_home / "saida" / ".reprint.abcd1234.part",
            processing / ".folha.abcd1234.part", processing / ".redo.abcd1234.part", app_home / "entrada" / ".trello.abcd1234.part"]
    kept = [app_home / "saida" / "arte 1.PRT", app_home / "saida" / "minha.part", app_home / "saida" / ".cliente.part",
            processing / "folha-2026-12-28-1010.png", app_home / "entrada" / "arte.PRT.abcd1234.part"]
    for path in gone + kept:
        path.write_bytes(b"x" * 1000)
    assert server.remove_leftovers(settings) == (5, 5000)
    assert not any(path.exists() for path in gone) and all(path.exists() for path in kept)


@pytest.mark.parametrize("auto", [False, True])
def test_queda_depois_de_pedir_o_rip_volta_na_largura_pedida(app_home, auto):
    """No modo manual a arte ficava presa na pasta interna; no automático, voltava no tamanho do arquivo."""
    class IdleApp(server.App):
        def _worker(self):
            pass

        def _watch(self):
            pass

    first = IdleApp()
    first.s.auto_mode = first.auto = auto
    Image.new("RGB", (300, 300)).save(os.path.join(first.s.hot_folder, "a.png"), dpi=(300, 300))
    first.enqueue_hot_file("a.png", "12.5")
    second = IdleApp()                                   # a energia caiu antes do RIP: nada foi avisado
    second.s.auto_mode = second.auto = auto
    second._scan_inputs()
    assert [job["name"] for job in second.jobs] == ["a.png"]
    item = second.job_controls[second.jobs[0]["id"]]["item"]
    assert item[2] == 12.5
    second._release_source(item[1])
    os.remove(item[1])                                   # terminou: o pedido guardado também sai
    second._scan_inputs()
    assert os.listdir(second.processing_folder) == []


def test_pedido_guardado_nao_vale_para_outro_arquivo(idle_app):
    app = idle_app
    app.s.auto_mode = app.auto = False
    path = os.path.join(app.processing_folder, "a.png")
    Image.new("RGB", (30, 30)).save(path)
    app._keep_request(path, 20.0, "Ana")
    assert app._read_request(path) == (20.0, "Ana")
    Image.new("RGB", (90, 90), "red").save(path)
    assert app._read_request(path) is None
    app._scan_inputs()
    assert app.jobs == []
    for broken in ("", "[]", '{"version": 1}'):
        with open(path + server.REQUEST_SUFFIX, "w") as target:
            target.write(broken)
        assert app._read_request(path) is None
