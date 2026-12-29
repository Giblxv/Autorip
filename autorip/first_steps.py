"""Os primeiros passos de uma instalação nova, conferidos no que já existe no computador.

O cartão some sozinho na primeira impressão confirmada, ou quando o operador o dispensa."""
import json
import os
import threading
import time

from . import report
from .paths import write_json_atomic

STEPS_FILE = "primeiros-passos.json"
RECHECK_SECONDS = 5.0


class FirstSteps:
    def __init__(self, home):
        self.home = home
        self.path = os.path.join(home, STEPS_FILE)
        self.lock = threading.Lock()
        self.done = self._read_done()
        self._checked_at, self._seen = None, (False, False)

    def _read_done(self):
        try:
            with open(self.path, encoding="utf-8") as source:
                return json.loads(source.read(1024)).get("done") is True
        except (OSError, ValueError, AttributeError):
            return False

    def finish(self):
        self.done = True
        try:
            write_json_atomic(self.path, {"done": True})
        except OSError:
            pass                               # sem gravar, o cartão só volta na próxima abertura

    def status(self, *, icc_ok, phone_ok, now=None):
        """``None`` quando não há mais o que mostrar; senão, os passos com o que já foi feito."""
        if self.done:
            return None
        with self.lock:
            now = time.monotonic() if now is None else now
            if self._checked_at is None or now - self._checked_at >= RECHECK_SECONDS:
                self._checked_at = now
                self._seen = report.seen(self.home)
            rip, printed = self._seen
            if printed:
                self.finish()
                return None
        return {"icc": bool(icc_ok), "rip": rip, "printed": False, "phone": bool(phone_ok)}
