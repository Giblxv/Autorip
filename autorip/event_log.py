"""Registro do painel em disco: o que aconteceu ontem continua disponível depois de reiniciar.

O painel guarda só as últimas linhas na memória. Aqui cada linha ganha a data e
vai para ``registro.log``; ao passar do limite, o arquivo vira ``registro.log.1``.
Falha de disco nunca chega a quem registra.
"""
import os
import threading
import time

LOG_NAME = "registro.log"
MAX_BYTES = 2 * 1024 * 1024


class EventLog:
    def __init__(self, folder, max_bytes=MAX_BYTES):
        self.path = os.path.join(folder, LOG_NAME)
        self._max_bytes = max_bytes
        self._lock = threading.Lock()

    def write(self, message, now=None):
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
        line = f"{stamp} {' '.join(str(message).splitlines())}\n"
        with self._lock:
            try:
                try:
                    if os.path.getsize(self.path) > self._max_bytes:
                        os.replace(self.path, self.path + ".1")
                except OSError:
                    pass                          # ainda não existe ou está aberto em outro programa
                with open(self.path, "a", encoding="utf-8", errors="backslashreplace") as target:
                    target.write(line)
            except OSError:
                pass

    def text(self):
        """Tudo o que está guardado, do mais antigo ao mais novo."""
        parts = []
        with self._lock:
            for path in (self.path + ".1", self.path):
                try:
                    with open(path, encoding="utf-8", errors="replace") as source:
                        parts.append(source.read(2 * self._max_bytes))
                except OSError:
                    continue
        return "".join(parts)

    def tail(self, lines):
        return self.text().splitlines()[-lines:]
