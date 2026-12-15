import numpy as np
from PIL import Image
import pytest
from pathlib import Path
import sys
import types

from autorip.config import Settings
from autorip.experimental_gpu import distance_transform_edt, status, erode, dilate
from autorip import experimental_processpool
from autorip.experimental_processpool import process_files


def test_gpu_backend_is_optional_and_cpu_input_is_not_mutated():
    mask = np.array([[False, True], [True, True]], dtype=bool)
    original = mask.copy()
    if status()["cuda"]:
        result = erode(mask, 0.01)
        assert result.shape == mask.shape
    else:
        with pytest.raises(RuntimeError, match="Backend CuPy/CUDA indisponível"):
            erode(mask, 0.01)
    assert np.array_equal(mask, original)


def test_status_explica_quando_cupy_nao_encontra_gpu(monkeypatch):
    fake_cupy = types.SimpleNamespace(
        cuda=types.SimpleNamespace(
            runtime=types.SimpleNamespace(getDeviceCount=lambda: 0)
        )
    )
    monkeypatch.setitem(sys.modules, "cupy", fake_cupy)

    result = status()

    assert result["cupy"] is True
    assert result["cuda"] is False
    assert result["reason"] == "CuPy presente, nenhum dispositivo CUDA acessível."


@pytest.mark.parametrize(
    "mask, sampling",
    [
        (np.array([]), (1.0, 1.0)),
        (np.ones(3, dtype=bool), (1.0, 1.0)),
        (np.ones((2, 2), dtype=bool), (1.0,)),
        (np.ones((2, 2), dtype=bool), (0.0, 1.0)),
        (np.ones((2, 2), dtype=bool), (float("nan"), 1.0)),
        ([[True], [False, True]], (1.0, 1.0)),
        (np.ones((2, 2), dtype=bool), (10**400, 1.0)),
    ],
)
def test_gpu_backend_rejeita_mascara_ou_sampling_invalido_antes_do_cuda(mask, sampling):
    with pytest.raises(ValueError):
        distance_transform_edt(mask, sampling=sampling)


@pytest.mark.parametrize("radius", [-1, float("nan"), float("inf"), "not-a-number", 10**400])
def test_gpu_backend_rejeita_raio_invalido_antes_do_cuda(radius):
    with pytest.raises(ValueError, match="raio"):
        erode(np.ones((2, 2), dtype=bool), radius)


def test_gpu_backend_normaliza_raio_numerico(monkeypatch):
    monkeypatch.setattr(
        "autorip.experimental_gpu.distance_transform_edt",
        lambda mask, sampling: np.zeros(mask.shape),
    )
    result = dilate(np.ones((2, 2), dtype=bool), "0.5")
    assert result.all()


def test_processpool_processes_independent_art(tmp_path):
    source = tmp_path / "art.png"
    Image.new("RGBA", (32, 24), (40, 120, 200, 180)).save(source)
    settings = Settings(label_enabled=False, offline_mode=True)
    results = process_files([source], settings, tmp_path / "out", max_workers=1)
    assert len(results) == 1
    output = tmp_path / "out" / "art.PRT"
    assert output.is_file()
    assert results[0]["output_path"] == str(output)
    assert results[0]["n_dots"] > 0


def test_processpool_limita_workers_ao_numero_de_tarefas(tmp_path, monkeypatch):
    workers_seen = []

    class FakeExecutor:
        def __init__(self, max_workers, **kwargs):
            workers_seen.append((max_workers, kwargs["initargs"]))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def map(self, function, payloads):
            return []

    monkeypatch.setattr(experimental_processpool, "ProcessPoolExecutor", FakeExecutor)
    monkeypatch.setattr(experimental_processpool.engine, "_available_cpu_count", lambda: 8)
    process_files(["um.png", "dois.png"], Settings(), tmp_path / "out", max_workers=50)
    assert workers_seen == [(2, (4, 2))]


def test_worker_divide_orcamento_de_ram_pelo_total_de_processos(monkeypatch):
    monkeypatch.setattr(experimental_processpool.engine, "_memory_budget", lambda: 800)
    monkeypatch.setattr(experimental_processpool.engine, "RENDER_WORKERS_MAX", None)

    experimental_processpool._configure_worker(3, 4)

    assert experimental_processpool.engine.RENDER_WORKERS_MAX == 3
    assert experimental_processpool.engine._memory_budget() == 200


def test_processpool_nao_sobrescreve_stems_iguais_ou_saida_existente(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    for folder, color in ((first, (40, 120, 200, 180)), (second, (200, 80, 40, 180))):
        Image.new("RGBA", (32, 24), color).save(folder / "art.png")
    output = tmp_path / "out"
    settings = Settings(label_enabled=False, offline_mode=True)

    initial = process_files([first / "art.png"], settings, output, max_workers=1)
    batch = process_files([first / "art.png", second / "art.png"], settings, output, max_workers=2)

    names = [Path(result["output_path"]).name for result in [*initial, *batch]]
    assert names == ["art.PRT", "art_001.PRT", "art_002.PRT"]
    assert all((output / name).is_file() for name in names)
