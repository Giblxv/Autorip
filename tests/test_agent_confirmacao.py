"""O agente só diz "impresso" com um aviso novo do PrintExp e reconhece um pedido novo do mesmo arquivo."""
from collections import deque
import json
import logging
import sqlite3
from types import SimpleNamespace

import pytest

from agent import print_agent as core
from agent.service import defaults
from autorip.journal import write_output_metadata

LOG = logging.getLogger("agente-confirmacao")


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    path = tmp_path / "print-agent.json"
    values = defaults(path)
    values.update(network_discovery=False, poll_seconds=.5, stable_seconds=.5, auto_print=True, dry_run=False)
    path.write_text(json.dumps(values))
    config = core.Config.load(path)
    config.stable_seconds = 0
    return config


def screen_driver(monkeypatch, screens, job="arte.PRT"):
    """Driver real sobre uma tela simulada: uma lista de textos por leitura."""
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(core, "time", SimpleNamespace(
        monotonic=lambda: clock.now, sleep=lambda seconds: setattr(clock, "now", clock.now + seconds)))
    monkeypatch.setattr(core, "send_keys", lambda keys: None, raising=False)
    driver = object.__new__(core.PrintExpDriver)
    driver.config = SimpleNamespace(
        confirm_timeout=20, print_hotkey="^p",
        confirmation_regexes=core.Config.__dataclass_fields__["confirmation_regexes"].default)
    driver.log, driver._job_name = LOG, job
    driver.window = SimpleNamespace(set_focus=lambda: None)
    pending = deque(screens)
    driver._visible_texts = lambda: pending.popleft() if len(pending) > 1 else pending[0]
    driver.start_print()
    return driver


FIXED = ["PrintExp", "Printed", "Error log"]


@pytest.mark.parametrize("screens", [
    [FIXED],                                                  # rótulos fixos, nada aconteceu
    [FIXED, FIXED + ["Printed 35%"], FIXED + ["Printed 99.9%"]],
    [FIXED, FIXED + ["Impresso 2/5"], FIXED + ["Impresso 4 de 5"]],
    [FIXED, FIXED + ["antiga.PRT Print completed"]],          # outro trabalho
])
def test_rotulo_fixo_andamento_e_outro_arquivo_nao_confirmam(monkeypatch, screens):
    driver = screen_driver(monkeypatch, screens)
    with pytest.raises(TimeoutError):
        driver.wait_confirmation()


@pytest.mark.parametrize("final", [
    ["Print completed"], ["arte.PRT Printed"], ["Printed 100%"], ["Impresso 5/5"], ["Print completed, 0 errors"],
    ["Printed"],                                             # um segundo aviso igual ao rótulo
])
def test_aviso_novo_confirma(monkeypatch, final):
    driver = screen_driver(monkeypatch, [FIXED, FIXED + ["Printing 40%"], FIXED + final])
    assert driver.wait_confirmation() is True


def test_rotulo_que_some_e_volta_conta_como_aviso_novo(monkeypatch):
    driver = screen_driver(monkeypatch, [["Printed"], ["Printing 10%"], ["Printed"]])
    assert driver.wait_confirmation() is True


def test_erro_novo_interrompe_mesmo_com_rotulo_error_log_fixo(monkeypatch):
    driver = screen_driver(monkeypatch, [FIXED, FIXED + ["Head error 12"]])
    with pytest.raises(RuntimeError, match="Head error 12"):
        driver.wait_confirmation()


def test_leitura_incompleta_da_tela_nao_faz_o_rotulo_fixo_parecer_novo(monkeypatch):
    driver = screen_driver(monkeypatch, [FIXED])
    reads = deque([True, False])

    def visible():
        driver._partial = reads.popleft() if reads else False
        return ["PrintExp"] if driver._partial else FIXED

    driver._visible_texts = visible
    with pytest.raises(TimeoutError):
        driver.wait_confirmation()


def test_sem_ler_a_tela_nao_envia_a_impressao(monkeypatch):
    sent = []
    driver = screen_driver(monkeypatch, [FIXED])
    monkeypatch.setattr(core, "send_keys", sent.append)
    driver.window.descendants = lambda: (_ for _ in ()).throw(RuntimeError("UIA"))
    driver.window.window_text = lambda: "PrintExp"
    del driver._visible_texts
    with pytest.raises(RuntimeError, match="não foi enviada"):
        driver.start_print()
    assert sent == []


class Printer:
    def __init__(self):
        self.printed = []

    def open_job(self, path):
        self.printed.append(path.name)

    def start_print(self):
        pass

    def wait_confirmation(self):
        return True


def publish(config, content=b"mesma arte", **extra):
    path = config.output_folder / "arte.PRT"
    path.write_bytes(content)
    write_output_metadata(str(path), {"width_cm": 10}, **extra)
    return path


def test_mesma_arte_refeita_imprime_de_novo_e_repeticao_do_mesmo_pedido_nao(config):
    state, printer = core.State(config.state_db), Printer()
    path = publish(config)
    request = path.with_name("arte.PRT.meta.json").read_text()
    core.process(path, config, state, printer, LOG)
    core.process(publish(config), config, state, printer, LOG)
    assert printer.printed == ["arte.PRT"] * 2

    path.write_bytes(b"mesma arte")                          # o mesmo pedido, por uma falha antes de mover
    path.with_name("arte.PRT.meta.json").write_text(json.loads(request) and json.dumps(
        {"print_id": state.print_id_for("arte.PRT", core.sha256(path))}))
    core.process(path, config, state, printer, LOG)
    assert printer.printed == ["arte.PRT"] * 2
    state.close()


