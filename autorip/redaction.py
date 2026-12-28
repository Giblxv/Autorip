"""Remove endereços, caminhos e e-mails do registro que vai para o suporte."""
import re
from urllib.parse import urlparse

_DIAGNOSTIC_POSIX_PATH = re.compile(r"(?<![\w])/(?:[^\s/]+/)+[^\s,;:()<>\"]*")
_DIAGNOSTIC_WINDOWS_PATH = re.compile(r"(?<![\w])[A-Za-z]:[\\/](?:[^\s\\/:]+[\\/])*[^\s,;:()<>\"]*")
_DIAGNOSTIC_URL = re.compile(r"https?://[^\s,;<>\"]+")
_DIAGNOSTIC_EMAIL = re.compile(r"(?<![\w.+-])[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+")


def _redact_diagnostic_log(line):
    """Retorna uma linha segura para compartilhar com o suporte."""
    text = str(line)
    urls = []

    def hide_url(match):
        urls.append(match.group(0))
        return f"__AUTORIP_DIAGNOSTIC_URL_{len(urls) - 1}__"

    text = _DIAGNOSTIC_URL.sub(hide_url, text)
    text = _DIAGNOSTIC_WINDOWS_PATH.sub("(caminho oculto)", text)
    text = _DIAGNOSTIC_POSIX_PATH.sub("(caminho oculto)", text)
    text = _DIAGNOSTIC_EMAIL.sub("(e-mail oculto)", text)
    text = re.sub(r"(Observação em [^:]+):.*", r"\1: (observação oculta)", text)
    for index, url in enumerate(urls):
        parsed = urlparse(url)
        host = parsed.hostname or "?"
        text = text.replace(f"__AUTORIP_DIAGNOSTIC_URL_{index}__",
                            f"{parsed.scheme}://{host}/… (URL oculta)")
    return text
