"""Contadores do servidor HTTP local."""
import threading


class ServerMetrics:
    """Contadores locais do servidor, sem payloads, caminhos ou cardinalidade alta."""

    def __init__(self):
        self._lock = threading.Lock()
        self._started = 0
        self._completed = 0
        self._in_flight = 0
        self._client_disconnects = 0
        self._header_timeouts = 0
        self._incomplete_bodies = 0
        self._premature_eof_bodies = 0
        self._body_timeouts = 0
        self._internal_errors = 0
        self._responses = {}
        self._asset_requests = 0
        self._asset_cache_hits = 0
        self._asset_coalesced = 0
        self._asset_read_failures = 0
        self._asset_size_rejections = 0

    def begin(self):
        with self._lock:
            self._started += 1
            self._in_flight += 1

    def end(self):
        with self._lock:
            self._completed += 1
            self._in_flight = max(0, self._in_flight - 1)

    def response(self, code):
        with self._lock:
            key = str(int(code))
            self._responses[key] = self._responses.get(key, 0) + 1

    def client_disconnect(self):
        with self._lock:
            self._client_disconnects += 1

    def header_timeout(self):
        with self._lock:
            self._header_timeouts += 1

    def incomplete_body(self):
        """Registra qualquer corpo que não terminou no Content-Length declarado."""
        with self._lock:
            self._incomplete_bodies += 1

    def premature_eof_body(self):
        """Registra EOF antes do Content-Length declarado."""
        with self._lock:
            self._premature_eof_bodies += 1

    def body_timeout(self):
        """Registra corpo interrompido pelo prazo total de leitura."""
        with self._lock:
            self._body_timeouts += 1

    def internal_error(self):
        with self._lock:
            self._internal_errors += 1

    def asset(self, *, cache_hit=False):
        """Registra acesso a asset sem guardar nome, caminho ou tamanho."""
        with self._lock:
            self._asset_requests += 1
            if cache_hit:
                self._asset_cache_hits += 1

    def asset_failure(self):
        with self._lock:
            self._asset_read_failures += 1

    def asset_coalesced(self):
        """Registra um waiter atendido pela leitura concorrente já em curso."""
        with self._lock:
            self._asset_coalesced += 1

    def asset_rejection(self):
        with self._lock:
            self._asset_size_rejections += 1

    def snapshot(self):
        with self._lock:
            return {
                "started": self._started,
                "completed": self._completed,
                "in_flight": self._in_flight,
                "client_disconnects": self._client_disconnects,
                "header_timeouts": self._header_timeouts,
                "incomplete_bodies": self._incomplete_bodies,
                "premature_eof_bodies": self._premature_eof_bodies,
                "body_timeouts": self._body_timeouts,
                "internal_errors": self._internal_errors,
                "responses": dict(sorted(self._responses.items())),
                "assets": {
                    "requests": self._asset_requests,
                    "cache_hits": self._asset_cache_hits,
                    "coalesced": self._asset_coalesced,
                    "read_failures": self._asset_read_failures,
                    "size_rejections": self._asset_size_rejections,
                },
            }
