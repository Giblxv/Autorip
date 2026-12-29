"""Pasta fora do ar, configuração danificada, registro em disco, avisos da arte e ações em lote."""
import json
import os
import threading
import time

from PIL import Image
import pytest

from autorip import config_recovery, server
from autorip.config import Settings
from autorip.event_log import EventLog


def art(path, size=(60, 40), mode="RGBA", dpi=300, color=(200, 30, 60, 255), clear=True):
    image = Image.new(mode, size, color[:len(mode)])
    if mode == "RGBA" and clear:
        image.paste((0, 0, 0, 0), (0, 0, 10, 10))
    image.save(path, dpi=(dpi, dpi))
    return path


@pytest.fixture
def idle_app(app_home):
    class IdleApp(server.App):
        def _worker(self):
            pass

        def _watch(self):
            pass

    return IdleApp()


def wait(condition, seconds=20):
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        if condition():
            return
        time.sleep(.02)
    pytest.fail("não aconteceu a tempo")


def unreachable(tmp_path, name):
    """Uma pasta que não abre nem pode ser criada: o caminho passa por dentro de um arquivo."""
    blocker = tmp_path / name
    blocker.write_text("unidade desconectada")
    return blocker, blocker / "pasta"


# ---- configuração danificada ----
@pytest.mark.parametrize("damage", [b"", b'{"dpi_x": ', b"\xff\xfe\x00lixo", b"[1, 2]", b'{"dpi_x": -5}'])
def test_configuracao_danificada_volta_da_copia(tmp_path, damage):
    path = str(tmp_path / "autorip.json")
    settings = Settings(brand_name="Estampa Boa", white_density=.7)
    settings.canonicalize_folders(str(tmp_path))
    settings.save(path)
    config_recovery.keep_copy(path)
    with open(path, "wb") as target:
        target.write(damage)
    loaded, notice = config_recovery.load_settings(path, base=str(tmp_path))
    assert (loaded.brand_name, loaded.white_density) == ("Estampa Boa", .7) and "cópia boa" in notice
    assert Settings.load(path, base=str(tmp_path)).brand_name == "Estampa Boa"
    kept = [item for item in tmp_path.iterdir() if ".danificado-" in item.name]
    assert len(kept) == 1 and kept[0].read_bytes() == damage
    assert config_recovery.load_settings(path, base=str(tmp_path))[1] == "", "o aviso sai uma vez"


def test_sem_copia_abre_com_automatico_desligado(tmp_path):
    path = str(tmp_path / "autorip.json")
    with open(path, "w") as target:
        target.write("{quebrado")
    loaded, notice = config_recovery.load_settings(path, base=str(tmp_path))
    assert loaded.auto_mode is False and "perfil ICC" in notice
    assert json.loads(open(path, encoding="utf-8").read())["auto_mode"] is False


def test_copia_acompanha_cada_salvamento_e_nao_e_publica(app):
    app.apply_settings({"brand_name": "Nova Marca"})
    copy = app.cfg_path + config_recovery.COPY_SUFFIX
    assert json.loads(open(copy, encoding="utf-8").read())["brand_name"] == "Nova Marca"
    if os.name != "nt":
        assert os.stat(copy).st_mode & 0o077 == 0


# ---- registro em disco ----
def test_registro_em_disco_tem_data_roda_e_nunca_falha(tmp_path):
    log = EventLog(str(tmp_path), max_bytes=200)
    for index in range(12):
        log.write(f"linha {index}\ncom quebra 🎉", now=1_700_000_000 + index)
    text = log.text()
    assert "linha 11 com quebra 🎉" in text and text.splitlines()[-1].startswith("2023-11-1")
    assert os.path.getsize(tmp_path / "registro.log") < 400 and (tmp_path / "registro.log.1").exists()
    assert log.tail(1)[0].endswith("linha 11 com quebra 🎉")
    broken = EventLog(str(tmp_path / "nao" / "existe"))
    broken.write("sem disco")
    assert broken.text() == ""


def test_log_do_painel_vai_para_o_disco_e_para_o_diagnostico(app):
    app.log("evento de ontem com fulano@exemplo.com")
    assert "evento de ontem com fulano@exemplo.com" in app.events.text()
    saved = app.diagnostics()["log_file"]
    assert any("evento de ontem" in line for line in saved) and not any("fulano@" in line for line in saved)


