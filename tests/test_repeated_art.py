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
        idle_app._note_repeated_art(job, ("h", 1.0), 200.0, "k1")
    assert "repeated_of" not in job
