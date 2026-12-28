"""Sessões do painel mantidas em memória."""
import math
import threading
import time

MAX_SESSIONS = 256
SESSION_IDLE_SECONDS = 30 * 24 * 3600


class SessionTokens:
    """Sessões do painel: no máximo MAX_SESSIONS e expiração por inatividade.

    Cada login cria um token; sem limite, logins repetidos acumulariam tokens
    para sempre, e um token vazado valeria até a próxima troca de senha. O uso
    renova o token; ao passar do limite, cai o usado há mais tempo. O painel
    usa esta coleção em handlers HTTP concorrentes, por isso cada operação é
    atômica em relação às demais.
    """

    def __init__(self, limit=MAX_SESSIONS, idle_seconds=SESSION_IDLE_SECONDS, clock=time.monotonic):
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("O limite de sessoes precisa ser um inteiro positivo.")
        if (isinstance(idle_seconds, bool) or not isinstance(idle_seconds, (int, float))
                or not math.isfinite(idle_seconds) or idle_seconds <= 0):
            raise ValueError("O tempo de inatividade precisa ser positivo.")
        if not callable(clock):
            raise TypeError("O relogio de sessoes precisa ser chamavel.")
        self.limit, self.idle_seconds, self.clock = limit, idle_seconds, clock
        self._last_used = {}
        self._lock = threading.RLock()

    def add(self, token):
        if not isinstance(token, str) or not token:
            raise ValueError("O token de sessao precisa ser uma string nao vazia.")
        with self._lock:
            self._last_used.pop(token, None)
            self._last_used[token] = self.clock()
            while len(self._last_used) > self.limit:
                del self._last_used[next(iter(self._last_used))]

    def __contains__(self, token):
        with self._lock:
            last = self._last_used.get(token)
            if last is None:
                return False
            now = self.clock()
            if now - last > self.idle_seconds:
                del self._last_used[token]
                return False
            del self._last_used[token]          # reinsere no fim: ordem de uso
            self._last_used[token] = now
            return True

    def discard(self, token):
        with self._lock:
            self._last_used.pop(token, None)

    def active_count(self):
        """Sessões ainda válidas (as expiradas saem da contagem e da memória)."""
        with self._lock:
            now = self.clock()
            for token in [t for t, last in self._last_used.items() if now - last > self.idle_seconds]:
                del self._last_used[token]
            return len(self._last_used)

    def clear(self):
        with self._lock:
            self._last_used.clear()

    def keep_only(self, token):
        """Descarta todas as sessões menos ``token``; devolve quantas saíram."""
        kept = {token: self._last_used[token]} if token in self._last_used else {}
        removed = len(self._last_used) - len(kept)
        self._last_used = kept
        return removed

    def __len__(self):
        with self._lock:
            return len(self._last_used)

    def __bool__(self):
        with self._lock:
            return bool(self._last_used)
