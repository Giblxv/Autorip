"""ProcessPool experimental para lotes de artes independentes.

Não é usado pelo servidor padrão. Cada processo cria seu próprio Rip e escreve
um PRT isolado, evitando compartilhar objetos Pillow/LittleCMS entre processos.
"""
from __future__ import annotations

import multiprocessing as mp
import os
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from pathlib import Path
from collections.abc import Iterable

from .config import Settings
from .engine import Rip
from . import engine


def _configure_worker(cpus, worker_count=1):
    # Não multiplique a paralelização entre processos por todas as CPUs de novo.
    engine.RENDER_WORKERS_MAX = cpus
    # Cada processo vê a mesma RAM livre do host. Divida o orçamento do RIP
    # entre os processos para que a soma dos workers não reserve N vezes a RAM.
    memory_budget = engine._memory_budget
    engine._memory_budget = lambda: memory_budget() // worker_count


def _process_one(payload):
    source, destination, settings_data, width_cm = payload
    settings = Settings(**settings_data)
    info = Rip(settings).process(source, destination, width_cm=width_cm)
    return {
        "source": source,
        "output_path": info["output_path"],
        "n_rows": info["n_rows"],
        "n_dots": info["n_dots"],
    }


def _output_path(output, stem, reserved):
    """Escolhe um PRT livre para o lote sem sobrescrever uma saída existente."""
    index = 0
    while True:
        suffix = "" if index == 0 else f"_{index:03d}"
        candidate = output / f"{stem}{suffix}.PRT"
        key = os.path.normcase(os.path.abspath(candidate))
        if key not in reserved and not candidate.exists():
            reserved.add(key)
            return candidate
        index += 1


def process_files(
    sources: Iterable[str | os.PathLike],
    settings: Settings,
    output_dir: str | os.PathLike,
    *,
    width_cm: float | None = None,
    max_workers: int | None = None,
):
    """Processa artes independentes em processos isolados.

    O executor é deliberadamente opt-in. ``settings`` precisa ser serializável
    por dataclass; cada worker recebe uma cópia e não compartilha estado ICC,
    Pillow ou arquivos temporários com os demais workers.
    """
    settings = settings.validate()
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    payloads = []
    reserved = set()
    for source in sources:
        source = Path(source)
        destination = _output_path(output, source.stem, reserved)
        payloads.append((str(source), str(destination), asdict(settings), width_cm))
    if not payloads:
        return []
    cpus = engine._available_cpu_count()
    workers = max_workers if max_workers is not None else min(len(payloads), cpus)
    if type(workers) is not int or workers < 1:
        raise ValueError("max_workers precisa ser um inteiro positivo.")
    # Processos além do número de tarefas não podem aumentar a vazão; apenas
    # consomem memória e tempo de inicialização, especialmente com spawn.
    workers = min(workers, len(payloads))
    context = mp.get_context("spawn")
    with ProcessPoolExecutor(max_workers=workers, mp_context=context,
                             initializer=_configure_worker,
                             initargs=(max(1, cpus // workers), workers)) as pool:
        return list(pool.map(_process_one, payloads))
