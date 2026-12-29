"""Regras do journal de um RIP, comuns ao painel, ao ``--watch`` e à linha de comando.

Cada caminho guarda o journal do seu jeito e avisa quem o usa; o que o journal
significa (qual PRT é dele, se o trabalho terminou, o que fica registrado) é
decidido só aqui, para uma correção valer nos três.
"""
import json
import os
import re
import secrets
import stat

from .paths import find_marked_output, read_archive_marker, write_archive_marker, write_json_atomic
from .prt import read_header

INFO_FIELDS = ("width_cm", "height_cm", "dpi_x", "dpi_y", "n_rows", "n_dots", "has_alpha")
SOURCE_DPI_FIELDS = ("source_dpi_x", "source_dpi_y", "source_dpi_assumed")


def journal_info(info):
    """Medidas do PRT gravadas no journal; faltar uma obrigatória é erro."""
    return {key: info[key] for key in INFO_FIELDS}


def new_print_id():
    """Identifica um pedido de impressão; o agente usa para não confundir reimpressão com repetição."""
    return secrets.token_hex(16)


def _saved_print_id(output):
    try:
        path = output + ".meta.json"
        if os.path.islink(path) or os.path.getsize(path) > 4096:
            return None
        with open(path, encoding="utf-8") as source:
            value = json.load(source).get("print_id")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) else None


def write_output_metadata(output, info, recovering=False, **extra):
    """Grava o sidecar ``.meta.json`` do PRT; ``extra`` vazio não é gravado.

    ``recovering`` refaz o sidecar de um RIP interrompido: o pedido é o mesmo, então
    o ``print_id`` já gravado continua valendo."""
    metadata = {key: info[key] for key in INFO_FIELDS + SOURCE_DPI_FIELDS if key in info}
    metadata.update({key: value for key, value in extra.items() if value})
    metadata["print_id"] = (_saved_print_id(output) if recovering else None) or new_print_id()
    write_json_atomic(output + ".meta.json", metadata, prefix=".meta.")


def marked_output(marker):
    """PRT deste journal: hash idêntico ao gravado antes da publicação e cabeçalho válido."""
    path = find_marked_output(marker)
    if path is None:
        return None
    try:
        read_header(path)
        return path
    except (OSError, ValueError, TypeError):
        return None


def require_same_source(signature, current):
    """Impede publicar um PRT que não corresponde mais à arte da entrada."""
    if current != signature:
        raise RuntimeError("A imagem de entrada mudou durante o RIP; o PRT não foi publicado.")


def never_published(marker):
    """O hash é gravado antes de publicar; sem hash, nenhuma saída deste trabalho pode existir."""
    return marker["phase"] == "processing" and not marker.get("output_sha256")


_TEMPORARY_PRT = re.compile(r"\..+\.prt\.[a-z0-9_]{8}\.part", re.IGNORECASE)


def still_unpublished(marker, printed_folder=None):
    """A queda veio com o PRT pronto, mas antes de ele ir para a pasta de saída?

    A prova é o temporário anotado no journal: publicar é a última coisa antes de apagá-lo.
    Se há cópia dele com nome final (na saída ou nos impressos), já foi publicado."""
    temporary = marker.get("temporary")
    if marker["phase"] != "processing" or not isinstance(temporary, str) or not os.path.isabs(temporary):
        return False
    if not _TEMPORARY_PRT.fullmatch(os.path.basename(temporary)):      # só um PRT temporário nosso serve de prova
        return False
    try:
        info = os.lstat(temporary)
    except (OSError, ValueError):
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1 or find_marked_output(marker):
        return False
    return not (printed_folder and find_marked_output(dict(marker, output_dir=os.path.realpath(printed_folder))))


def release_unpublished(folders, printed_folder=None):
    """Antes da limpeza ao abrir: deixa refazer as artes cujo PRT ficou pronto e não foi publicado."""
    released = []
    for folder in folders:
        try:
            names = [name for name in os.listdir(folder) if name.endswith(".autorip.json")]
        except OSError:
            continue
        for name in names:
            source = os.path.join(folder, name[:-len(".autorip.json")])
            marker = read_archive_marker(source)
            if marker and still_unpublished(marker, printed_folder):
                marker.pop("output_sha256", None)
                marker.pop("temporary", None)
                try:
                    write_archive_marker(source, marker)
                except OSError:
                    continue
                released.append(os.path.basename(source))
    return released


def reconcile(marker, output):
    """Decide como terminou um RIP interrompido e atualiza ``marker``.

    ``output`` vem de ``marked_output``. Devolve True se o journal mudou e
    precisa ser gravado. Não use quando ``never_published(marker)``.
    """
    phase = marker["phase"]
    if output:
        if phase == "success":
            return False
        marker.update(phase="success", target="done")
        return True
    if phase == "error":
        return False
    if phase == "processing":
        reason = "Publicação ambígua: hash preparado, mas a saída correspondente não foi encontrada."
    elif not marker.get("output_sha256"):
        reason = "Marcador sem hash verificável; PRT não pode ser associado com segurança."
    else:
        reason = "PRT correspondente ao hash do journal não foi encontrado; revisão manual necessaria."
    marker.update(phase="error", target="error", error=reason)
    return True
