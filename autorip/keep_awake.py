"""O Windows não pode suspender o computador no meio de um RIP ou de uma impressão.

``SetThreadExecutionState`` vale para a thread que chamou, então quem segura e
quem solta precisa ser a mesma. A tela continua podendo apagar.
"""
import contextlib
import os

_CONTINUOUS, _SYSTEM_REQUIRED = 0x80000000, 0x00000001


def _set_state(flags):
    if os.name != "nt":
        return
    import ctypes
    call = ctypes.windll.kernel32.SetThreadExecutionState
    call.argtypes, call.restype = [ctypes.c_uint32], ctypes.c_uint32
    call(flags)


class KeepAwake:
    def __init__(self):
        self.active = False

    def hold(self):
        if not self.active:
            self.active = True
            with contextlib.suppress(Exception):      # sem isso o RIP roda igual; só não segura a suspensão
                _set_state(_CONTINUOUS | _SYSTEM_REQUIRED)

    def release(self):
        if self.active:
            self.active = False
            with contextlib.suppress(Exception):
                _set_state(_CONTINUOUS)

    def __enter__(self):
        self.hold()
        return self

    def __exit__(self, *_exc):
        self.release()
