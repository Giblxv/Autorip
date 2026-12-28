"""Revisão manual do agente: o operador decide na janela, e uma queda no meio não deixa trabalho preso."""
import json
import logging
import threading
import time

import pytest

from agent import print_agent as core
from agent.service import AgentService, defaults

LOG = logging.getLogger("agente-revisao")


@pytest.fixture
def config_file(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "dados"))
    path = tmp_path / "print-agent.json"
    values = defaults(path)
    values.update(network_discovery=False, poll_seconds=.5, stable_seconds=.5, auto_print=True, dry_run=False,
                  printexp_exe="")
    path.write_text(json.dumps(values))
    return path


@pytest.fixture
def config(config_file):
    return core.Config.load(config_file)


def wait(condition, seconds=20):
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        if condition():
            return
        time.sleep(.02)
    pytest.fail("não aconteceu a tempo")


def job(config, name="arte.PRT", state="revisao_manual", content=b"prt"):
    path = config.output_folder / name
    path.write_bytes(content)
    store = core.State(config.state_db)
    try:
        store.set(path, core.sha256(path), state)
        return path, store.connection.execute("SELECT id FROM jobs WHERE filename=?", (name,)).fetchone()[0]
    finally:
        store.close()


def state_of(config, name="arte.PRT"):
    store = core.State(config.state_db)
    try:
        return store.connection.execute("SELECT state, error FROM jobs WHERE filename=?", (name,)).fetchone()
    finally:
        store.close()


def test_ja_foi_impresso_arquiva_sem_imprimir(config):
    path, job_id = job(config)
    path.with_name(path.name + ".meta.json").write_text("{}")
    assert "marcado como impresso" in core.resolve_review(config, job_id, True, LOG)
    assert not path.exists() and (config.printed_folder / "arte.PRT").exists()
    assert (config.printed_folder / "arte.PRT.meta.json").exists()
    assert state_of(config) == ("concluido", None)


def test_imprimir_de_novo_vira_pedido_novo(config):
    path, job_id = job(config)
    core.resolve_review(config, job_id, False, LOG)
    assert path.exists() and state_of(config) is None


def test_decisao_repetida_ou_sem_arquivo_e_recusada(config):
    path, job_id = job(config)
    path.unlink()
    with pytest.raises(ValueError, match="não está mais na pasta de saída"):
        core.resolve_review(config, job_id, False, LOG)
    core.resolve_review(config, job_id, True, LOG)
    for printed in (True, False):
        with pytest.raises(ValueError, match="não está mais em revisão"):
            core.resolve_review(config, job_id, printed, LOG)


@pytest.mark.parametrize("state,expected", [("carregando", "antes de pedir"), ("carregado", "não sabe se ela terminou"),
                                            ("impressao_solicitada", "não sabe se ela terminou")])
def test_queda_no_meio_vai_para_revisao_ao_reabrir(config, state, expected):
    path, _ = job(config, state=state)
    core.run(config, LOG, stop_event=(stop := threading.Event()), on_started=stop.set)
    assert state_of(config)[0] == "revisao_manual" and expected in state_of(config)[1]
    assert path.exists()


class Driver:
    printed = []

    def __init__(self, *args):
        pass

    def open_job(self, path):
        self.name = path.name

    def start_print(self):
        Driver.printed.append(self.name)

    def wait_confirmation(self):
        return True


def test_decisao_vale_com_o_monitoramento_ligado(config_file, config, monkeypatch):
    Driver.printed = []
    monkeypatch.setattr(core, "PrintExpDriver", Driver)
    path, job_id = job(config)
    service = AgentService(config_file)
    try:
        service.start()
        wait(lambda: service.snapshot()["status"] == "monitorando")
        time.sleep(1.5)                                          # o arquivo em revisão já foi visto e ignorado
        assert Driver.printed == []
        service.resolve(job_id, False)
        wait(lambda: Driver.printed == ["arte.PRT"])
        wait(lambda: not path.exists())
        wait(lambda: [row["state"] for row in service.snapshot()["jobs"]] == ["concluido"])
    finally:
        service.close()
        service.thread.join(20)


def test_pasta_de_rede_que_cai_nao_para_o_agente(config_file, config, monkeypatch):
    Driver.printed = []
    monkeypatch.setattr(core, "PrintExpDriver", Driver)
    folder, away = config.output_folder, config.output_folder.with_name("fora")
    service = AgentService(config_file)
    try:
        service.start()
        wait(lambda: service.snapshot()["status"] == "monitorando")
        folder.rename(away)
        wait(lambda: "não abre" in service.snapshot()["error"])
        time.sleep(1.2)
        state = service.snapshot()
        assert state["status"] == "monitorando"
        assert sum("não abre" in line for line in state["logs"]) == 1
        away.rename(folder)
        (folder / "volta.PRT").write_bytes(b"prt")
        wait(lambda: Driver.printed == ["volta.PRT"])
        assert service.snapshot()["error"] == ""
    finally:
        service.close()
        service.thread.join(20)


def test_mensagens_da_revisao_sem_nome_de_erro_em_ingles():
    assert core.review_message(TimeoutError("O PrintExp não confirmou.")) == "O PrintExp não confirmou."
    assert "disco está cheio" in core.review_message(OSError(28, "No space left on device"))
    assert core.review_message(KeyError("x")).startswith("KeyError")
