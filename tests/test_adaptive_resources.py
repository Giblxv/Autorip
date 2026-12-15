from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from autorip import engine, resources
from autorip.config import Settings


def test_leitura_de_recurso_rejeita_arquivo_acima_do_limite(tmp_path):
    path = tmp_path / "recurso"
    path.write_bytes(b"x" * (resources.MAX_RESOURCE_FILE_BYTES + 1))

    assert resources._read(path) == ""


def test_leitura_de_recurso_preserva_ascii_valido(tmp_path):
    path = tmp_path / "recurso"
    path.write_bytes(b"  350000 100000\n")

    assert resources._read(path) == "350000 100000"


def test_recursos_linux_com_quota_e_ram_do_container(monkeypatch):
    files = {"/sys/fs/cgroup/cpu.max": "350000 100000",
             "/proc/meminfo": "MemAvailable: 33554432 kB",
             "/sys/fs/cgroup/memory.max": str(8 * 1024**3),
             "/sys/fs/cgroup/memory.current": str(3 * 1024**3)}
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(resources, "_read", lambda path: files.get(path, ""))
    assert resources.cpu_quota() == 4
    assert resources.available_memory() == 5 * 1024**3


def test_memavailable_negativo_e_ignorado_em_favor_do_limite_cgroup(monkeypatch):
    files = {"/proc/meminfo": "MemAvailable: -1 kB",
             "/sys/fs/cgroup/memory.max": str(8 * 1024**3),
             "/sys/fs/cgroup/memory.current": str(3 * 1024**3)}
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(resources, "_read", lambda path: files.get(path, ""))

    assert resources.available_memory() == 5 * 1024**3


def test_recursos_v1_e_limite_de_ram_ja_esgotado(monkeypatch):
    files = {"/sys/fs/cgroup/cpu/cpu.cfs_quota_us": "150000",
             "/sys/fs/cgroup/cpu/cpu.cfs_period_us": "100000",
             "/sys/fs/cgroup/memory/memory.limit_in_bytes": "100",
             "/sys/fs/cgroup/memory/memory.usage_in_bytes": "101"}
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(resources, "_read", lambda path: files.get(path, ""))
    assert resources.cpu_quota() == 2
    assert resources.available_memory() == 0


def test_quota_cpu_v2_invalida_tenta_fallback_v1(monkeypatch):
    files = {"/sys/fs/cgroup/cpu.max": "350000 zero",
             "/sys/fs/cgroup/cpu/cpu.cfs_quota_us": "150000",
             "/sys/fs/cgroup/cpu/cpu.cfs_period_us": "100000"}
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(resources, "_read", lambda path: files.get(path, ""))
    assert resources.cpu_quota() == 2


def test_quota_cpu_v2_aninhada_respeita_o_limite_do_ancestral(monkeypatch):
    files = {
        "/proc/self/cgroup": "0::/kubepods.slice/pod-1/container-1",
        "/sys/fs/cgroup/kubepods.slice/pod-1/container-1/cpu.max": "800000 100000",
        "/sys/fs/cgroup/kubepods.slice/pod-1/cpu.max": "250000 100000",
        "/sys/fs/cgroup/cpu.max": "max 100000",
    }
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(resources, "_read", lambda path: files.get(path, ""))
    assert resources.cpu_quota() == 3


def test_quota_cpu_v1_aninhada_respeita_o_limite_do_ancestral(monkeypatch):
    files = {
        "/proc/self/cgroup": "5:cpu,cpuacct:/docker/worker-1",
        "/sys/fs/cgroup/cpu/docker/worker-1/cpu.cfs_quota_us": "800000",
        "/sys/fs/cgroup/cpu/docker/worker-1/cpu.cfs_period_us": "100000",
        "/sys/fs/cgroup/cpu/docker/cpu.cfs_quota_us": "150000",
        "/sys/fs/cgroup/cpu/docker/cpu.cfs_period_us": "100000",
        "/sys/fs/cgroup/cpu/cpu.cfs_quota_us": "-1",
        "/sys/fs/cgroup/cpu/cpu.cfs_period_us": "100000",
    }
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(resources, "_read", lambda path: files.get(path, ""))
    assert resources.cpu_quota() == 2


