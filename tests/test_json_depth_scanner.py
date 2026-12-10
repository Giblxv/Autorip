"""A pré-validação de profundidade JSON deve ignorar delimitadores dentro de strings."""
import json

import pytest

from autorip import server


@pytest.mark.parametrize(
    "text",
    [
        "colchetes [ ] e chaves { } literais",
        'aspas escapadas: "[{}]" e separadores , :',
        "barra simples " + "\\" + " antes de [ ]",
        "barras pares " + "\\" * 2 + ' e aspas: " { [ ] }',
        "barras ímpares " + "\\" * 3 + ' e aspas: " ] } [ {',
        "çãó e delimitadores [ { ] }",
    ],
)
def test_scanner_considera_escapes_e_delimitadores_em_strings(text):
    encoded_text = json.dumps(text, ensure_ascii=False).encode("utf-8")
    assert json.loads(encoded_text) == text

    # Um objeto raiz mais MAX_JSON_DEPTH - 1 listas atinge exatamente o limite.
    at_limit = (b'{"payload":' + b"[" * (server.MAX_JSON_DEPTH - 1)
                + encoded_text + b"]" * (server.MAX_JSON_DEPTH - 1) + b"}")
    server._validate_json_depth(at_limit)
    json.loads(at_limit)

    # Um nível adicional deve ser identificado mesmo quando o texto contém
    # combinações de aspas e barras que parecem delimitadores ao scanner.
    over_limit = (b'{"payload":' + b"[" * server.MAX_JSON_DEPTH
                  + encoded_text + b"]" * server.MAX_JSON_DEPTH + b"}")
    with pytest.raises(ValueError, match="profundidade maxima"):
        server._validate_json_depth(over_limit)
