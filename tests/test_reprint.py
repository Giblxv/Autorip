"""Histórico de impressos e reimpressão sem sobrescrever a fila."""
import json
import os
import time

import pytest

from test_server import panel, request  # noqa: F401 - fixture


def _rip(app, sample_png):
    job = app.enqueue(sample_png, move_to_done=False)
    from conftest import wait_for_job
    wait_for_job(job)
    assert job["status"] == "pronto"
    return os.path.basename(job["out"])


def test_reimprimir_volta_copia_para_a_fila(app, sample_png):
    name = _rip(app, sample_png)
    app.mark_printed(name)
    assert app.list_prints() == []
    history = app.list_printed()
    assert [item["name"] for item in history] == [name] and history[0]["width_cm"] > 0
    printed = os.path.join(app.s.printed_folder, name)
    before = time.time()
    result = app.reprint(name)
    copy = os.path.join(app.s.output_folder, result["name"])
    with open(printed, "rb") as a, open(copy, "rb") as b:
        assert a.read() == b.read()
    assert os.stat(copy).st_ino != os.stat(printed).st_ino          # cópia, não hard link
    assert os.path.getmtime(copy) >= before - 1                    # entra no fim da fila
    assert os.path.isfile(printed)                                 # histórico preservado
    assert [item["name"] for item in app.list_prints()] == [result["name"]]
    assert not [n for n in os.listdir(app.s.output_folder) if n.startswith(".reprint.")]
    second = app.reprint(name)                                     # de novo: nome livre
    assert second["name"] != result["name"] and len(app.list_prints()) == 2


@pytest.mark.parametrize("name", ["nao-existe.PRT", "../segredo.PRT", "foto.png"])
def test_reimprimir_recusa_nomes_invalidos(app, name):
    with pytest.raises(FileNotFoundError):
        app.reprint(name)


def test_historico_vem_do_mais_recente_e_tem_limite(app, monkeypatch, sample_png):
    from autorip import server
    name = _rip(app, sample_png)
    app.mark_printed(name)
    folder = app.s.printed_folder
    source = os.path.join(folder, name)
    for index in range(5):
        target = os.path.join(folder, f"copia-{index}.PRT")
        with open(source, "rb") as a, open(target, "wb") as b:
            b.write(a.read())
        os.utime(target, (1_000_000 + index, 1_000_000 + index))
    with open(os.path.join(folder, "lixo.PRT"), "wb") as broken:
        broken.write(b"nao e prt")
    assert [item["name"] for item in app.list_printed(limit=3)] == [name, "copia-4.PRT", "copia-3.PRT"]
    assert "lixo.PRT" not in [item["name"] for item in app.list_printed()]
    assert server.MAX_PRINTED_HISTORY >= 20


def test_endpoints_de_historico(panel, app, sample_png):  # noqa: F811
    name = _rip(app, sample_png)
    app.mark_printed(name)
    app.tokens.add("h")
    headers = {"X-Token": "h"}
    assert request(panel, "/api/prints/history")[0] == 401
    status, body, _ = request(panel, "/api/prints/history", headers=headers)
    assert status == 200 and json.loads(body)[0]["name"] == name
    assert request(panel, "/api/prints/reprint", "POST", json.dumps({"name": name}).encode())[0] == 401
    status, body, _ = request(panel, "/api/prints/reprint", "POST", json.dumps({"name": name}).encode(), headers)
    assert status == 200 and json.loads(body)["name"].endswith(".PRT")
    assert request(panel, "/api/prints/reprint", "POST", b'{"name":"x.PRT"}', headers)[0] == 404


def _pastas(app):
    """Conteúdo das pastas de saída e de impressos, para o diagnóstico de falhas raras."""
    snapshot = {}
    for label, folder in (("saída", app.s.output_folder), ("impressos", app.s.printed_folder)):
        try:
            snapshot[label] = sorted(os.listdir(folder))
        except OSError as exc:
            snapshot[label] = f"{type(exc).__name__}: {exc}"
    return snapshot


def test_historico_ordena_pela_hora_da_impressao(app, sample_png):
    """Um PRT antigo impresso agora vem antes de um mais novo impresso antes."""
    steps = []                                          # diagnóstico: falhou uma vez no CI (Ubuntu/3.12)
    old = _rip(app, sample_png)
    steps.append(("1º RIP", old, _pastas(app)))
    old_path = os.path.join(app.s.output_folder, old)
    os.utime(old_path, (1_000_000, 1_000_000))          # gerado há muito tempo
    new = _rip(app, sample_png)
    steps.append(("2º RIP", new, _pastas(app)))
    app.mark_printed(new)
    steps.append(("impresso o 2º", new, _pastas(app)))
    past = time.time() - 60
    os.utime(os.path.join(app.s.printed_folder, new), (past, past))
    try:
        app.mark_printed(old)
    except FileNotFoundError:
        steps.append(("falha ao imprimir o 1º", old, _pastas(app)))
        report = "\n".join(f"{label}: {name} -> {folders}" for label, name, folders in steps)
        pytest.fail(f"{old} sumiu da saída antes de ser marcado como impresso.\n{report}\n"
                    "Log:\n" + "\n".join(app.log_lines[-30:]))
    assert [item["name"] for item in app.list_printed()][:2] == [old, new]


def test_pronto_so_aparece_quando_a_arte_ja_aceita_novo_pedido(app, sample_png, monkeypatch):
    """Causa da falha rara do teste acima: "pronto" saía antes de liberar a arte.

    Nesse intervalo, pedir de novo a mesma arte devolvia o trabalho já terminado e o
    novo RIP era ignorado sem aviso (o 2º RIP "voltava" com o PRT do 1º)."""
    import threading
    from conftest import wait_for_job
    entered, release = threading.Event(), threading.Event()
    original = app._report
    def slow_report(kind, *args, **kwargs):
        if kind == "RIP":
            entered.set()
            assert release.wait(10)
        return original(kind, *args, **kwargs)
    monkeypatch.setattr(app, "_report", slow_report)
    first = app.enqueue(sample_png, move_to_done=False)
    assert entered.wait(30)
    assert first["status"] != "pronto"                  # PRT publicado, arte ainda não liberada
    assert app.enqueue(sample_png, move_to_done=False) is first
    release.set()
    wait_for_job(first)
    assert first["status"] == "pronto"
    second = app.enqueue(sample_png, move_to_done=False)
    assert second is not first
    wait_for_job(second)
    assert second["status"] == "pronto" and second["out"] != first["out"]
