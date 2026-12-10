"""Aviso (sem bloquear) quando a mesma arte e largura entra de novo em 24 h."""
import os
import shutil

from autorip import server
from tests.test_job_queue import idle_app  # noqa: F401  (fixture)


def _copy(app, sample_png, name):
    path = os.path.join(app.processing_folder, name)
    shutil.copyfile(sample_png, path)
    return path


def test_mesma_arte_e_largura_avisa_sem_bloquear(idle_app, sample_png):
    first = idle_app.enqueue(_copy(idle_app, sample_png, "a.png"), 20.0)
    second = idle_app.enqueue(_copy(idle_app, sample_png, "b.png"), 20.0)
    assert "repeated_of" not in first
    assert second["repeated_of"] == "a.png"
    assert second["status"] == "fila"                       # continua na fila normalmente
    assert any("mesma arte de a.png" in line for line in idle_app.log_lines)


def test_largura_diferente_ou_arte_diferente_nao_avisa(idle_app, sample_png, tmp_path):
    idle_app.enqueue(_copy(idle_app, sample_png, "a.png"), 20.0)
    other_width = idle_app.enqueue(_copy(idle_app, sample_png, "b.png"), 30.0)
    other = os.path.join(idle_app.processing_folder, "c.png")
    with open(sample_png, "rb") as src, open(other, "wb") as dst:
        dst.write(src.read() + b"\0")
    other_art = idle_app.enqueue(other, 20.0)
    assert "repeated_of" not in other_width
    assert "repeated_of" not in other_art


def test_janela_de_24h_expira(idle_app, sample_png, monkeypatch):
    clock = [1_000_000.0]
    monkeypatch.setattr(server.time, "time", lambda: clock[0])
    idle_app.enqueue(_copy(idle_app, sample_png, "a.png"), 20.0)
    clock[0] += server.DUPLICATE_WINDOW_SECONDS + 1
    later = idle_app.enqueue(_copy(idle_app, sample_png, "b.png"), 20.0)
    assert "repeated_of" not in later


def test_arquivo_ilegivel_nao_quebra_a_fila(idle_app, monkeypatch, sample_png):
    monkeypatch.setattr(server, "file_sha256", lambda path: (_ for _ in ()).throw(OSError("busy")))
    job = idle_app.enqueue(_copy(idle_app, sample_png, "a.png"), 20.0)
    assert job["status"] == "fila" and "repeated_of" not in job


def test_memoria_limitada(idle_app, monkeypatch):
    for i in range(server.MAX_RECENT_ART + 20):
        job = {"name": f"x{i}"}
        with idle_app.lock:
            idle_app._note_repeated_art(job, (f"h{i}", 1.0), 100.0)
    assert len(idle_app._recent_art) == server.MAX_RECENT_ART


def test_mesmo_arquivo_voltando_a_fila_nao_e_repeticao(idle_app):
    job = {"name": "a.png"}
    with idle_app.lock:
        idle_app._note_repeated_art({"name": "a.png"}, ("h", 1.0), 100.0, "k1")
        idle_app._note_repeated_art(job, ("h", 1.0), 200.0, "k1", recovery=True)
    assert "repeated_of" not in job


def test_reenvio_pela_hot_folder_no_mesmo_caminho_avisa(idle_app):
    """A hot folder devolve o arquivo ao mesmo caminho de processamento: sem recuperação, é repetição."""
    job = {"name": "a.png"}
    with idle_app.lock:
        idle_app._note_repeated_art({"name": "a.png"}, ("h", 1.0), 100.0, "k1")
        idle_app._note_repeated_art(job, ("h", 1.0), 200.0, "k1")
    assert job["repeated_of"] == "a.png"


def test_recuperacao_usa_o_sinal_explicito(idle_app, sample_png):
    path = _copy(idle_app, sample_png, "a.png")
    first = idle_app.enqueue(path, 20.0)
    idle_app._release_source(path)                               # trabalho terminou ou caiu
    with idle_app.lock:
        idle_app.job_controls.pop(first["id"], None)
    again = idle_app.enqueue(path, 20.0, _recovery=True)
    assert "repeated_of" not in again