def test_quota_cgroup_v2_arredonda_sem_perder_precisao_inteira():
    # Float rounds this value down to 2**53; ceiling then silently loses one CPU.
    assert resources._cpu_quota_value("9007199254740993 1") == 9007199254740993


def test_quota_cgroup_v1_arredonda_sem_perder_precisao_inteira(monkeypatch):
    files = {"/sys/fs/cgroup/cpu.max": "max",
             "/sys/fs/cgroup/cpu/cpu.cfs_quota_us": "9007199254740993",
             "/sys/fs/cgroup/cpu/cpu.cfs_period_us": "1"}
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(resources, "_read", lambda path: files.get(path, ""))
    assert resources.cpu_quota() == 9007199254740993


def test_limite_de_memoria_v2_sem_teto_nao_impede_fallback_v1(monkeypatch):
    files = {"/proc/meminfo": "MemAvailable: 33554432 kB",
             "/sys/fs/cgroup/memory.max": "max",
             "/sys/fs/cgroup/memory.current": "100",
             "/sys/fs/cgroup/memory/memory.limit_in_bytes": str(8 * 1024**3),
             "/sys/fs/cgroup/memory/memory.usage_in_bytes": str(3 * 1024**3)}
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(resources, "_read", lambda path: files.get(path, ""))
    assert resources.available_memory() == 5 * 1024**3


def test_limite_de_memoria_v2_negativo_tenta_fallback_v1(monkeypatch):
    files = {"/proc/meminfo": "MemAvailable: 33554432 kB",
             "/sys/fs/cgroup/memory.max": "-1",
             "/sys/fs/cgroup/memory.current": "100",
             "/sys/fs/cgroup/memory/memory.limit_in_bytes": str(8 * 1024**3),
             "/sys/fs/cgroup/memory/memory.usage_in_bytes": str(3 * 1024**3)}
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(resources, "_read", lambda path: files.get(path, ""))
    assert resources.available_memory() == 5 * 1024**3


def test_memoria_v2_respeita_o_cgroup_atual_e_seus_ancestrais(monkeypatch):
    files = {
        "/proc/meminfo": "MemAvailable: 33554432 kB",
        "/proc/self/cgroup": "0::/kubepods.slice/pod-1/container-1",
        "/sys/fs/cgroup/kubepods.slice/pod-1/container-1/memory.max": str(12 * 1024**3),
        "/sys/fs/cgroup/kubepods.slice/pod-1/container-1/memory.current": str(2 * 1024**3),
        "/sys/fs/cgroup/kubepods.slice/pod-1/memory.max": str(6 * 1024**3),
        "/sys/fs/cgroup/kubepods.slice/pod-1/memory.current": str(5 * 1024**3),
        "/sys/fs/cgroup/memory.max": "max",
        "/sys/fs/cgroup/memory.current": "0",
    }
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(resources, "_read", lambda path: files.get(path, ""))

    assert resources.available_memory() == 1024**3


def test_memoria_v1_respeita_o_caminho_do_processo(monkeypatch):
    files = {
        "/proc/meminfo": "MemAvailable: 33554432 kB",
        "/proc/self/cgroup": "5:cpu,memory:/docker/worker-1",
        "/sys/fs/cgroup/memory/docker/worker-1/memory.limit_in_bytes": str(4 * 1024**3),
        "/sys/fs/cgroup/memory/docker/worker-1/memory.usage_in_bytes": str(3 * 1024**3),
    }
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(resources, "_read", lambda path: files.get(path, ""))

    assert resources.available_memory() == 1024**3


def test_medicao_indisponivel_usa_orcamento_conservador(monkeypatch):
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="unknown"))
    monkeypatch.setattr(resources.os, "sysconf", lambda _: (_ for _ in ()).throw(OSError()), raising=False)
    assert resources.available_memory() is None
    assert resources.cpu_quota() is None
    assert engine._memory_budget() == 512 * 1024**2


def test_windows_usa_ram_disponivel_reportada_pela_api(monkeypatch):
    import ctypes
    def status(pointer):
        assert pointer._obj.length == 64
        pointer._obj.avail_phys = 7 * 1024**3
        return 1
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ctypes,"windll",SimpleNamespace(
        kernel32=SimpleNamespace(GlobalMemoryStatusEx=status)),raising=False)
    assert resources.available_memory() == 7 * 1024**3


