import os
import shutil
import time

import numpy as np

from autorip import watcher as watcher_module
from autorip.config import Settings
from autorip.engine import Rip
from autorip.paths import write_archive_marker
from autorip.prt import PrtWriter
from autorip.watcher import _recover_marked, run_once


def test_run_once_reivindica_arquiva_e_nao_sobrescreve(app_home, sample_png, tmp_path):
    hot = tmp_path / "watch-hot"
    output = tmp_path / "watch-out"
    done = tmp_path / "watch-done"
    errors = tmp_path / "watch-error"
    source = hot / "arte.png"
    hot.mkdir()
    shutil.copyfile(sample_png, source)
    settings = Settings(dpi_x=300, dpi_y=300, margin_top_in=0,
                        margin_bottom_in=0, label_enabled=False,
                        hot_folder=str(hot), output_folder=str(output),
                        done_folder=str(done), error_folder=str(errors))
    rip = Rip(settings)

    assert run_once(settings, rip, log=lambda _message: None) == 1
    assert (output / "arte.PRT").is_file()
    assert (output / "arte.PRT.meta.json").is_file()
    assert (done / "arte.png").is_file()
    assert not source.exists()

    hot.mkdir(exist_ok=True)
    shutil.copyfile(sample_png, source)
    assert run_once(settings, rip, log=lambda _message: None) == 1
    assert (output / "arte_001.PRT").is_file()
    assert (done / "arte_001.png").is_file()


def test_arquivo_corrompido_vai_para_pasta_de_erro(tmp_path):
    hot, output, done, errors = (tmp_path / name for name in ("hot", "out", "done", "errors"))
    hot.mkdir()
    (hot / "quebrado.png").write_bytes(b"nao e uma imagem")
    settings = Settings(dpi_x=300, dpi_y=300, margin_top_in=0,
                        margin_bottom_in=0, label_enabled=False,
                        hot_folder=str(hot), output_folder=str(output),
                        done_folder=str(done), error_folder=str(errors))
    assert run_once(settings, Rip(settings), log=lambda _message: None) == 0
    assert (errors / "quebrado.png").is_file()
    assert not list(output.glob("*.PRT"))


def test_lote_revalida_arte_alterada_durante_o_rip_anterior(sample_png, tmp_path):
    hot, output, done, errors = (tmp_path / name for name in ("batch-hot", "batch-out", "batch-done", "batch-errors"))
    hot.mkdir()
    for name in ("01.png", "02.png"):
        shutil.copyfile(sample_png, hot / name)
    settings = Settings(dpi_x=300, dpi_y=300, label_enabled=False,
                        hot_folder=str(hot), output_folder=str(output),
                        done_folder=str(done), error_folder=str(errors))
    rip = Rip(settings)
    original = rip.process
    second = hot / ".autorip_processing" / "02.png"

    def copying_during_first_rip(*args, **kwargs):
        info = original(*args, **kwargs)
        second.write_bytes(b"copia ainda incompleta")
        return info

    rip.process = copying_during_first_rip
    assert run_once(settings, rip, log=lambda _: None) == 1
    assert (done / "01.png").is_file()
    assert second.is_file() and not (output / "02.PRT").exists()
    assert not (errors / "02.png").exists()
    shutil.copyfile(sample_png, second)
    rip.process = original
    assert run_once(settings, rip, log=lambda _: None) == 1
    assert (done / "02.png").is_file() and (output / "02.PRT").is_file()


def test_nao_publica_prt_se_arte_mudar_durante_o_proprio_rip(sample_png, tmp_path):
    hot, output, done, errors = (tmp_path / name for name in
                                 ("mutating-hot", "mutating-out", "mutating-done", "mutating-errors"))
    hot.mkdir()
    shutil.copyfile(sample_png, hot / "durante.png")
    settings = Settings(dpi_x=300, dpi_y=300, margin_top_in=0,
                        margin_bottom_in=0, label_enabled=False,
                        hot_folder=str(hot), output_folder=str(output),
                        done_folder=str(done), error_folder=str(errors))
    rip = Rip(settings)
    original = rip.process
    claimed = hot / ".autorip_processing" / "durante.png"

    def mutate_before_publication(*args, **kwargs):
        callback = kwargs["before_publish"]

        def mutate_then_check(temporary_path, preview):
            claimed.write_bytes(b"alterada durante o RIP")
            callback(temporary_path, preview)

        kwargs["before_publish"] = mutate_then_check
        return original(*args, **kwargs)

    rip.process = mutate_before_publication
    messages = []
    assert run_once(settings, rip, log=messages.append) == 0
    assert (errors / "durante.png").read_bytes() == b"alterada durante o RIP"
    assert not list(output.glob("*.PRT"))
    assert not list(output.glob("*.part"))
    assert any("mudou durante o RIP" in message for message in messages)