def test_falha_repetida_ocupa_uma_linha(app):
    before = len(app.log_lines)
    for _ in range(50):
        app._log_failure("ao observar a pasta de teste", OSError(5, "I/O error"))
    app._log_failure("ao observar a pasta de teste", None)
    app._log_failure("ao observar a pasta de teste", None)
    lines = app.log_lines[before:]
    assert sum("pasta de teste" in line for line in lines) == 2
    assert any("Voltou ao normal" in line for line in lines)


# ---- pasta fora do ar ----
def test_saida_fora_do_ar_segura_a_fila_e_volta_sozinha(app, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "OUTPUT_RETRY_SECONDS", .05)
    blocker, folder = unreachable(tmp_path, "unidade-e")
    with app.settings_lock:
        app.s.output_folder = str(folder)
    app._folder_check_at = 0
    problems = app._check_folders()
    assert [item["key"] for item in problems] == ["output_folder"]
    source = art(tmp_path / "camisa.png")
    job = app.enqueue(str(source), move_to_done=False)
    wait(lambda: job.get("waiting_output"))
    assert job["status"] == "fila" and "pasta de saída" in job["error"]
    time.sleep(.3)
    assert sum("espera a pasta de saída" in line for line in app.log_lines) == 1
    blocker.unlink()                                            # o pen drive voltou
    wait(lambda: job["status"] == "pronto")
    assert os.path.isfile(job["out"]) and not job["error"]
    app._folder_check_at = 0
    assert app._check_folders() == [] and any("saída voltou" in line for line in app.log_lines)


def test_cancelar_funciona_enquanto_espera_a_saida(app, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "OUTPUT_RETRY_SECONDS", .05)
    _blocker, folder = unreachable(tmp_path, "unidade-f")
    with app.settings_lock:
        app.s.output_folder = str(folder)
    jobs = [app.enqueue(str(art(tmp_path / f"{name}.png")), move_to_done=False) for name in "ab"]
    wait(lambda: jobs[0].get("waiting_output"))
    app.control_job(jobs[0]["id"], "cancel")
    wait(lambda: jobs[0]["status"] == "cancelado")
    wait(lambda: jobs[1].get("waiting_output"))
    app.control_job(jobs[1]["id"], "cancel")
    wait(lambda: jobs[1]["status"] == "cancelado")


def test_entrada_fora_do_ar_nao_impede_abrir(tmp_path, monkeypatch):
    home = tmp_path / "casa"
    home.mkdir()
    monkeypatch.setenv("AUTORIP_HOME", str(home))
    monkeypatch.setattr(server, "DIRECT_CLOSING", False)     # outro teste pode ter fechado a janela antes
    blocker, folder = unreachable(tmp_path, "rede")
    settings = Settings()
    settings.canonicalize_folders(str(home))
    settings.hot_folder = str(folder)
    settings.save(str(home / "autorip.json"))
    thread = threading.Thread(target=server.serve, kwargs=dict(port=18841, open_browser=False), daemon=True)
    thread.start()
    try:
        wait(lambda: server.HTTP_SERVER is not None)
        running = server.APP
        assert [item["key"] for item in running.folder_problems] == ["hot_folder"]
        assert running._locks_missing == {"hot_folder"} and not running._watch_locks
        blocker.unlink()
        running._folder_check_at = 0
        assert running._check_folders() == [] or running.folder_problems == []
        wait(lambda: running._watch_locks)
        assert not running._locks_missing and folder.is_dir()
    finally:
        server.shutdown_server()
        thread.join(20)


