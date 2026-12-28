"""Leitura defensiva de requisições HTTP: enquadramento, cabeçalhos e JSON."""
import json
import socket
import time

MAX_JSON_DEPTH = 64
# O parser da biblioteca limita cada linha, mas não o bloco inteiro. Um teto
# agregado evita que muitas linhas válidas consumam memória antes da rota.
MAX_REQUEST_HEADER_FIELDS = 64
MAX_REQUEST_HEADER_BYTES = 64 * 1024


def _is_ascii_decimal(value):
    """Content-Length aceita somente dígitos ASCII segundo a sintaxe HTTP."""
    return isinstance(value, str) and bool(value) and value.isascii() and value.isdigit()


def _validate_request_framing(headers):
    """Rejeita framing ambíguo antes de ler um corpo de POST."""
    get_all = getattr(headers, "get_all", None)
    content_lengths = list(get_all("Content-Length") or []) if get_all else []
    if not content_lengths:
        value = headers.get("Content-Length")
        if value is not None:
            content_lengths = [value]
    if len(content_lengths) > 1:
        raise ValueError("Content-Length duplicado nao e aceito.")
    transfer_encodings = list(get_all("Transfer-Encoding") or []) if get_all else []
    if not transfer_encodings and headers.get("Transfer-Encoding") is not None:
        transfer_encodings = [headers.get("Transfer-Encoding")]
    if transfer_encodings:
        raise ValueError("Transfer-Encoding nao e suportado em requisicoes.")


def _validate_request_headers(headers):
    """Impõe orçamento explícito ao bloco de campos já parseado pelo stdlib."""
    items = list(headers.raw_items()) if hasattr(headers, "raw_items") else list(headers.items())
    if len(items) > MAX_REQUEST_HEADER_FIELDS:
        raise ValueError(f"A requisicao tem mais de {MAX_REQUEST_HEADER_FIELDS} cabecalhos.")
    total = 0
    for name, value in items:
        # O parser já validou a sintaxe de linha; contar UTF-8 aproxima o
        # tamanho recebido e impede que valores Unicode escapem do orçamento.
        total += len(name.encode("utf-8")) + 2 + len(value.encode("utf-8")) + 2
        if total > MAX_REQUEST_HEADER_BYTES:
            raise ValueError(f"Os cabecalhos excedem {MAX_REQUEST_HEADER_BYTES} bytes.")


def _json_object_without_duplicate_keys(pairs):
    """Constrói objetos JSON sem aceitar chaves repetidas ou semântica last-wins."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Chave JSON duplicada: {key[:80]}")
        result[key] = value
    return result


def _validate_json_depth(data):
    """Rejeita JSON HTTP excessivamente aninhado antes da recursão do decoder."""
    depth = 0
    in_string = False
    escaped = False
    for byte in data:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:  # barra invertida
                escaped = True
            elif byte == 0x22:  # aspas
                in_string = False
        elif byte == 0x22:
            in_string = True
        elif byte in (0x7B, 0x5B):  # { ou [
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise ValueError(f"JSON excede a profundidade maxima de {MAX_JSON_DEPTH}.")
        elif byte in (0x7D, 0x5D) and depth:
            depth -= 1


class _DeadlineHeaderReader:
    """Leitor mínimo de linhas que não renova o prazo a cada byte recebido."""

    def __init__(self, raw, connection, deadline):
        self.raw = raw
        self._connection = connection
        self._deadline = deadline

    def readline(self, limit=-1):
        if limit == 0:
            return b""
        data = bytearray()
        while limit < 0 or len(data) < limit:
            remaining = self._deadline - time.monotonic()
            if remaining <= 0:
                raise socket.timeout("Prazo total para leitura dos cabecalhos HTTP excedido.")
            previous_timeout = self._connection.gettimeout()
            self._connection.settimeout(
                remaining if previous_timeout is None else min(previous_timeout, remaining))
            try:
                chunk = self.raw.read(1)
            finally:
                self._connection.settimeout(previous_timeout)
            if not chunk:
                break
            data.extend(chunk)
            if chunk == b"\n":
                break
        return bytes(data)


def parse_json_object(data):
    """Objeto JSON do corpo, sem chaves repetidas nem aninhamento excessivo."""
    _validate_json_depth(data)
    result = json.loads(data or b"{}", object_pairs_hook=_json_object_without_duplicate_keys)
    if not isinstance(result, dict):
        raise ValueError("O corpo JSON precisa ser um objeto.")
    return result