def test_mudanca_de_hot_folder_mantem_recuperacao_antiga(app, sample_png, tmp_path):
    old_hot = app.s.hot_folder
    processing = os.path.join(old_hot, ".autorip_processing")
    os.makedirs(processing, exist_ok=True)
    abandoned = os.path.join(processing, "interrompido.png")
    shutil.copyfile(sample_png, abandoned)
    new_hot = tmp_path / "nova-entrada"
    app.apply_settings({"hot_folder": str(new_hot), "auto_mode": True, "poll_seconds": 0.25})

    deadline = time.monotonic() + 15
    archived = os.path.join(app.s.done_folder, "interrompido.png")
    job = None
    while time.monotonic() < deadline:
        job = next((item for item in app.jobs if item["name"] == "interrompido.png"), None)
        if (job and job["status"] in ("pronto", "erro")
                and os.path.isfile(archived) and not os.path.exists(abandoned)):
            break
        time.sleep(0.05)

    assert job is not None and job["status"] == "pronto"
    assert not os.path.exists(abandoned)
    assert os.path.isfile(archived)
    assert os.path.isfile(os.path.join(app.home, "hot_folders.json"))


def test_run_once_repete_arquivamento_sem_reprocessar(monkeypatch, sample_png, tmp_path):
    hot, output, done, errors = (tmp_path / name for name in ("retry-hot", "retry-out", "retry-done", "retry-error"))
    hot.mkdir()
    shutil.copyfile(sample_png, hot / "retry.png")
    settings = Settings(dpi_x=300, dpi_y=300, margin_top_in=0,
                        margin_bottom_in=0, label_enabled=False,
                        hot_folder=str(hot), output_folder=str(output),
                        done_folder=str(done), error_folder=str(errors))
    recovery = os.path.join(str(hot), ".autorip_archive_recovery")
    original = watcher_module.move_unique
    failures = {"count": 0}

    def fail_twice(source, folder, name=None):
        if folder in (str(done), recovery) and failures["count"] < 2:
            failures["count"] += 1
            raise OSError("temporary archive error")
        return original(source, folder, name)

    monkeypatch.setattr(watcher_module, "move_unique", fail_twice)
    seen, archive_pending = {}, {}
    assert watcher_module.run_once(settings, Rip(settings), log=lambda _message: None,
                                   seen=seen, archive_pending=archive_pending) == 1
    assert len(archive_pending) == 1
    # Simula reinício: os dicionários de deduplicação/retry em memória são novos.
    assert watcher_module.run_once(settings, Rip(settings), log=lambda _message: None,
                                   seen={}, archive_pending={}) == 0
    assert (done / "retry.png").is_file()
    assert len(list(output.glob("*.PRT"))) == 1


def _write_valid_prt(path):
    writer = PrtWriter(str(path), 300, 300, 1, 8)
    writer.write_block([np.zeros((1, 8), dtype=np.uint8)] * 12)
    writer.close()


def test_watcher_error_nao_associa_prt_homonimo_sem_hash(sample_png, tmp_path):
    hot, output, done, errors = (tmp_path / name for name in ("hot-e", "out-e", "done-e", "errors-e"))
    processing = hot / ".autorip_processing"
    processing.mkdir(parents=True)
    source = processing / "homonimo.png"
    shutil.copyfile(sample_png, source)
    prt = output / "homonimo.PRT"
    output.mkdir()
    _write_valid_prt(prt)
    settings = Settings(hot_folder=str(hot), output_folder=str(output), done_folder=str(done),
                        error_folder=str(errors), printed_folder=str(tmp_path / "printed-e"))
    write_archive_marker(str(source), {"phase": "error", "target": "error", "output": prt.name,
                                       "output_dir": str(output),
                                       "source_signature": list(watcher_module._signature(str(source)))})

    assert _recover_marked(str(source), settings, lambda _message: None, {}, {}) is True
    assert (errors / source.name).is_file()
    assert not (done / source.name).exists()