def test_recuperar_o_sidecar_nao_vira_um_pedido_novo(config):
    path = publish(config)
    sidecar = path.with_name("arte.PRT.meta.json")
    first = json.loads(sidecar.read_text())["print_id"]
    write_output_metadata(str(path), {"width_cm": 10}, recovering=True)
    assert json.loads(sidecar.read_text())["print_id"] == first
    write_output_metadata(str(path), {"width_cm": 10})
    assert json.loads(sidecar.read_text())["print_id"] != first


def test_sem_identificador_vale_a_regra_antiga(config):
    state, printer = core.State(config.state_db), Printer()
    path = config.output_folder / "arte.PRT"
    for _ in range(2):
        path.write_bytes(b"mesma arte")
        core.process(path, config, state, printer, LOG)
    assert printer.printed == ["arte.PRT"]
    # O .meta.json que chegou atrasado não transforma o trabalho já impresso em pedido novo.
    write_output_metadata(str(path), {"width_cm": 10})
    core.process(path, config, state, printer, LOG)
    assert printer.printed == ["arte.PRT"]
    state.close()


@pytest.mark.parametrize("content", ["{", "[]", '{"print_id": 7}', '{"print_id": "../../x"}', '{"print_id": ""}'])
def test_identificador_invalido_e_ignorado(config, content):
    path = config.output_folder / "arte.PRT"
    path.with_name("arte.PRT.meta.json").write_text(content)
    assert core.print_request_id(path) is None


def test_banco_da_versao_anterior_e_aproveitado(config):
    connection = sqlite3.connect(config.state_db)
    connection.execute("""CREATE TABLE jobs (id INTEGER PRIMARY KEY, filename TEXT NOT NULL, path TEXT NOT NULL,
        sha256 TEXT NOT NULL, state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, error TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(filename, sha256))""")
    path = publish(config)
    connection.execute("INSERT INTO jobs(filename,path,sha256,state) VALUES(?,?,?,'concluido')",
                       (path.name, str(path), core.sha256(path)))
    connection.commit()
    connection.close()
    state, printer = core.State(config.state_db), Printer()
    core.process(path, config, state, printer, LOG)
    assert printer.printed == ["arte.PRT"]
    state.close()


def test_arquivo_preso_pelo_printexp_e_movido_na_nova_tentativa(config, monkeypatch):
    state, printer, attempts = core.State(config.state_db), Printer(), []
    original = core.move_unique
    monkeypatch.setattr(core, "MOVE_RETRY_SECONDS", 0)

    def locked(source, folder):
        attempts.append(source)
        if len(attempts) < 3:
            raise PermissionError(13, "em uso")
        return original(source, folder)

    monkeypatch.setattr(core, "move_unique", locked)
    path = publish(config)
    digest = core.sha256(path)
    core.process(path, config, state, printer, LOG)
    assert (config.printed_folder / "arte.PRT").is_file()
    assert state.state_for("arte.PRT", digest) == "concluido"
    state.close()


def test_impresso_que_nao_pode_ser_movido_pede_para_nao_reimprimir(config, monkeypatch):
    state, printer = core.State(config.state_db), Printer()
    monkeypatch.setattr(core, "MOVE_RETRY_SECONDS", 0)
    monkeypatch.setattr(core, "move_unique", lambda *_: (_ for _ in ()).throw(PermissionError(13, "em uso")))
    path = publish(config)
    core.process(path, config, state, printer, LOG)
    core.process(path, config, state, printer, LOG)
    error = state.connection.execute("SELECT state,error FROM jobs").fetchone()
    assert error[0] == "revisao_manual" and "Já foi impresso" in error[1] and "não imprima de novo" in error[1]
    assert printer.printed == ["arte.PRT"]
    state.close()


class Scans:
    def __init__(self, scans):
        self.scans, self.ticks = scans, 0

    def is_set(self):
        return self.ticks >= self.scans

    def wait(self, _seconds):
        self.ticks += 1
        return self.is_set()


def test_impressao_automatica_nao_rele_arquivo_resolvido_a_cada_varredura(config, monkeypatch):
    printer, hashed = Printer(), []
    original = core.sha256
    monkeypatch.setattr(core, "MOVE_RETRY_SECONDS", 0)
    monkeypatch.setattr(core, "PrintExpDriver", lambda *_: printer)
    monkeypatch.setattr(core, "move_unique", lambda *_: (_ for _ in ()).throw(PermissionError(13, "em uso")))
    monkeypatch.setattr(core, "sha256", lambda path, stop=None: hashed.append(path.name) or original(path, stop))
    publish(config)
    core.run(config, LOG, stop_event=Scans(6))
    assert hashed == ["arte.PRT"] and printer.printed == ["arte.PRT"]


def test_registro_do_agente_tem_tamanho_limitado(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "LOG_MAX_BYTES", 2000)
    handler = core.file_handler(tmp_path / "agente.log")
    try:
        for index in range(900):
            handler.emit(logging.makeLogRecord({"msg": f"linha {index} çã"}))
    finally:
        handler.close()
    files = sorted(item.name for item in tmp_path.iterdir())
    assert files == ["agente.log"] + [f"agente.log.{n}" for n in range(1, core.LOG_BACKUPS + 1)]
    assert all(item.stat().st_size <= 2000 for item in tmp_path.iterdir())
