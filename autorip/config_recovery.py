"""Um autorip.json danificado não pode impedir o AutoRIP de abrir.

Cada configuração que carrega bem ganha uma cópia ao lado. Quando o arquivo não
carrega mais, ele é guardado com outro nome e a cópia volta ao lugar; sem cópia,
o programa abre com os padrões e com o automático desligado, para nada ser
impresso com o perfil errado antes de alguém conferir.
"""
import os
import time

from .config import MAX_CONFIG_BYTES, Settings
from .paths import patiently, publish_unique_file, sync_directory

COPY_SUFFIX = ".copia"
RECOVERED = ("O arquivo de configurações estava danificado. As configurações voltaram da última cópia boa "
             "({when}); confira se falta alguma mudança recente.")
RESET = ("O arquivo de configurações estava danificado e não havia cópia. O AutoRIP abriu com os valores de fábrica "
         "e com o automático desligado: confira o perfil ICC, as pastas e a tinta antes de imprimir.")


def keep_copy(path):
    """Guarda ao lado uma cópia do arquivo que acabou de carregar ou de ser salvo."""
    temporary = path + COPY_SUFFIX + ".tmp"
    try:
        with open(path, "rb") as source:
            data = source.read(MAX_CONFIG_BYTES + 1)
        try:
            with open(path + COPY_SUFFIX, "rb") as current:
                if current.read(MAX_CONFIG_BYTES + 1) == data:
                    return
        except OSError:
            pass
        fd = os.open(temporary, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as target:
            target.write(data)
            target.flush()
            os.fsync(target.fileno())
        patiently(os.replace, temporary, path + COPY_SUFFIX)
        sync_directory(os.path.dirname(os.path.abspath(path)))
    except OSError:
        try:
            os.remove(temporary)
        except OSError:
            pass


def load_settings(path, base=None):
    """(configuração, aviso): o aviso só existe quando o arquivo estava danificado."""
    try:
        return Settings.load(path, base=base), ""
    except (ValueError, TypeError, AttributeError, RecursionError):
        pass
    damaged = path + time.strftime(".danificado-%Y-%m-%d-%H%M%S")
    copy = path + COPY_SUFFIX
    try:
        settings, when = Settings.load(copy, base=base) if os.path.isfile(copy) else None, ""
        if settings is not None:
            when = time.strftime("%d/%m/%Y %H:%M", time.localtime(os.path.getmtime(copy)))
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        settings = None
    if settings is None:
        settings, notice = Settings(), RESET
        settings.auto_mode = False
        if base is not None:
            settings.canonicalize_folders(base)
        settings.validate()
    else:
        notice = RECOVERED.format(when=when)
    publish_unique_file(path, damaged)            # nada é apagado: o original fica para conferência
    settings.save(path)
    return settings, notice