def test_watcher_processing_sem_hash_nao_associa_prt_homonimo(sample_png, tmp_path):
    hot, output, done, errors = (tmp_path / name for name in ("hot-p", "out-p", "done-p", "errors-p"))
    processing = hot / ".autorip_processing"
    processing.mkdir(parents=True)
    source = processing / "pendente.png"
    shutil.copyfile(sample_png, source)
    prt = output / "pendente.PRT"
    output.mkdir()
    _write_valid_prt(prt)
    settings = Settings(hot_folder=str(hot), output_folder=str(output), done_folder=str(done),
                        error_folder=str(errors), printed_folder=str(tmp_path / "printed-p"))
    write_archive_marker(str(source), {"phase": "processing", "target": "done", "output": prt.name,
                                       "output_dir": str(output),
                                       "source_signature": list(watcher_module._signature(str(source)))})

    assert _recover_marked(str(source), settings, lambda _message: None, {}, {}) is False
    assert source.is_file()
    assert prt.is_file()
    assert not (done / source.name).exists()


def test_watcher_success_sem_hash_exato_vai_para_erros(sample_png, tmp_path):
    hot, output, done, errors = (tmp_path / name for name in ("hot-s", "out-s", "done-s", "errors-s"))
    processing = hot / ".autorip_processing"
    processing.mkdir(parents=True)
    source = processing / "hash-ausente.png"
    shutil.copyfile(sample_png, source)
    output.mkdir()
    prt = output / "hash-ausente.PRT"
    _write_valid_prt(prt)
    settings = Settings(hot_folder=str(hot), output_folder=str(output), done_folder=str(done),
                        error_folder=str(errors), printed_folder=str(tmp_path / "printed-s"))
    write_archive_marker(str(source), {"phase": "success", "target": "done", "output": prt.name,
                                       "output_dir": str(output), "output_sha256": "f" * 64,
                                       "source_signature": list(watcher_module._signature(str(source)))})

    assert _recover_marked(str(source), settings, lambda _message: None, {}, {}) is True
    assert (errors / source.name).is_file()
    assert not (done / source.name).exists()
    assert prt.is_file()


def test_watcher_continua_se_arte_some_apos_listar_processamento(
        tmp_path, sample_png, monkeypatch):
    from autorip.watcher import run_once

    hot, out, done, error = (tmp_path / n for n in ("hot", "out", "done", "error"))
    processing = hot / ".autorip_processing"
    processing.mkdir(parents=True)
    disappeared = processing / "a-sumiu.png"
    valid = processing / "b-valida.png"
    shutil.copyfile(sample_png, disappeared)
    shutil.copyfile(sample_png, valid)

    settings = Settings(dpi_x=300, dpi_y=300, margin_top_in=0,
                        margin_bottom_in=0, label_enabled=False,
                        hot_folder=str(hot), output_folder=str(out),
                        done_folder=str(done), error_folder=str(error))
    original = watcher_module._signature

    def signature_with_race(path):
        if os.fspath(path) == str(disappeared):
            disappeared.unlink(missing_ok=True)
            raise FileNotFoundError("arquivo removido entre listdir e stat")
        return original(path)

    monkeypatch.setattr(watcher_module, "_signature", signature_with_race)
    assert run_once(settings, Rip(settings), log=lambda _: None) == 1
    assert (out / "b-valida.PRT").is_file()
    assert (done / "b-valida.png").is_file()
    assert not (out / "a-sumiu.PRT").exists()

def test_watcher_nao_repete_rip_com_journal_corrompido(tmp_path, sample_png):
    import shutil

    hot, output, done, errors = (tmp_path / n for n in ("hot", "out", "done", "errors"))
    processing = hot / ".autorip_processing"
    processing.mkdir(parents=True)
    source = processing / "pedido-antigo.png"
    shutil.copyfile(sample_png, source)
    marker = processing / "pedido-antigo.png.autorip.json"
    marker.write_text('{"version": 1, "phase": "success", "target": "done"', encoding="utf-8")
    settings = Settings(dpi_x=300, dpi_y=300, margin_top_in=0, margin_bottom_in=0,
                        label_enabled=False, hot_folder=str(hot),
                        output_folder=str(output), done_folder=str(done), error_folder=str(errors))
    logs = []
    assert run_once(settings, Rip(settings), log=logs.append) == 0
    assert source.is_file() and marker.is_file()
    assert not list(output.glob("*.PRT"))
    assert any("Journal inválido" in item for item in logs)

    marker.unlink()
    assert run_once(settings, Rip(settings), log=logs.append) == 1
    assert (output / "pedido-antigo.PRT").is_file()

