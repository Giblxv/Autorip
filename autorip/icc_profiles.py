"""Perfis ICC de impressora: conferir, guardar uma cópia e listar os que já estão no computador."""
import io
import os
import re
import tempfile
import threading

from PIL import ImageCms

from .paths import patiently

MAX_ICC_BYTES = 32 * 1024 * 1024
MAX_LISTED = 200
_SUFFIXES = (".icc", ".icm")
_BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_SPACES = {"RGB": "RGB, de monitor ou câmera", "GRAY": "de tons de cinza", "Lab": "Lab"}


def describe(data):
    """Nome do perfil CMYK em ``data``. Qualquer outro arquivo vira ``ValueError`` que o operador entende."""
    # A assinatura do formato fica sempre nos bytes 36 a 39; sem ela nem vale chamar o LittleCMS.
    if len(data) < 132 or data[36:40] != b"acsp":
        raise ValueError("Este arquivo não é um perfil ICC. Procure um arquivo .icc ou .icm.")
    broken = "Este perfil ICC está danificado ou incompleto. Copie o arquivo de novo."
    if int.from_bytes(data[:4], "big") > len(data):
        raise ValueError(broken)
    try:
        profile = ImageCms.ImageCmsProfile(io.BytesIO(data)).profile
        space = profile.xcolor_space.strip()
        name = (profile.profile_description or "").strip()
    except Exception as exc:                       # o LittleCMS avisa arquivo cortado de vários jeitos
        raise ValueError(broken) from exc
    if space != "CMYK":
        raise ValueError(f"Este perfil é {_SPACES.get(space, space)}. O AutoRIP precisa do perfil CMYK da impressora.")
    try:                                           # cabeçalho bom não garante as tabelas de cor
        ImageCms.buildTransform(ImageCms.createProfile("sRGB"), ImageCms.ImageCmsProfile(io.BytesIO(data)), "RGB", "CMYK")
    except Exception as exc:
        raise ValueError(broken) from exc
    return name


def _read(path):
    with open(path, "rb") as source:
        data = source.read(MAX_ICC_BYTES + 1)
    if len(data) > MAX_ICC_BYTES:
        raise ValueError("Perfil ICC acima de 32 MB.")
    return data


def folder(home):
    return os.path.join(home, "icc")


def _windows_folder():
    root = os.environ.get("SystemRoot") if os.name == "nt" else ""
    return os.path.join(root, "System32", "spool", "drivers", "color") if root else ""


_storing = threading.Lock()


def store(home, filename, data):
    """Guarda o perfil na pasta do AutoRIP, para ele não sumir com o pen drive ou com a pasta Downloads."""
    name = describe(data)
    base = _BAD_NAME.sub("_", os.path.basename(str(filename).replace("\\", "/"))).strip(" .")
    stem, suffix = os.path.splitext(base)
    suffix = suffix.lower() if suffix.lower() in _SUFFIXES else ".icc"
    stem = stem.strip(" .")[:120] or "perfil"
    target_dir = folder(home)
    os.makedirs(target_dir, exist_ok=True)
    with _storing:                                 # dois envios juntos: o segundo só olha a pasta quando o primeiro acabou
        number = 1
        while True:
            target = os.path.join(target_dir, f"{stem}{'' if number == 1 else f' ({number})'}{suffix}")
            if not os.path.lexists(target):
                break
            try:
                if patiently(_read, target) == data:
                    return target, name                # o mesmo perfil de novo não vira cópia
            except (OSError, ValueError):
                pass
            number += 1
        descriptor, temporary = tempfile.mkstemp(prefix=".icc.", suffix=".tmp", dir=target_dir)
        try:
            with os.fdopen(descriptor, "wb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            patiently(os.replace, temporary, target)
        except BaseException:
            try:
                os.remove(temporary)
            except OSError:
                pass
            raise
        return target, name


def available(home, current="", folders=None):
    """Perfis CMYK prontos para escolher: os guardados, os instalados no Windows e o que está em uso."""
    found, seen = [], set()
    places = [folder(home), _windows_folder()] if folders is None else folders
    paths = [current] if current else []
    for place in places:
        try:
            names = sorted(os.listdir(place), key=str.casefold) if place else []
        except OSError:
            continue
        paths += [os.path.join(place, name) for name in names if name.lower().endswith(_SUFFIXES)]
    for path in paths:
        key = os.path.normcase(os.path.abspath(path))
        if key in seen or len(found) >= MAX_LISTED:
            continue
        seen.add(key)
        try:
            name = describe(_read(path))
        except (OSError, ValueError):
            continue
        found.append({"path": path, "file": os.path.basename(path), "name": name})
    return found


def problem(path):
    """Por que o perfil em ``path`` não serve, ou texto vazio quando serve."""
    if not os.path.isfile(path):
        return "O perfil ICC não está mais neste caminho. Escolha o arquivo de novo."
    try:
        describe(_read(path))
    except ValueError as exc:
        return str(exc)
    except OSError:
        return "Não foi possível abrir o perfil ICC. Confira se o arquivo não está bloqueado."
    return ""
