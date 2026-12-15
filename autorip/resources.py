"""Recursos disponíveis ao processo, sem dependências opcionais."""
import math
import os
import posixpath
import sys


# Os arquivos consultados em /proc e cgroup são pequenos arquivos de estado.
# Uma montagem anômala não deve permitir que a detecção de recursos leia uma
# quantidade arbitrária de dados durante a inicialização do RIP.
MAX_RESOURCE_FILE_BYTES = 64 * 1024


def _read(path):
    try:
        with open(path, "rb") as source:
            raw = source.read(MAX_RESOURCE_FILE_BYTES + 1)
        if len(raw) > MAX_RESOURCE_FILE_BYTES:
            return ""
        return raw.decode("ascii").strip()
    except (OSError, UnicodeError):
        return ""


def _cpu_quota_value(text):
    """Converte uma linha de quota cgroup em CPUs, ou ``None`` se inválida."""
    fields = text.split()
    if len(fields) != 2 or fields[0] == "max":
        return None
    try:
        quota, period = (int(value) for value in fields)
    except ValueError:
        return None
    if quota <= 0 or period <= 0:
        return None
    # Avoid float conversion: very large cgroup values can lose integer
    # precision and undercount the number of CPUs by one.
    return max(1, (quota + period - 1) // period)


def cpu_quota():
    """Quota cgroup v2/v1 em CPUs; None quando não há limite conhecido."""
    if sys.platform != "linux":
        return None
    limits = []
    for quota_path, period_path, unified in _cgroup_cpu_paths():
        if unified:
            quota = _cpu_quota_value(_read(quota_path))
        else:
            try:
                quota_value, period = int(_read(quota_path)), int(_read(period_path))
            except ValueError:
                continue
            quota = (max(1, (quota_value + period - 1) // period)
                     if quota_value > 0 and period > 0 else None)
        if quota is not None:
            limits.append(quota)
    return min(limits) if limits else None


def _cgroup_cpu_paths():
    """Retorna arquivos de quota CPU do cgroup atual até os ancestrais."""
    paths = []
    for line in _read("/proc/self/cgroup").splitlines():
        try:
            _hierarchy, controllers, cgroup = line.split(":", 2)
        except ValueError:
            continue
        if not cgroup.startswith("/") or ".." in cgroup.split("/"):
            continue
        if controllers == "":
            mount, unified = "/sys/fs/cgroup", True
        elif "cpu" in controllers.split(","):
            mount, unified = "/sys/fs/cgroup/cpu", False
        else:
            continue
        directory = posixpath.normpath(posixpath.join(mount, cgroup.lstrip("/")))
        root = posixpath.normpath(mount)
        while directory == root or directory.startswith(root + "/"):
            if unified:
                paths.append((posixpath.join(directory, "cpu.max"), None, True))
            else:
                paths.append((posixpath.join(directory, "cpu.cfs_quota_us"),
                              posixpath.join(directory, "cpu.cfs_period_us"), False))
            if directory == root:
                break
            directory = posixpath.dirname(directory)
    # Fallback para ambientes sem /proc/self/cgroup ou com montagem não padrão.
    paths.extend((quota, period, unified) for quota, period, unified in (
        ("/sys/fs/cgroup/cpu.max", None, True),
        ("/sys/fs/cgroup/cpu/cpu.cfs_quota_us",
         "/sys/fs/cgroup/cpu/cpu.cfs_period_us", False),
    ))
    return list(dict.fromkeys(paths))


def _cgroup_memory_pairs():
    """Retorna arquivos de memória do cgroup atual até a raiz da hierarquia."""
    pairs = []
    for line in _read("/proc/self/cgroup").splitlines():
        try:
            _hierarchy, controllers, cgroup = line.split(":", 2)
        except ValueError:
            continue
        if not cgroup.startswith("/") or ".." in cgroup.split("/"):
            continue
        if controllers == "":
            mount, maximum, current = "/sys/fs/cgroup", "memory.max", "memory.current"
        elif "memory" in controllers.split(","):
            mount = "/sys/fs/cgroup/memory"
            maximum, current = "memory.limit_in_bytes", "memory.usage_in_bytes"
        else:
            continue
        directory = posixpath.normpath(posixpath.join(mount, cgroup.lstrip("/")))
        root = posixpath.normpath(mount)
        while directory == root or directory.startswith(root + "/"):
            pairs.append((posixpath.join(directory, maximum), posixpath.join(directory, current)))
            if directory == root:
                break
            directory = posixpath.dirname(directory)
    # Compatibilidade com ambientes que não expõem /proc/self/cgroup ou que
    # montam os controladores diretamente na raiz esperada.
    pairs.extend((maximum, current) for maximum, current in (
        ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
        ("/sys/fs/cgroup/memory/memory.limit_in_bytes", "/sys/fs/cgroup/memory/memory.usage_in_bytes"),
    ))
    return list(dict.fromkeys(pairs))


def _inactive_file_bytes(directory):
    """Cache de arquivos inativo do cgroup (memory.stat), 0 se ausente ou inválido.

    No cgroup v1 ``total_inactive_file`` inclui os filhos e vale mais que o
    ``inactive_file`` local; no v2 só existe ``inactive_file``.
    """
    found = {}
    for line in _read(posixpath.join(directory, "memory.stat")).splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0] in ("total_inactive_file", "inactive_file"):
            try:
                found[fields[0]] = max(0, int(fields[1]))
            except ValueError:
                found[fields[0]] = 0
    return found.get("total_inactive_file", found.get("inactive_file", 0))


def available_memory():
    """RAM disponível em bytes, incluindo limite do container, se conhecido."""
    limits = []
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
                    (name, ctypes.c_uint64) for name in
                    ("total_phys", "avail_phys", "total_page", "avail_page",
                     "total_virtual", "avail_virtual", "avail_extended")]

            status = MemoryStatus()
            status.length = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                limits.append(status.avail_phys)

            class BasicLimitInformation(ctypes.Structure):
                _fields_ = [("per_process_user_time", ctypes.c_int64),
                            ("per_job_user_time", ctypes.c_int64),
                            ("limit_flags", wintypes.DWORD),
                            ("minimum_working_set", ctypes.c_size_t),
                            ("maximum_working_set", ctypes.c_size_t),
                            ("active_process_limit", wintypes.DWORD),
                            ("affinity", ctypes.c_size_t),
                            ("priority_class", wintypes.DWORD),
                            ("scheduling_class", wintypes.DWORD)]

            class IoCounters(ctypes.Structure):
                _fields_ = [(name, ctypes.c_uint64) for name in
                            ("read_ops", "write_ops", "other_ops", "read_bytes", "write_bytes", "other_bytes")]

            class ExtendedLimitInformation(ctypes.Structure):
                _fields_ = [("basic", BasicLimitInformation), ("io", IoCounters),
                            ("process_memory_limit", ctypes.c_size_t),
                            ("job_memory_limit", ctypes.c_size_t),
                            ("peak_process_memory_used", ctypes.c_size_t),
                            ("peak_job_memory_used", ctypes.c_size_t)]

            class MemoryUsageInformation(ctypes.Structure):
                _fields_ = [("job_memory", ctypes.c_uint64), ("peak_job_memory", ctypes.c_uint64)]

            # NULL asks for the current process's job; querying it is supported
            # only when the process is actually assigned to one.
            job_limits = ExtendedLimitInformation()
            query = ctypes.windll.kernel32.QueryInformationJobObject
            if query(None, 9, ctypes.byref(job_limits), ctypes.sizeof(job_limits), None):
                flags = job_limits.basic.limit_flags
                job_limit = job_limits.job_memory_limit if flags & 0x200 else 0
                if job_limit > 0:
                    usage = MemoryUsageInformation()
                    if query(None, 28, ctypes.byref(usage), ctypes.sizeof(usage), None):
                        limits.append(max(0, job_limit - usage.job_memory))
        except (AttributeError, OSError):
            pass
    elif sys.platform == "linux":
        for line in _read("/proc/meminfo").splitlines():
            if line.startswith("MemAvailable:"):
                try:
                    available_kib = int(line.split()[1])
                    if available_kib >= 0:
                        limits.append(available_kib * 1024)
                except (ValueError, IndexError):
                    pass
                break
        for maximum, current in _cgroup_memory_pairs():
            try:
                maximum_bytes = int(_read(maximum))
                current_bytes = int(_read(current))
                # cgroup v1 usa um valor próximo de LONG_MAX para "sem limite".
                if 0 <= maximum_bytes < 2**60 and 0 <= current_bytes:
                    # O uso do cgroup inclui o cache de arquivos, que o kernel
                    # libera sob pressão. Como o Docker/Kubernetes ("working
                    # set"), desconte o cache inativo; senão um container com
                    # muito cache de disco recusa o RIP por "falta" de RAM.
                    current_bytes -= min(current_bytes, _inactive_file_bytes(posixpath.dirname(current)))
                    limits.append(max(0, maximum_bytes - current_bytes))
            except ValueError:
                continue
    if not limits:
        try:
            available = os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
            if available < 0:
                return None
            limits.append(available)
        except (AttributeError, OSError, ValueError):
            return None
    return min(limits)