# ---- avisos da arte ----
def test_arte_sem_transparencia_e_com_pouca_resolucao_avisa(app, tmp_path):
    flat = app.enqueue(str(art(tmp_path / "fundo.png", mode="RGB")), move_to_done=False)
    solid = app.enqueue(str(art(tmp_path / "cheia.png", clear=False)), move_to_done=False)
    stretched = app.enqueue(str(art(tmp_path / "pequena.png")), width_cm=4, move_to_done=False)
    good = app.enqueue(str(art(tmp_path / "boa.png")), move_to_done=False)
    wait(lambda: all(job["status"] == "pronto" for job in (flat, solid, stretched, good)))
    assert "transparência" in flat["warnings"][0] and flat["size"]["opaque"] is True
    assert "transparência" in solid["warnings"][0]
    assert stretched["warnings"] == ["resolução baixa no tamanho impresso (38 dpi): pode sair serrilhada"]
    assert stretched["size"]["print_dpi"] == pytest.approx(38.1)
    assert "warnings" not in good and good["size"]["print_dpi"] == pytest.approx(300, abs=1)


def test_sem_branco_o_fundo_nao_gera_aviso():
    assert server.art_warnings({"opaque": True, "print_dpi": 300}, white=False) == []
    assert server.art_warnings({}) == []


# ---- lote e limpeza ----
def test_lote_da_entrada_e_dos_erros(idle_app):
    app = idle_app
    for name in ("b.png", "a.png", "c.png"):
        art(os.path.join(app.s.hot_folder, name))
    result = app.enqueue_all_hot("5")
    assert result == {"added": 3, "left": 0}
    assert [job["name"] for job in app.jobs] == ["a.png", "b.png", "c.png"]
    assert all(app.job_controls[job["id"]]["item"][2] == 5 for job in app.jobs)
    for name in ("x.png", "y.png"):
        art(os.path.join(app.s.error_folder, name))
    assert app.enqueue_all_errors()["added"] == 2 and app.list_error_files() == []


def test_lote_para_na_fila_cheia(idle_app, monkeypatch):
    app = idle_app
    monkeypatch.setattr(server, "MAX_PENDING_JOBS", 2)
    for index in range(5):
        art(os.path.join(app.s.hot_folder, f"{index}.png"))
    assert app.enqueue_all_hot() == {"added": 2, "left": 3}
    assert len([name for name in os.listdir(app.s.hot_folder) if name.endswith(".png")]) == 3


def test_limpar_terminados_preserva_quem_esta_na_fila(idle_app, tmp_path):
    app = idle_app
    waiting = app.enqueue(str(art(tmp_path / "espera.png")), move_to_done=False)
    app.jobs += [{"id": name, "name": name, "status": status}
                 for name, status in (("p", "pronto"), ("e", "erro"), ("c", "cancelado"))]
    assert app.clear_finished() == {"removed": 3}
    assert app.jobs == [waiting]


def test_refazer_sem_espaco_avisa_antes_de_copiar(idle_app, monkeypatch):
    app = idle_app
    art(os.path.join(app.s.done_folder, "grande.png"))
    monkeypatch.setattr(server.shutil, "disk_usage", lambda folder: type("U", (), {"free": 1024})())
    with pytest.raises(server.InsufficientStorageError, match="Falta espaço para copiar grande.png"):
        app.redo_done_file("grande.png")
    assert not [name for name in os.listdir(app.processing_folder) if name.startswith(".redo")]


def test_saida_que_cai_no_meio_do_rip_recomeca_sem_erro(app, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "OUTPUT_RETRY_SECONDS", .05)
    folder, away = tmp_path / "out", tmp_path / "fora"
    process, dropped = app.rip.process, []

    def drop_once(*args, **kwargs):
        if not dropped:
            dropped.append(True)
            folder.rename(away)
            folder.write_text("unidade desconectada")
            raise FileNotFoundError(2, "No such file or directory", str(folder / "camisa.PRT"))
        return process(*args, **kwargs)

    monkeypatch.setattr(app.rip, "process", drop_once)
    job = app.enqueue(str(art(tmp_path / "camisa.png")))
    wait(lambda: job.get("waiting_output"))
    assert job["status"] == "fila" and not os.listdir(app.s.error_folder)
    folder.unlink()
    away.rename(folder)
    wait(lambda: job["status"] == "pronto")
    assert not job["error"] and os.listdir(app.s.done_folder) and not os.listdir(app.s.error_folder)


def test_largura_errada_no_lote_e_recusada_inteira(idle_app):
    art(os.path.join(idle_app.s.error_folder, "x.png"))
    for batch in (idle_app.enqueue_all_errors, idle_app.enqueue_all_hot):
        with pytest.raises(ValueError):
            batch("abc")