def test_windows_limita_ram_disponivel_ao_restante_do_job_object(monkeypatch):
    import ctypes

    def status(pointer):
        pointer._obj.avail_phys = 7 * 1024**3
        return 1

    def query(_job, info_class, pointer, _size, _returned):
        if info_class == 9:
            pointer._obj.basic.limit_flags = 0x200  # JOB_OBJECT_LIMIT_JOB_MEMORY
            pointer._obj.job_memory_limit = 6 * 1024**3
        elif info_class == 28:
            pointer._obj.job_memory = 5 * 1024**3
        else:
            return 0
        return 1

    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=SimpleNamespace(
        GlobalMemoryStatusEx=status, QueryInformationJobObject=query)), raising=False)
    assert resources.available_memory() == 1024**3


def test_windows_ignora_job_object_sem_limite_expresso(monkeypatch):
    import ctypes

    def status(pointer):
        pointer._obj.avail_phys = 3 * 1024**3
        return 1

    def query(_job, _info_class, _pointer, _size, _returned):
        return 0

    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=SimpleNamespace(
        GlobalMemoryStatusEx=status, QueryInformationJobObject=query)), raising=False)
    assert resources.available_memory() == 3 * 1024**3


def test_plano_aproveita_vinte_threads_quando_ha_trabalho_e_ram(monkeypatch):
    monkeypatch.setattr(engine, "_available_cpu_count", lambda: 20)
    monkeypatch.setattr(engine.resources, "available_memory", lambda: 32 * 1024**3)
    workers, rows = engine._render_plan(1440, 20000, 70)
    assert workers == 20 and rows == engine.STRIP
    assert workers * (rows + 140) * 1440 * engine._BYTES_PER_RENDER_PIXEL <= engine._memory_budget()


@pytest.mark.parametrize("width,rows,halo", [(1440,20000,70), (1440,20000,500)])
def test_plano_se_ajusta_ao_orcamento_compartilhado(monkeypatch, width, rows, halo):
    monkeypatch.setattr(engine, "_available_cpu_count", lambda: 20)
    monkeypatch.setattr(engine, "_memory_budget", lambda: 256 * 1024**2)
    workers, strip = engine._render_plan(width, rows, halo)
    assert 1 <= workers <= 20
    assert workers * (strip + 2*halo) * width * engine._BYTES_PER_RENDER_PIXEL <= engine._memory_budget()


def test_falha_se_uma_unica_linha_com_halo_nao_couber(monkeypatch):
    monkeypatch.setattr(engine, "_memory_budget", lambda: 1024)
    with pytest.raises(ValueError, match="RAM"):
        engine._render_plan(16441, 20000, 70)


def test_falta_de_ram_nao_altera_geometria_do_lanczos(monkeypatch):
    monkeypatch.setattr(engine, "_available_cpu_count", lambda: 20)
    monkeypatch.setattr(engine, "_host_cpu_count", lambda: 20)
    monkeypatch.setattr(engine, "_memory_budget", lambda: 512 * 1024**2)
    first=engine._render_plan(2880,6400,70)
    monkeypatch.setattr(engine,"_memory_budget",lambda:2*1024**3)
    second=engine._render_plan(2880,6400,70)
    assert first[1] == second[1] == 512
    assert second[0] > first[0]


def test_folha_de_58_cm_usa_todas_as_threads_com_ram_comum(monkeypatch):
    # 16 GB com ~10 GB livres e 16 threads: o teto antigo permitia só 2 workers.
    monkeypatch.setattr(engine, "_available_cpu_count", lambda: 16)
    monkeypatch.setattr(engine, "_host_cpu_count", lambda: 16)
    monkeypatch.setattr(engine.resources, "available_memory", lambda: 10 * 1024**3)
    workers, rows = engine._render_plan(16441, 40000, 70)
    assert workers >= 8
    assert workers * (rows + 140) * 16441 * engine._BYTES_PER_RENDER_PIXEL <= 10 * 1024**3 // 2