def test_janela_sobrevive_a_reinicio(idle_app, sample_png):
    idle_app.enqueue(_copy(idle_app, sample_png, "a.png"), 20.0)
    saved = os.path.join(idle_app.home, server.RECENT_ART_FILE)
    assert os.path.isfile(saved)
    restarted = type(idle_app)()                                 # mesmo AUTORIP_HOME
    with restarted.lock:
        job = {"name": "b.png"}
        restarted._note_repeated_art(job, server._art_key(_copy(idle_app, sample_png, "b.png"), 20.0),
                                     server.time.time(), "outro")
    assert job["repeated_of"] == "a.png"


def test_arquivo_de_historico_estranho_e_ignorado(tmp_path):
    path = tmp_path / "h.json"
    now = 10_000_000.0
    good = ["a" * 64, 20.0, "a.png", now - 60, "k"]
    for content in ("nao e json", '{"version": 2, "items": []}', '{"version": 1, "items": 5}'):
        path.write_text(content)
        assert server._load_recent_art(str(path), now) == {}
    import json
    path.write_text(json.dumps({"version": 1, "items": [good, ["g" * 64, 20.0, "invalido.png", now - 30, None],
                                                         ["b" * 64, 20.0, "velho", now - 90_000, None],
                                                         ["curto", 1, "x", now, None], [1, 2, 3]]}))
    assert server._load_recent_art(str(path), now) == {("a" * 64, 20.0): ("a.png", now - 60, "k")}


def test_recuperacao_do_journal_mantem_o_aviso(idle_app, sample_png, monkeypatch):
    """Sucesso com a outbox falhando: depois do reinício, a integração ainda recebe repeated_of."""
    import numpy as np
    from autorip import integrations
    from autorip.paths import file_sha256, write_archive_marker
    from autorip.prt import PrtWriter
    source = _copy(idle_app, sample_png, "rec.png")
    output = os.path.join(idle_app.s.output_folder, "rec.PRT")
    writer = PrtWriter(output, 300, 300, 1, 8)
    writer.write_block([np.zeros((1, 8), dtype=np.uint8)] * 12)
    writer.close()
    info = {"width_cm": 1.0, "height_cm": 1.0, "dpi_x": 300, "dpi_y": 300, "n_rows": 1, "n_dots": 8, "has_alpha": True}
    write_archive_marker(source, {"phase": "success", "target": "done", "output": "rec.PRT",
                                  "output_dir": idle_app.s.output_folder, "output_sha256": file_sha256(output),
                                  "job_id": "j-rec", "name": "rec.png", "info": info, "repeated_of": "a.png",
                                  "metadata_written": True, "outbox_handled": False,
                                  "source_signature": list(server._signature(source))})
    idle_app.s.webhook_url = "https://example.invalid/hook"
    idle_app.s.offline_mode = False
    added = []
    monkeypatch.setattr(integrations, "outbox_add", lambda home, job, info, services=None: added.append(job))
    idle_app._recover_marked_source(source, idle_app.s)
    assert added and added[0]["repeated_of"] == "a.png"


def test_marcador_do_journal_registra_o_aviso(idle_app, sample_png, monkeypatch):
    from autorip import paths as paths_module
    written = []
    real = server.write_archive_marker
    monkeypatch.setattr(server, "write_archive_marker", lambda src, marker: (written.append(dict(marker)), real(src, marker))[1])
    idle_app.enqueue(_copy(idle_app, sample_png, "a.png"), 20.0)
    idle_app.enqueue(_copy(idle_app, sample_png, "b.png"), 20.0)
    from tests.test_job_queue import drain
    drain(idle_app)
    assert any(m.get("name") == "b.png" and m.get("repeated_of") == "a.png" for m in written)
    assert not any(m.get("name") == "a.png" and "repeated_of" in m for m in written)
