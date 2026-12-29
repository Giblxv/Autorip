"""Quanto filme resta no rolo que está na máquina: desconta cada impressão confirmada."""
import json
import math
import os
import threading
import time

from .paths import write_json_atomic

ROLL_FILE = "rolo.json"
MAX_ROLL_M = 5000


def _meters(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
            or not 0 < value <= MAX_ROLL_M:
        raise ValueError(f"{label} precisa ser um número de metros entre 0 e {MAX_ROLL_M}.")
    return float(value)


class FilmRoll:
    """Contagem opcional: sem rolo informado, nada aparece no painel."""

    def __init__(self, home):
        self.path = os.path.join(home, ROLL_FILE)
        self.lock = threading.Lock()
        self._roll = self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as source:
                data = json.loads(source.read(4096))
            left = data["left_m"]
            if isinstance(left, bool) or not isinstance(left, (int, float)) or not math.isfinite(left):
                return None
            return {"length_m": _meters(data["length_m"], "O rolo"), "left_m": max(0.0, float(left)),
                    "since": str(data.get("since", ""))[:10]}
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def status(self):
        with self.lock:
            return dict(self._roll, left_m=round(self._roll["left_m"], 2)) if self._roll else None

    def set_left(self, meters):
        """``meters``: quanto há no rolo agora; ``None`` para de contar."""
        with self.lock:
            if meters is None:
                try:
                    os.remove(self.path)
                except FileNotFoundError:
                    pass
                self._roll = None
                return
            meters = _meters(meters, "O rolo")
            roll = {"length_m": meters, "left_m": meters, "since": time.strftime("%Y-%m-%d")}
            write_json_atomic(self.path, roll)
            self._roll = roll

    def use(self, height_cm):
        """Desconta uma impressão. Devolve (antes, depois) em metros, ou ``None`` sem rolo ou sem medida."""
        if isinstance(height_cm, bool) or not isinstance(height_cm, (int, float)) \
                or not math.isfinite(height_cm) or height_cm <= 0:
            return None
        with self.lock:
            if not self._roll:
                return None
            before = self._roll["left_m"]
            roll = dict(self._roll, left_m=max(0.0, before - height_cm / 100))
            self._roll = roll                 # o desconto vale mesmo se o disco recusar a gravação
            write_json_atomic(self.path, roll)
            return before, roll["left_m"]