def test_orcamento_nunca_passa_da_metade_da_ram_livre(monkeypatch):
    for free in (1 * 1024**3, 7 * 1024**3, 64 * 1024**3):
        monkeypatch.setattr(engine.resources, "available_memory", lambda free=free: free)
        assert engine._memory_budget() == free // 2


@pytest.mark.parametrize("width,halo", [(2880, 70), (8504, 70), (8504, 300), (16441, 70)])
def test_geometria_das_tiras_nao_depende_da_cpu(monkeypatch, width, halo):
    """A altura da tira define os bytes do PRT: precisa ser a mesma em todo PC."""
    monkeypatch.setattr(engine.resources, "available_memory", lambda: 64 * 1024**3)
    heights = set()
    for cpus in (1, 2, 3, 4, 8, 16, 64):
        monkeypatch.setattr(engine, "_available_cpu_count", lambda c=cpus: c)
        monkeypatch.setattr(engine, "_host_cpu_count", lambda c=cpus: c)
        heights.add(engine._render_plan(width, 40000, halo)[1])
    assert len(heights) == 1


def test_prt_identico_com_um_e_quatro_nucleos(monkeypatch, tmp_path):
    rng = np.random.default_rng(11)
    art = rng.integers(0, 256, (90, 160, 4), dtype=np.uint8)
    art[..., 3] = 0
    art[10:80, 15:145, 3] = 255
    source = tmp_path / "arte.png"
    Image.fromarray(art, "RGBA").save(source, dpi=(150, 150))
    outputs = []
    for cpus in (1, 4):
        monkeypatch.setattr(engine, "_available_cpu_count", lambda c=cpus: c)
        monkeypatch.setattr(engine, "_host_cpu_count", lambda c=cpus: c)
        # 8 cm a 720 dpi: largura em que a grade antiga mudava com a CPU.
        info = engine.Rip(Settings(label_enabled=False)).process(
            str(source), str(tmp_path / f"saida-{cpus}.PRT"), width_cm=8)
        outputs.append(Path(info["output_path"]).read_bytes())
    assert outputs[0] == outputs[1]


@pytest.mark.parametrize("unified", [True, False])
def test_cache_de_arquivos_inativo_nao_conta_como_ram_usada(monkeypatch, unified):
    """Merge Manus v0.8.111: o uso do cgroup inclui cache de disco que o kernel libera.

    Caso real: container com 14 GiB de limite, 11,6 GiB "usados" dos quais 10,9 GiB
    eram cache inativo; o RIP era recusado por falta de RAM durante a suíte.
    """
    if unified:
        files = {"/sys/fs/cgroup/memory.max": str(8 * 1024**3),
                 "/sys/fs/cgroup/memory.current": str(7 * 1024**3),
                 "/sys/fs/cgroup/memory.stat": f"anon 1\ninactive_file {5 * 1024**3}\nactive_file 9\n"}
    else:
        files = {"/sys/fs/cgroup/memory/memory.limit_in_bytes": str(8 * 1024**3),
                 "/sys/fs/cgroup/memory/memory.usage_in_bytes": str(7 * 1024**3),
                 "/sys/fs/cgroup/memory/memory.stat": f"inactive_file 1\ntotal_inactive_file {5 * 1024**3}\n"}
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(resources, "_read", lambda path: files.get(path, ""))
    assert resources.available_memory() == 6 * 1024**3


@pytest.mark.parametrize("stat,expected", [
    ("inactive_file x\n", 5 * 1024**3), ("inactive_file -5\n", 5 * 1024**3), ("", 5 * 1024**3),
    (f"inactive_file {99 * 1024**3}\n", 8 * 1024**3),   # cache > uso: no máximo o limite inteiro
])
def test_memory_stat_invalido_ou_exagerado_nao_inventa_ram(monkeypatch, stat, expected):
    files = {"/sys/fs/cgroup/memory.max": str(8 * 1024**3),
             "/sys/fs/cgroup/memory.current": str(3 * 1024**3),
             "/sys/fs/cgroup/memory.stat": stat}
    monkeypatch.setattr(resources, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(resources, "_read", lambda path: files.get(path, ""))
    assert resources.available_memory() == expected
