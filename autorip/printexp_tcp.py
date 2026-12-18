"""Envio experimental de um PRT pronto ao receptor TCP do PrintExp.

O protocolo do receptor do PrintExp (NWReceive, seção ``[TCP_IP]`` do
Project.ini, porta 9100 em instalações conhecidas) não é público. Este envio é
o caso mais simples, como numa porta de impressão "crua": conecta, manda os
bytes do arquivo, encerra o envio e registra o que o receptor responder (até
alguns segundos). Uma conexão aceita NÃO prova que o PrintExp aceitou o
trabalho: confira a fila do PrintExp. Desligado por padrão
(``printexp_tcp_send``); nunca reenvia sozinho, para não duplicar impressões.
"""
from __future__ import annotations

import math
import os
import socket
import time

from .printexp_network import printer_endpoint

CHUNK_BYTES = 1 << 20
CONNECT_SECONDS = 5.0
SEND_SECONDS = 60.0
REPLY_SECONDS = 3.0
MAX_REPLY_BYTES = 4096


class SendError(RuntimeError):
    """Mensagem para o painel: o envio não foi feito ou não terminou.

    ``sent``: bytes que o receptor já aceitou. Acima de zero, o PrintExp pode ter
    recebido o PRT (até inteiro): o painel pede confirmação antes de reenviar."""

    def __init__(self, message, sent=0):
        super().__init__(message)
        self.sent = sent


def _printable(data):
    text = data.decode("latin-1")
    return "".join(ch if ch.isprintable() or ch in "\r\n\t" else "·" for ch in text)


def _file_signature(stat):
    """Identidade do arquivo. Só compare assinaturas tiradas pela mesma API:
    no Windows (Python 3.12+) os.stat e os.fstat devolvem st_dev/st_ino em
    formatos diferentes para o mesmo arquivo."""
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def send_file(path, host, port, *, connect=socket.create_connection, reply_seconds=REPLY_SECONDS,
              send_seconds=SEND_SECONDS):
    """Manda ``path`` para ``host:port`` e devolve o que aconteceu (bytes, tempo, resposta)."""
    if (isinstance(reply_seconds, bool) or not isinstance(reply_seconds, (int, float))
            or not math.isfinite(reply_seconds) or reply_seconds < 0):
        raise ValueError("O prazo da resposta precisa ser um número finito não negativo.")
    if (isinstance(send_seconds, bool) or not isinstance(send_seconds, (int, float))
            or not math.isfinite(send_seconds) or send_seconds <= 0):
        raise ValueError("O prazo do envio precisa ser um número finito positivo.")
    reply_seconds, send_seconds = float(reply_seconds), float(send_seconds)
    host, port = printer_endpoint(host, port)
    if not path or not os.path.isfile(path):
        raise SendError("O arquivo PRT deste trabalho não existe mais na pasta de saída.")
    initial = os.stat(path)
    size = initial.st_size
    initial_signature = _file_signature(initial)
    started = time.monotonic()
    sent = 0
    try:
        sock = connect((host, port), timeout=CONNECT_SECONDS)
    except OSError as exc:
        raise SendError(f"Sem conexão com {host}:{port} ({exc.__class__.__name__}). Confira se o PrintExp "
                        "está aberto no modo de recepção TCP, o IP e a porta.") from exc
    reply, peer_closed = b"", False
    with sock:
        try:
            send_deadline = time.monotonic() + send_seconds
            with open(path, "rb") as handle:
                before = os.fstat(handle.fileno())
                if _file_signature(os.stat(path)) != initial_signature:
                    raise SendError("O arquivo PRT mudou antes do envio começar; confira a fila do PrintExp "
                                    "antes de tentar novamente.")
                while True:
                    chunk = handle.read(CHUNK_BYTES)
                    if not chunk:
                        break
                    sender = getattr(sock, "send", None)
                    if sender is None:
                        remaining = send_deadline - time.monotonic()
                        if remaining <= 0:
                            raise socket.timeout("prazo do envio esgotado")
                        sock.settimeout(remaining)
                        sock.sendall(chunk)
                        sent += len(chunk)
                        continue
                    offset = 0
                    while offset < len(chunk):
                        remaining = send_deadline - time.monotonic()
                        if remaining <= 0:
                            raise socket.timeout("prazo do envio esgotado")
                        sock.settimeout(remaining)
                        written = sender(chunk[offset:])
                        if not isinstance(written, int) or written <= 0:
                            raise OSError("o socket não aceitou dados")
                        offset += written
                        sent += written
                after = os.fstat(handle.fileno())
                if (sent != size or _file_signature(before) != _file_signature(after)
                        or _file_signature(os.stat(path)) != initial_signature):
                    raise SendError(f"O arquivo PRT mudou durante o envio ({sent} de {size} bytes enviados). "
                                    "Não reenvie sem conferir a fila do PrintExp.", sent=sent)
        except OSError as exc:
            raise SendError(f"O envio parou em {sent} de {size} bytes ({exc.__class__.__name__}): o receptor "
                            "fechou ou recusou os dados. Não reenvie sem conferir a fila do PrintExp.",
                            sent=sent) from exc
        try:
            sock.shutdown(socket.SHUT_WR)
        except OSError as exc:
            raise SendError(
                f"O PRT foi enviado ({sent} de {size} bytes), mas o fim do envio não pôde ser sinalizado "
                f"({exc.__class__.__name__}). Não reenvie sem conferir a fila do PrintExp.", sent=sent
            ) from exc
        reply_deadline = time.monotonic() + reply_seconds
        try:
            while len(reply) < MAX_REPLY_BYTES:
                remaining = reply_deadline - time.monotonic()
                if remaining <= 0:
                    break
                sock.settimeout(remaining)
                data = sock.recv(MAX_REPLY_BYTES - len(reply))
                if not data:
                    peer_closed = True
                    break
                reply += data
        except socket.timeout:
            pass
        except OSError:
            peer_closed = True
    return dict(host=host, port=port, bytes=sent, size=size, seconds=round(time.monotonic() - started, 2),
                peer_closed=peer_closed, reply_bytes=len(reply), reply_hex=reply[:64].hex(),
                reply_text=_printable(reply[:300]))


def summary(name, result):
    """Linha do log do AutoRIP para um envio."""
    reply = (f"resposta {result['reply_bytes']} bytes: {result['reply_text']!r} (hex {result['reply_hex']})"
             if result["reply_bytes"] else "sem resposta")
    closed = "receptor fechou a conexão" if result["peer_closed"] else "conexão aberta até o fim da espera"
    return (f"PrintExp TCP: {name} → {result['host']}:{result['port']}, {result['bytes']} bytes em "
            f"{result['seconds']} s; {reply}; {closed}. Confira a fila do PrintExp.")
