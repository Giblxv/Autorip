"""Hot folder no Google Drive via app oficial "Google Drive para computador".

O app espelha o Drive como uma pasta local (no Windows, normalmente
``G:\\Meu Drive``; no modo espelhamento, ``%USERPROFILE%\\Meu Drive``). O AutoRIP
apenas detecta essa pasta e sugere ``<Meu Drive>\\AutoRIP\\Entrada`` como hot
folder: nenhuma credencial, token ou acesso de rede próprio é necessário.
"""
import glob
import os
import string
import sys
import threading
import time

MY_DRIVE_NAMES = ("Meu Drive", "My Drive", "Mi unidad")
HOT_FOLDER_PARTS = ("AutoRIP", "Entrada")
# Arquivos que chegam pela sincronização podem ser gravados em etapas; espere
# mais antes de considerar o arquivo estável numa pasta do Drive.
STABLE_WAIT_SECONDS = 2.0
LOCAL_STABLE_WAIT_SECONDS = 0.5
CACHE_SECONDS = 60.0

_cache_lock = threading.Lock()
_cache = (0.0, ())


def _windows_drive_letters():
    """Letras C:..Z: locais; ignora unidades de rede, CD e sem mídia (podem travar)."""
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        mask = kernel32.GetLogicalDrives()
    except Exception:
        return []
    letters = []
    for index, letter in enumerate(string.ascii_uppercase):
        if index < 2 or not mask & (1 << index):
            continue
        # 2 = removível, 3 = fixa (o Drive para computador monta como fixa).
        try:
            drive_type = kernel32.GetDriveTypeW(f"{letter}:\\")
        except (OSError, ValueError, TypeError):
            # Uma unidade pode desaparecer ou deixar de responder entre a
            # máscara e a consulta. Preserve as demais unidades detectadas.
            continue
        if drive_type in (2, 3):
            letters.append(letter)
    return letters


def _candidate_roots(platform=None, home=None, letters=None):
    platform = platform or sys.platform
    home = home or os.path.expanduser("~")
    candidates = []
    if platform == "win32":
        for letter in (letters if letters is not None else _windows_drive_letters()):
            candidates.extend(f"{letter}:\\{name}" for name in MY_DRIVE_NAMES)
    if platform == "darwin":
        for account in sorted(glob.glob(os.path.join(home, "Library", "CloudStorage", "GoogleDrive-*"))):
            candidates.extend(os.path.join(account, name) for name in MY_DRIVE_NAMES)
    # Modo espelhamento e o antigo "Backup e sincronização".
    candidates.extend(os.path.join(home, name) for name in MY_DRIVE_NAMES)
    candidates.append(os.path.join(home, "Google Drive"))
    return candidates


def find_roots(platform=None, home=None, letters=None):
    """Pastas "Meu Drive" existentes neste computador, sem duplicatas."""
    roots, seen = [], set()
    for path in _candidate_roots(platform, home, letters):
        try:
            if not os.path.isdir(path) or os.path.islink(path):
                continue
        except OSError:
            continue
        key = os.path.normcase(os.path.realpath(path))
        if key not in seen:
            seen.add(key)
            roots.append(path)
    return roots


def cached_roots():
    """find_roots() com cache curto: a varredura roda a cada poucos segundos."""
    global _cache
    now = time.monotonic()
    with _cache_lock:
        stamp, roots = _cache
        if stamp and now - stamp < CACHE_SECONDS:
            return list(roots)
    try:
        roots = tuple(find_roots())
    except (OSError, ValueError):
        # A pasta montada pode desaparecer ou ficar temporariamente
        # inacessível enquanto o painel consulta o estado. A descoberta é
        # apenas uma sugestão: não deixe uma falha transitória derrubar o
        # endpoint nem apague uma detecção válida já conhecida.
        with _cache_lock:
            return list(_cache[1])
    # A descoberta pode demorar em volumes montados. O TTL deve começar
    # depois dela, não no início da operação.
    completed_at = time.monotonic()
    with _cache_lock:
        stamp, cached = _cache
        # Outra thread pode ter concluído uma descoberta mais recente enquanto
        # esta varredura estava fora do lock. Não sobrescreva esse resultado.
        if stamp and completed_at - stamp < CACHE_SECONDS:
            return list(cached)
        _cache = (completed_at, roots)
    return list(roots)


def clear_cache():
    global _cache
    with _cache_lock:
        _cache = (0.0, ())


def suggested_hot_folder(root):
    return os.path.join(root, *HOT_FOLDER_PARTS)


def suggestions(roots=None):
    """Hot folders sugeridas para o painel: [{"root", "hot_folder"}]."""
    roots = cached_roots() if roots is None else roots
    return [{"root": root, "hot_folder": suggested_hot_folder(root)} for root in roots]


def is_drive_path(path, roots=None):
    """True quando ``path`` fica dentro de uma pasta do Google Drive detectada."""
    if not isinstance(path, str) or not path:
        return False
    roots = cached_roots() if roots is None else roots
    try:
        target = os.path.normcase(os.path.realpath(path))
    except (OSError, ValueError):
        return False
    for root in roots:
        try:
            base = os.path.normcase(os.path.realpath(root))
            if os.path.commonpath((base, target)) == base:
                return True
        except (OSError, ValueError):
            continue
    return False


def stable_wait(path, roots=None):
    return STABLE_WAIT_SECONDS if is_drive_path(path, roots) else LOCAL_STABLE_WAIT_SECONDS