def test_watcher_continua_se_arte_some_apos_listar_processamento(
        tmp_path, sample_png, monkeypatch):
    from autorip.watcher import run_once

    hot, out, done, error = (tmp_path / n for n in ("hot", "out", "done", "error"))
    processing = hot / ".autorip_processing"
    processing.mkdir(parents=True)
    disappeared = processing / "a-sumiu.png"
    valid = processing / "b-valida.png"
    shutil.copyfile(sample_png, disappeared)
    shutil.copyfile(sample_png, valid)

    settings = Settings(dpi_x=300, dpi_y=300, margin_top_in=0,
                        margin_bottom_in=0, label_enabled=False,
                        hot_folder=str(hot), output_folder=str(out),
                        done_folder=str(done), error_folder=str(error))
    original = watcher_module._signature

    def signature_with_race(path):
        if os.fspath(path) == str(disappeared):
            disappeared.unlink(missing_ok=True)
            raise FileNotFoundError("arquivo removido entre listdir e stat")
        return original(path)

    monkeypatch.setattr(watcher_module, "_signature", signature_with_race)
    assert run_once(settings, Rip(settings), log=lambda _: None) == 1
    assert (out / "b-valida.PRT").is_file()
    assert (done / "b-valida.png").is_file()
    assert not (out / "a-sumiu.PRT").exists()


def test_integracao_watcher_nao_trava_com_journal_corrompido_e_origem_removida(
        tmp_path, sample_png, monkeypatch):
    hot, out, done, err = (tmp_path / n for n in ("hot", "out", "done", "err"))
    processing = hot / ".autorip_processing"
    processing.mkdir(parents=True)
    missing = processing / "a-sumiu.png"
    bad = processing / "b-com-journal.png"
    valid = processing / "c-valida.png"
    for path in (missing, bad, valid):
        shutil.copyfile(sample_png, path)
    corrupt = processing / "b-com-journal.png.autorip.json"
    corrupt.write_text('{"version":1,"phase":"success"', encoding="utf-8")
    settings = Settings(dpi_x=300, dpi_y=300, margin_top_in=0, margin_bottom_in=0,
                        label_enabled=False, hot_folder=str(hot), output_folder=str(out),
                        done_folder=str(done), error_folder=str(err))
    original = watcher_module._signature

    def signature_with_race(path):
        if os.fspath(path) == str(missing):
            missing.unlink(missing_ok=True)
            raise FileNotFoundError("entrada sumiu")
        return original(path)

    monkeypatch.setattr(watcher_module, "_signature", signature_with_race)
    assert run_once(settings, Rip(settings), log=lambda _: None) == 1
    assert not list(out.glob("a-sumiu.PRT"))
    assert not list(out.glob("b-com-journal.PRT"))
    assert bad.is_file() and corrupt.is_file()
    assert (out / "c-valida.PRT").is_file()
    assert (done / "c-valida.png").is_file()


def test_falta_transitoria_de_espaco_preserva_entrada_e_reexecuta_com_backoff(
        tmp_path, sample_png, monkeypatch):
    from autorip.engine import NotEnoughSpace

    hot, out, done, errors = (tmp_path / name for name in ("space-hot", "space-out", "space-done", "space-errors"))
    hot.mkdir()
    shutil.copyfile(sample_png, hot / "aguardar.png")
    settings = Settings(dpi_x=300, dpi_y=300, margin_top_in=0, margin_bottom_in=0,
                        label_enabled=False, hot_folder=str(hot), output_folder=str(out),
                        done_folder=str(done), error_folder=str(errors))
    rip = Rip(settings)
    original = rip.process
    calls = []

    def fail_once(*args, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            raise NotEnoughSpace("espaço insuficiente", 1024)
        return original(*args, **kwargs)

    def stable_without_wait(paths, wait=1.0):
        for path in paths:
            try:
                signature = watcher_module._signature(path)
            except OSError:
                continue
            if signature is not None and signature[2] > 0:
                yield path, signature

    monkeypatch.setattr(rip, "process", fail_once)
    monkeypatch.setattr(watcher_module, "_stable_files", stable_without_wait)
    messages, seen, archives, retries = [], {}, {}, {}
    assert run_once(settings, rip, log=messages.append, seen=seen,
                    archive_pending=archives, retry_pending=retries) == 0

    claimed = hot / ".autorip_processing" / "aguardar.png"
    assert claimed.is_file()
    assert not list(errors.glob("*"))
    assert retries[str(claimed)][0] == 1
    assert any("ficou preservada" in message for message in messages)

    # A próxima varredura respeita o prazo; liberar espaço não exige reenviar a arte.
    assert run_once(settings, rip, log=messages.append, seen=seen,
                    archive_pending=archives, retry_pending=retries) == 0
    assert len(calls) == 1
    retries[str(claimed)] = (1, time.monotonic() - 1)
    assert run_once(settings, rip, log=messages.append, seen=seen,
                    archive_pending=archives, retry_pending=retries) == 1
    assert (out / "aguardar.PRT").is_file()
    assert (done / "aguardar.png").is_file()
    assert not claimed.exists()
    assert retries == {}
