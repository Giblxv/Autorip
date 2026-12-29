"""Observação de uma arte que ainda está na pasta de entrada (ex.: o cartão do Trello de onde ela veio)."""
import json
import os
import threading

from .paths import write_json_atomic

MAX_NOTES = 500


class HotNotes:
    def __init__(self, home):
        self.path = os.path.join(home, "notas-da-entrada.json")
        self.lock = threading.Lock()

    @staticmethod
    def _key(path):
        return os.path.normcase(os.path.abspath(path))

    def _read(self):
        try:
            with open(self.path, encoding="utf-8") as source:
                stored = json.loads(source.read(1024 * 1024))
        except (OSError, ValueError):
            return {}
        return {key: value for key, value in stored.items() if isinstance(value, dict)} if isinstance(stored, dict) else {}

    def put(self, path, note):
        """Vale só para este arquivo: outra arte com o mesmo nome e tamanho diferente não herda a observação."""
        size = os.path.getsize(path)
        with self.lock:
            notes = self._read()
            notes.pop(self._key(path), None)
            notes[self._key(path)] = {"size": size, "note": note}
            write_json_atomic(self.path, dict(list(notes.items())[-MAX_NOTES:]))

    def take(self, path):
        with self.lock:
            notes = self._read()
            entry = notes.pop(self._key(path), None)
            if entry is None:
                return ""
            try:
                write_json_atomic(self.path, notes)
                same = entry.get("size") == os.path.getsize(path)
            except OSError:
                return ""
        note = entry.get("note")
        return note if same and isinstance(note, str) else ""
