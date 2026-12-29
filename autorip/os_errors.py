"""Falhas do Windows e do disco explicadas para o operador.

O Python descreve essas falhas em inglês e com o caminho interno do arquivo
("[WinError 32] The process cannot access the file..."). Aqui viram uma frase com
o que fazer; o detalhe técnico continua no registro.
"""
import errno
import os

_DISK_FULL = "O disco está cheio. Libere espaço e tente de novo."
_IN_USE = "{file} está aberto em outro programa (PrintExp, antivírus ou editor?). Feche e tente de novo."
_DENIED = "Sem permissão para usar {file}. Confira se está aberto em outro programa e se a pasta permite gravar."
_NETWORK = "A pasta de rede não respondeu. Confira se o outro computador está ligado e na mesma rede."
_READ_ONLY = "O disco está protegido contra gravação. Escolha outra pasta nos Ajustes."
_NOT_READY = "A unidade não está pronta. Confira se o pendrive ou HD externo está conectado."
_TOO_LONG = "O nome ou o caminho do arquivo é longo demais. Encurte o nome e tente de novo."
_MISSING = "{file} não foi encontrado. Confira se foi movido, renomeado ou apagado."
_DEVICE = "Falha ao ler ou gravar no disco. Confira o cabo ou a unidade e tente de novo."

_BY_WINERROR = {
    2: _MISSING, 3: _MISSING, 5: _DENIED, 19: _READ_ONLY, 21: _NOT_READY, 32: _IN_USE, 33: _IN_USE,
    39: _DISK_FULL, 53: _NETWORK, 59: _NETWORK, 64: _NETWORK, 67: _NETWORK, 112: _DISK_FULL,
    121: _NETWORK, 206: _TOO_LONG, 1117: _DEVICE, 1224: _IN_USE, 1231: _NETWORK,
}
_BY_ERRNO = {
    errno.ENOSPC: _DISK_FULL, errno.EDQUOT: _DISK_FULL, errno.EACCES: _DENIED, errno.EPERM: _DENIED,
    errno.EROFS: _READ_ONLY, errno.ENAMETOOLONG: _TOO_LONG, errno.ENOENT: _MISSING, errno.EIO: _DEVICE,
    errno.EHOSTDOWN: _NETWORK, errno.EHOSTUNREACH: _NETWORK, errno.ENETUNREACH: _NETWORK, errno.EBUSY: _IN_USE,
}


def is_disk_full(exc):
    return (isinstance(exc, OSError)
            and _DISK_FULL in (_BY_WINERROR.get(getattr(exc, "winerror", None)), _BY_ERRNO.get(exc.errno)))


def operator_os_error(exc):
    """Mensagem em português para uma falha de arquivo, disco ou memória; ``None`` se não for o caso."""
    if isinstance(exc, MemoryError):
        return "Faltou memória para esta arte. Feche outros programas ou reduza a largura e tente de novo."
    if not isinstance(exc, OSError):
        return None
    message = _BY_WINERROR.get(getattr(exc, "winerror", None)) or _BY_ERRNO.get(exc.errno)
    if message is None:
        return None
    name = exc.filename if isinstance(exc.filename, (str, bytes)) else ""
    name = os.path.basename(os.fsdecode(name).replace("\\", "/").rstrip("/"))
    return message.format(file=f"“{name}”" if name else "O arquivo" if message[0] == "{" else "o arquivo")
