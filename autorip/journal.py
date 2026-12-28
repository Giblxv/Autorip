"""Regras do journal de um RIP, comuns ao painel, ao ``--watch`` e à linha de comando.

Cada caminho guarda o journal do seu jeito e avisa quem o usa; o que o journal
significa (qual PRT é dele, se o trabalho terminou, o que fica registrado) é
decidido só aqui, para uma correção valer nos três.
"""
import json
import os
import re
import secrets

from .paths import find_marked_output, write_json_atomic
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
        reason = "Publicacao ambigua: hash preparado, mas a saida correspondente nao foi encontrada."
    elif not marker.get("output_sha256"):
        reason = "Marcador sem hash verificavel; PRT nao pode ser associado com seguranca."
    else:
        reason = "PRT correspondente ao hash do journal nao foi encontrado; revisao manual necessaria."
    marker.update(phase="error", target="error", error=reason)
    return True
