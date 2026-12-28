"""Uma falha do disco ou inesperada vira frase útil e nunca derruba a fila."""
import errno
import json
import os
import re
from pathlib import Path

import pytest

from autorip import server
from autorip.os_errors import operator_os_error
from conftest import wait_for_job
from test_server import panel, request  # noqa: F401 - fixture


@pytest.mark.parametrize("code, filename, expected", [
    (errno.ENOSPC, "/saida/arte.PRT", "disco está cheio"),
    (errno.EACCES, r"C:\Saida\arte.PRT", "“arte.PRT”"),
    (errno.ENOENT, "/entrada/camisa.png", "“camisa.png” não foi encontrado"),
    (errno.EHOSTUNREACH, None, "pasta de rede"),
])
def test_falha_do_sistema_em_portugues_e_sem_caminho_interno(code, filename, expected):
    message = operator_os_error(OSError(code, os.strerror(code), filename))
    assert expected in message
    assert "/saida" not in message and "C:\\" not in message and "Errno" not in message


@pytest.mark.parametrize("winerror, expected", [
    (32, "aberto em outro programa"), (112, "disco está cheio"), (53, "pasta de rede"), (21, "pendrive"), (5, "Sem permissão")])
def test_codigos_do_windows(winerror, expected):
    error = OSError(errno.EACCES, "The process cannot access the file", "arte.PRT")
    error.winerror = winerror
    assert expected in operator_os_error(error)


def test_mensagens_proprias_nao_sao_trocadas():
    assert operator_os_error(FileNotFoundError("Nenhuma atualização pronta para instalar.")) is None
    assert operator_os_error(ValueError("largura")) is None
    assert "memória" in operator_os_error(MemoryError())


def test_rip_com_disco_cheio_diz_o_que_fazer(app, sample_png, monkeypatch):
    monkeypatch.setattr(app.rip, "process", lambda *a, **k: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space left", "x.part")))
    job = app.enqueue(sample_png, move_to_done=False)
    wait_for_job(job)
    assert job["status"] == "erro" and job["error"] == "O disco está cheio. Libere espaço e tente de novo."


def fail_once(original):
    calls = []

    def run(self, *args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise ValueError("arte recusada")
        return original(self, *args, **kwargs)
    return run


@pytest.mark.parametrize("step, published", [("_note_retry_width", False), ("_thumb", True)])
def test_falha_inesperada_nao_para_a_fila(app, sample_png, tmp_path, monkeypatch, step, published):
    if not published:
        monkeypatch.setattr(server.Rip, "process", fail_once(server.Rip.process))
    original, calls = getattr(server.App, step), []

    def broken(self, *args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise RuntimeError("defeito novo")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(server.App, step, broken)
    art = tmp_path / "primeira.png"
    art.write_bytes(Path(sample_png).read_bytes())
    first = app.enqueue(str(art))
    wait_for_job(first)
    other = tmp_path / "segunda.png"
    other.write_bytes(Path(sample_png).read_bytes())
    second = app.enqueue(str(other), move_to_done=False)
    wait_for_job(second)
    if published:                                       # o PRT saiu: dizer "erro" faria imprimir duas vezes
        assert first["status"] == "pronto" and os.path.isfile(first["out"])
    else:
        assert first["status"] == "erro" and "reabra o AutoRIP" in first["error"]
    assert second["status"] == "pronto"
    assert any("a fila continua" in line for line in app.log_lines)
    assert not app.job_controls and not app.queued_sources


def test_api_devolve_a_falha_explicada(panel, app, monkeypatch):  # noqa: F811
    app.tokens.add("t")
    error = OSError(errno.EACCES, "denied", "/segredo/pasta/arte.PRT")
    monkeypatch.setattr(app, "mark_printed", lambda *_: (_ for _ in ()).throw(error))
    status, body, _ = request(panel, "/api/prints/printed", "POST", b'{"name":"arte.PRT"}', {"X-Token": "t"})
    assert status == 500
    message = json.loads(body)["error"]
    assert "“arte.PRT”" in message and "/segredo" not in message


def test_registro_do_exe_aceita_qualquer_nome_e_tem_tamanho_limitado(tmp_path, monkeypatch):
    path = tmp_path / "autorip.log"
    with server.open_log(str(path)) as log:
        log.write("ERRO camisa 🎽 \ud83d.png\n")
    assert "camisa 🎽" in path.read_text(encoding="utf-8")
    monkeypatch.setattr(server, "MAX_LOG_BYTES", 10)
    with server.open_log(str(path)) as log:
        log.write("novo\n")
    assert path.read_text(encoding="utf-8") == "novo\n"
    assert "camisa" in (tmp_path / "autorip.log.1").read_text(encoding="utf-8")


def test_atualizacao_espera_recebimento_e_envio(app, monkeypatch):
    app.update_offer = {"version": "9.9.9"}
    monkeypatch.setattr(server.updater, "install_staged", lambda *a, **k: pytest.fail("não pode instalar agora"))
    with app._reserve_admission():
        with pytest.raises(server.UpdateBusyError, match="sendo recebida"):
            app.install_update()
    with app.printexp_send_lock:
        with pytest.raises(server.UpdateBusyError, match="enviado ao PrintExp"):
            app.install_update()


def test_instalacao_do_zero_apaga_todo_estado_que_o_programa_grava():
    root = Path(server.__file__).parent
    installer = (root.parent / "installer.iss").read_text(encoding="utf-8")
    body = installer.split("procedure WipeConfigFiles;")[1].split("\nend;")[0]
    wiped = re.findall(r"Names\[(\d+)\] := '([^']+)'", body)
    assert [int(index) for index, _ in wiped] == list(range(len(wiped)))
    assert f"SetArrayLength(Names, {len(wiped)})" in body
    names = {name for _, name in wiped}
    source = "\n".join(path.read_text(encoding="utf-8") for path in root.glob("*.py"))
    written = set(re.findall(r'"([a-z_]+\.json)"', source)) - {"native-smoke.json"}
    assert written <= names, sorted(written - names)
    assert {"accounts.json", r"brand\logo.png", r"brand\watermark.png"} <= names
