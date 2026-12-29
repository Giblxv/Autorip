from __future__ import annotations

import argparse
import ctypes
import errno
import hashlib
import json
import logging
import logging.handlers
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
import threading
from collections import Counter
from contextlib import closing, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

if not __package__ and not getattr(sys, 'frozen', False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autorip import paths as _path_helpers
from autorip.keep_awake import KeepAwake
from autorip.os_errors import operator_os_error
from autorip.printexp_network import advertise_receiver, local_ipv4s

try:
    import portalocker
except ImportError:  # pragma: no cover - mensagem amigável no computador do usuário
    portalocker = None

try:
    from pywinauto import Application, Desktop
    from pywinauto.keyboard import send_keys
except ImportError:  # pragma: no cover - mensagem amigável no computador do usuário
    Application = Desktop = send_keys = None

VERSION = "0.2.1"
DEFAULT_POLL_SECONDS = 2.0
DEFAULT_STABLE_SECONDS = 3.0
DEFAULT_CONFIRM_TIMEOUT = 120.0
MAX_TERMINAL_HISTORY = 2000
LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUPS = 3
MOVE_ATTEMPTS = 5
MOVE_RETRY_SECONDS = 1.0
# "Printed 35%" e "Impresso 2/5" são andamento, não conclusão.
_PROGRESS = re.compile(r"(?<![\d.,])(?:\d{1,2}(?:[.,]\d+)?\s*%|(\d+)\s*(?:/|de|of)\s*(\d+))", re.IGNORECASE)
_PRT_NAME = re.compile(r"[^\\/:*?\"<>|\r\n]+\.prt\b", re.IGNORECASE)
_ERROR_TEXT = re.compile(r"error|erro|failed|falha", re.IGNORECASE)
_NO_ERROR = re.compile(r"\b(?:0|no|sem|nenhum)\s+(?:errors?|erros?|falhas?)\b|\b(?:errors?|erros?|falhas?)\s*[:=]\s*0\b",
                       re.IGNORECASE)
STATE_MAINTENANCE_WRITES = 64
INTERRUPTED_STATES = ("carregando", "carregado", "impressao_solicitada")
TOKEN_QUERY = 0x0008
TOKEN_INTEGRITY_LEVEL = 25


def _reject_non_finite(value):
    """Rejeita extensões NaN/Infinity que não fazem parte do JSON padrão."""
    raise ValueError(f"Constante JSON não finita: {value}")


class UIPICompatibilityError(RuntimeError):
    """Raised when the agent cannot safely automate a higher-integrity process."""


def integrity_level_name(level: int | None) -> str:
    names = {0x1000: "low", 0x2000: "medium", 0x3000: "high", 0x4000: "system"}
    return names.get(level, "unknown")


def process_integrity_level(pid: int | None = None) -> int | None:
    """Return a Windows mandatory integrity RID, or ``None`` when unavailable."""
    if os.name != "nt":
        return None
    process_handle = None
    token_handle = ctypes.c_void_p()
    try:
        kernel32 = ctypes.windll.kernel32
        advapi32 = ctypes.windll.advapi32
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        kernel32.GetSidSubAuthorityCount.restype = ctypes.c_void_p
        kernel32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        kernel32.GetSidSubAuthority.restype = ctypes.c_void_p
        advapi32.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p)]
        advapi32.OpenProcessToken.restype = ctypes.c_bool
        advapi32.GetTokenInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
        advapi32.GetTokenInformation.restype = ctypes.c_bool
        process_handle = kernel32.GetCurrentProcess() if pid is None else kernel32.OpenProcess(0x1000, False, pid)
        if not process_handle or not advapi32.OpenProcessToken(process_handle, TOKEN_QUERY, ctypes.byref(token_handle)):
            return None
        size = ctypes.c_ulong(0)
        advapi32.GetTokenInformation(token_handle, TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token_handle, TOKEN_INTEGRITY_LEVEL, buffer, size, ctypes.byref(size)):
            return None
        sid_pointer = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
        count = ctypes.cast(kernel32.GetSidSubAuthorityCount(sid_pointer), ctypes.POINTER(ctypes.c_ubyte))[0]
        return ctypes.cast(kernel32.GetSidSubAuthority(sid_pointer, count - 1), ctypes.POINTER(ctypes.c_ulong))[0]
    except (AttributeError, OSError, TypeError, ValueError):
        return None
    finally:
        if token_handle.value:
            ctypes.windll.kernel32.CloseHandle(token_handle)
        if pid is not None and process_handle:
            ctypes.windll.kernel32.CloseHandle(process_handle)


def ensure_uipi_compatible(agent_level: int | None, target_level: int | None) -> None:
    """Block UI automation when the target process has a higher integrity level."""
    if agent_level is None or target_level is None or agent_level >= target_level:
        return
    raise UIPICompatibilityError(
        "UIPI bloqueou a automação: o PrintExp está em nível "
        f"{integrity_level_name(target_level)} e o agente em "
        f"{integrity_level_name(agent_level)}. Execute ambos no mesmo nível "
        "de privilégio ou configure um helper elevado; não é seguro clicar automaticamente."
    )


@dataclass
class Config:
    program_dir: Path
    agent_exe: Path
    printexp_exe: Path | None
    output_folder: Path
    printed_folder: Path
    error_folder: Path
    state_db: Path
    log_file: Path
    auto_print: bool = False
    dry_run: bool = False
    network_discovery: bool = True
    uipi_guard: bool = True
    printexp_port: int = 9100
    poll_seconds: float = DEFAULT_POLL_SECONDS
    stable_seconds: float = DEFAULT_STABLE_SECONDS
    confirm_timeout: float = DEFAULT_CONFIRM_TIMEOUT
    printexp_title_regex: str = r".*PrintExp.*"
    open_hotkey: str = "^o"
    print_hotkey: str = "^p"
    confirmation_regexes: tuple[str, ...] = (
        r"completed",
        r"conclu[ií]do",
        r"finished",
        r"finalizado",
        r"printed",
        r"impresso",
    )

    @classmethod
    def load(cls, path: Path, dry_run: bool = False) -> "Config":
        with path.open(encoding="utf-8") as source:
            raw = json.load(source, parse_constant=_reject_non_finite)
        if not isinstance(raw, dict):
            raise ValueError("A configuração do agente deve ser um objeto JSON.")

        def required_path(name: str) -> Path:
            value = raw.get(name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Configuração ausente: {name}")
            return Path(value).expanduser().resolve()

        printexp_value = raw.get("printexp_exe", "")
        printexp = Path(printexp_value).expanduser().resolve() if printexp_value else None
        state_dir = Path(os.environ.get("APPDATA", Path.home())) / "AutoRIP"
        state_db = Path(raw.get("state_db", state_dir / "print-state.sqlite3")).expanduser().resolve()
        log_file = Path(raw.get("log_file", state_dir / "print-agent.log")).expanduser().resolve()
        regexes = raw.get("confirmation_regexes", list(cls.confirmation_regexes))
        if not isinstance(regexes, list) or any(not isinstance(item, str) for item in regexes):
            raise ValueError("confirmation_regexes deve ser uma lista de textos.")

        config = cls(
            program_dir=required_path("program_dir"),
            agent_exe=required_path("agent_exe"),
            printexp_exe=printexp,
            output_folder=required_path("output_folder"),
            printed_folder=required_path("printed_folder"),
            error_folder=required_path("error_folder"),
            state_db=state_db,
            log_file=log_file,
            auto_print=raw.get("auto_print", False),
            dry_run=True if dry_run else raw.get("dry_run", False),
            network_discovery=raw.get("network_discovery", True),
            uipi_guard=raw.get("uipi_guard", True),
            printexp_port=raw.get("printexp_port", 9100),
            poll_seconds=float(raw.get("poll_seconds", DEFAULT_POLL_SECONDS)),
            stable_seconds=float(raw.get("stable_seconds", DEFAULT_STABLE_SECONDS)),
            confirm_timeout=float(raw.get("confirm_timeout", DEFAULT_CONFIRM_TIMEOUT)),
            printexp_title_regex=str(raw.get("printexp_title_regex", cls.printexp_title_regex)),
            open_hotkey=str(raw.get("open_hotkey", cls.open_hotkey)),
            print_hotkey=str(raw.get("print_hotkey", cls.print_hotkey)),
            confirmation_regexes=tuple(regexes),
        )
        config.validate()
        return config

    def validate(self) -> None:
        import math
        for name in ("auto_print", "dry_run"):
            if type(getattr(self,name)) is not bool:
                raise ValueError(f"{name} precisa ser booleano.")
        for name in ("poll_seconds", "stable_seconds", "confirm_timeout"):
            if not math.isfinite(getattr(self,name)):
                raise ValueError(f"{name} precisa ser um número finito.")
        for pattern in (self.printexp_title_regex, *self.confirmation_regexes):
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError("Expressão de identificação do PrintExp inválida.") from exc
        if type(self.network_discovery) is not bool:
            raise ValueError('network_discovery precisa ser booleano.')
        if type(self.uipi_guard) is not bool:
            raise ValueError('uipi_guard precisa ser booleano.')
        if type(self.printexp_port) is not int or not 1 <= self.printexp_port <= 65535:
            raise ValueError('printexp_port precisa estar entre 1 e 65535.')
        if self.poll_seconds < 0.5 or self.stable_seconds < 0.5:
            raise ValueError("poll_seconds e stable_seconds devem ser pelo menos 0.5.")
        if self.confirm_timeout < 5:
            raise ValueError("confirm_timeout deve ser pelo menos 5 segundos.")
        folders=(self.output_folder.resolve(),self.printed_folder.resolve(),self.error_folder.resolve())
        if len(set(folders))!=3 or any(a in b.parents or b in a.parents for i,a in enumerate(folders) for b in folders[i+1:]):
            raise ValueError("output_folder, printed_folder e error_folder devem ser diferentes.")
        self.output_folder.mkdir(parents=True, exist_ok=True)
        self.printed_folder.mkdir(parents=True, exist_ok=True)
        self.error_folder.mkdir(parents=True, exist_ok=True)
        self.state_db.parent.mkdir(parents=True, exist_ok=True)
        self.log_file.parent.mkdir(parents=True, exist_ok=True)


class State:
    def __init__(self, path: Path, on_change=None):
        self.on_change=on_change
        self._writes_since_maintenance = 0
        self._data_version = None
        self.connection = sqlite3.connect(path)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute(
            """
            CREATE TABLE IF NOT EXISTS jobs (
              id INTEGER PRIMARY KEY,
              filename TEXT NOT NULL,
              path TEXT NOT NULL,
              sha256 TEXT NOT NULL,
              state TEXT NOT NULL,
              attempts INTEGER NOT NULL DEFAULT 0,
              error TEXT,
              created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
              UNIQUE(filename, sha256)
            )
            """
        )
        columns = {row[1] for row in self.connection.execute("PRAGMA table_info(jobs)")}
        if "print_id" not in columns:          # bancos das versões anteriores
            self.connection.execute("ALTER TABLE jobs ADD COLUMN print_id TEXT")
        self.connection.execute("CREATE INDEX IF NOT EXISTS jobs_updated_idx ON jobs(updated_at DESC,id DESC)")
        self.connection.commit()
        self._prune_history()
        if self.on_change:
            self.publish()

    def _prune_history(self) -> None:
        """Bound terminal history without removing jobs that still need action."""
        try:
            self.connection.execute(
                """
                DELETE FROM jobs
                 WHERE state IN (?, ?)
                   AND id NOT IN (
                       SELECT id FROM jobs
                        WHERE state IN (?, ?)
                        ORDER BY updated_at DESC, id DESC
                        LIMIT ?
                   )
                """,
                ("concluido", "revisao_manual", "concluido", "revisao_manual",
                 MAX_TERMINAL_HISTORY),
            )
            self.connection.commit()
        except sqlite3.Error:
            # A transient lock must not prevent the agent from processing a PRT.
            self.connection.rollback()
        finally:
            self._writes_since_maintenance = 0

    def publish(self):
        self.connection.row_factory=sqlite3.Row
        rows=self.connection.execute("SELECT id,filename,state,attempts,error,updated_at FROM jobs ORDER BY updated_at DESC,id DESC LIMIT 200").fetchall()
        self.on_change([dict(row) for row in rows])

    def state_for(self, filename: str, sha256: str) -> str | None:
        row = self.connection.execute(
            "SELECT state FROM jobs WHERE filename=? AND sha256=?", (filename, sha256)
        ).fetchone()
        return row[0] if row else None

    def print_id_for(self, filename: str, sha256: str) -> str | None:
        """Pedido de impressão que gerou o último estado deste arquivo."""
        row = self.connection.execute(
            "SELECT print_id FROM jobs WHERE filename=? AND sha256=?", (filename, sha256)
        ).fetchone()
        return row[0] if row else None

    def set(self, path: Path, sha256: str, state: str, error: str | None = None,
            print_id: str | None = None) -> None:
        self.connection.execute(
            """
            INSERT INTO jobs(filename,path,sha256,state,error,print_id)
            VALUES(?,?,?,?,?,?)
            ON CONFLICT(filename,sha256) DO UPDATE SET
              path=excluded.path, state=excluded.state, error=excluded.error,
              print_id=COALESCE(excluded.print_id, jobs.print_id),
              attempts=jobs.attempts+1, updated_at=CURRENT_TIMESTAMP
            """,
            (path.name, str(path), sha256, state, error, print_id),
        )
        self.connection.commit()
        self._writes_since_maintenance += 1
        if self._writes_since_maintenance >= STATE_MAINTENANCE_WRITES:
            self._prune_history()
        if self.on_change:
            self.publish()

    def recover_interrupted(self) -> list[str]:
        """Trabalhos que a queda anterior deixou no meio: vão para revisão, com o que se sabe.

        Só pode rodar com a trava de instância única na mão: qualquer estado de
        passagem encontrado aqui é de uma execução que já morreu."""
        rows = self.connection.execute(
            "SELECT id, filename, state FROM jobs WHERE state IN (?, ?, ?)", INTERRUPTED_STATES).fetchall()
        for job_id, _name, state in rows:
            message = ("O agente parou antes de pedir esta impressão. Confira o PrintExp e, se ela não estiver lá, "
                       "use Imprimir de novo." if state == "carregando" else
                       "O agente parou no meio desta impressão e não sabe se ela terminou. Confira a impressora antes "
                       "de escolher Já foi impresso ou Imprimir de novo.")
            self.connection.execute(
                "UPDATE jobs SET state='revisao_manual', error=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (message, job_id))
        self.connection.commit()
        if rows and self.on_change:
            self.publish()
        return [row[1] for row in rows]

    def changed_outside(self) -> bool:
        """Outra conexão (a decisão do operador na janela) gravou desde a última consulta?"""
        version = self.connection.execute("PRAGMA data_version").fetchone()[0]
        changed = version != self._data_version
        self._data_version = version
        return changed

    def close(self) -> None:
        self.connection.close()


WAITING = "aguardando_autorizacao"


def open_waiting(config: Config, job_id: int, driver, log: logging.Logger) -> str:
    """Abre no PrintExp um PRT que espera autorização, sem mandar imprimir.

    O operador confere na tela e imprime por lá; o registro continua esperando
    até ele dizer que saiu."""
    with closing(sqlite3.connect(config.state_db, timeout=5)) as connection:
        row = connection.execute("SELECT filename, path, sha256, state FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None or row[3] != WAITING:
        raise ValueError("Este trabalho não está mais esperando. Confira a lista atualizada.")
    path = Path(row[1])
    try:
        if sha256(path) != row[2]:
            raise ValueError("O arquivo mudou; espere o agente registrar a versão nova.")
    except FileNotFoundError:
        raise ValueError("O arquivo não está mais na pasta de saída.") from None
    driver.connect()
    driver.open_job(path)
    log.info("Aberto no PrintExp a pedido do operador, sem imprimir: %s", row[0])
    return f"{row[0]} está aberto no PrintExp."


def resolve_review(config: Config, job_id: int, printed: bool, log: logging.Logger) -> str:
    """Decisão do operador sobre um trabalho em revisão manual.

    ``printed``: o papel saiu, então o PRT vai para os impressos sem imprimir de
    novo. Senão, o registro sai do banco e o monitoramento trata o arquivo como
    um pedido novo. Só vale para quem ainda está em revisão, ou, no caso de
    ``printed``, também para quem espera autorização e foi impresso à mão."""
    with closing(sqlite3.connect(config.state_db, timeout=5)) as connection:
        row = connection.execute("SELECT filename, path, sha256, state FROM jobs WHERE id=?", (job_id,)).fetchone()
        allowed = ("revisao_manual", WAITING) if printed else ("revisao_manual",)
        if row is None or row[3] not in allowed:
            raise ValueError("Este trabalho não está mais em revisão. Confira a lista atualizada.")
        path = Path(row[1])
        try:
            same = sha256(path) == row[2]
        except FileNotFoundError:
            same = None
        if printed:
            if same:
                destination = move_printed(path, config.printed_folder)
                move_sidecar(path, destination, log)
            with connection:
                connection.execute("UPDATE jobs SET state='concluido', error=NULL, updated_at=CURRENT_TIMESTAMP "
                                   "WHERE id=? AND state=?", (job_id, row[3]))
            log.info("Marcado como impresso pelo operador: %s", row[0])
            return f"{row[0]} foi marcado como impresso."
        if same is None:
            raise ValueError("O arquivo não está mais na pasta de saída. Use Reimprimir no Histórico de impressos "
                             "do AutoRIP, ou faça o RIP de novo.")
        if not same:
            raise ValueError("O arquivo mudou desde a tentativa anterior; ele será tratado como um trabalho novo.")
        with connection:
            connection.execute("DELETE FROM jobs WHERE id=? AND state='revisao_manual'", (job_id,))
        log.info("Nova impressão autorizada pelo operador: %s", row[0])
        return f"{row[0]} volta para a impressão na próxima verificação."


def folder_problem(folder: Path) -> str:
    """Motivo pelo qual a pasta não pode ser lida agora ("" = tudo certo)."""
    try:
        with os.scandir(folder):
            return ""
    except OSError as exc:
        reason = operator_os_error(exc) or str(exc)
        return f"A pasta de entrada do agente não abre ({folder}). {reason}"


def review_message(exc: BaseException) -> str:
    """Texto da revisão para o operador; o rastreamento completo fica no log."""
    if isinstance(exc, OSError) and not isinstance(exc, TimeoutError):
        return operator_os_error(exc) or f"{type(exc).__name__}: {exc}"
    if isinstance(exc, (TimeoutError, RuntimeError, ValueError)) and str(exc).strip():
        return str(exc)
    return f"{type(exc).__name__}: {exc}"


class PrintExpDriver:
    _partial = False        # a última leitura da tela só conseguiu o título da janela

    def __init__(self, config: Config, log: logging.Logger):
        self.config = config
        self.log = log
        self.app: Any = None
        self.window: Any = None
        self._job_name = ""             # PRT aberto por último
        self._before: list[str] | None = None   # textos da tela antes de pedir a impressão

    def connect(self) -> None:
        if Application is None or Desktop is None:
            raise RuntimeError("pywinauto não está instalado.")

        if self.config.printexp_exe and self.config.printexp_exe.exists():
            try:
                self.app = Application(backend="uia").connect(path=str(self.config.printexp_exe), timeout=10)
            except Exception:
                self.log.info("PrintExp não estava aberto; iniciando o executável configurado.")
                self.app = Application(backend="uia").start(str(self.config.printexp_exe))
        else:
            self.app = Application(backend="uia").connect(
                title_re=self.config.printexp_title_regex, timeout=10
            )

        self.window = self.app.window(title_re=self.config.printexp_title_regex)
        self.window.wait("visible", timeout=15)
        self._check_uipi()
        self.window.set_focus()

    def _check_uipi(self) -> None:
        if not self.config.uipi_guard:
            self.log.warning("Guarda UIPI desativada; a automação pode falhar ou ser insegura.")
            return
        try:
            target_pid = self.window.process_id()
        except (AttributeError, RuntimeError):
            target_pid = None
        agent_level = process_integrity_level()
        target_level = process_integrity_level(target_pid)
        if os.name == "nt" and (agent_level is None or target_level is None):
            raise UIPICompatibilityError(
                "Não foi possível verificar os níveis de integridade do agente e do PrintExp; "
                "a automação foi bloqueada por segurança."
            )
        ensure_uipi_compatible(agent_level, target_level)

    def inspect(self) -> list[str]:
        """Retorna os identificadores visíveis para calibrar uma instalação nova."""
        if self.window is None:
            self.connect()
        try:
            return [str(item) for item in self.window.descendants()]
        except Exception as exc:
            raise RuntimeError("Não foi possível inspecionar os controles do PrintExp.") from exc

    def open_job(self, path: Path) -> None:
        if self.window is None:
            self.connect()
        self.log.info("Abrindo %s no PrintExp", path.name)
        self._job_name = path.name
        self.window.set_focus()
        send_keys(self.config.open_hotkey)
        dialog = self._file_dialog()
        edit = dialog.child_window(control_type="Edit", found_index=0)
        edit.set_edit_text(str(path))
        dialog.child_window(title_re=r".*(Open|Abrir).*", control_type="Button").click()
        time.sleep(1)
        self._wait_job_visible(path)

    def start_print(self) -> None:
        if self.window is None:
            raise RuntimeError("PrintExp não está conectado.")
        self.log.info("Solicitando impressão no PrintExp")
        self.window.set_focus()
        self._before = self._screen_before_printing()
        send_keys(self.config.print_hotkey)

    def _screen_before_printing(self) -> list[str]:
        for _ in range(5):
            texts = self._visible_texts()
            if not self._partial:
                return texts
            time.sleep(1)
        raise RuntimeError("Não foi possível ler a tela do PrintExp; a impressão não foi enviada.")

    def _confirms(self, text: str) -> bool:
        """O texto anuncia a conclusão deste trabalho (não o andamento nem outro arquivo)?"""
        progress = _PROGRESS.search(text)
        if progress and (progress.group(1) is None or int(progress.group(1)) < int(progress.group(2))):
            return False
        names = _PRT_NAME.findall(text)
        job = getattr(self, "_job_name", "")
        if names and job and not any(job.lower() in name.lower() for name in names):
            return False
        return any(re.search(item, text, re.IGNORECASE) for item in self.config.confirmation_regexes)

    def wait_confirmation(self) -> bool:
        """Espera um aviso novo de conclusão na tela do PrintExp.

        Só conta o que apareceu depois do pedido de impressão. Um rótulo fixo
        ("Printed", "Error log") já estava na tela antes e não prova nada; se ele
        sumir e voltar durante a impressão, aí sim é um aviso novo.
        """
        deadline = time.monotonic() + self.config.confirm_timeout
        fixed = Counter(getattr(self, "_before", None) or ())
        while time.monotonic() < deadline:
            current = Counter(self._visible_texts())
            fresh = list((current - fixed).elements())
            if not self._partial:       # leitura incompleta não prova que um rótulo sumiu
                fixed &= current
            # Um diálogo de erro prevalece sobre mensagens de conclusão antigas
            # que ainda possam estar visíveis na mesma janela do PrintExp.
            error = next((text for text in fresh if _ERROR_TEXT.search(_NO_ERROR.sub("", text))), None)
            if error is not None:
                raise RuntimeError(f"O PrintExp exibiu uma mensagem de erro: {error.strip()[:200]}")
            if any(self._confirms(text) for text in fresh):
                return True
            time.sleep(2)
        raise TimeoutError("Não foi possível confirmar a conclusão no PrintExp.")

    def _file_dialog(self) -> Any:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            dialogs = Desktop(backend="uia").windows(title_re=r".*(Open|Abrir).*", visible_only=True)
            if dialogs:
                return dialogs[-1]
            time.sleep(0.25)
        raise TimeoutError("A janela de abertura de arquivo do PrintExp não apareceu.")

    def _wait_job_visible(self, path: Path) -> None:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if path.stem.lower() in " ".join(self._visible_texts()).lower():
                return
            time.sleep(1)
        raise TimeoutError(f"O PrintExp não confirmou o carregamento de {path.name}.")

    def _visible_texts(self) -> list[str]:
        self._partial = False
        if self.window is None:
            return []
        try:
            return [item.window_text() for item in self.window.descendants() if item.is_visible()]
        except Exception:
            self._partial = True
            return [self.window.window_text()]


class MonitorStopped(InterruptedError):
    """Parada solicitada antes de iniciar uma operação no PrintExp."""


def file_signature(path: Path) -> tuple:
    info=path.stat()
    if not stat.S_ISREG(info.st_mode):raise FileNotFoundError(str(path))
    return (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns)


class SafeFileTracker:
    """Agenda observação sem impressão. Cada início cria um cache vazio."""
    def __init__(self,seconds,clock=None):
        self.seconds=seconds;self.clock=clock or time.monotonic;self.entries={}

    def ready(self,files,observed_at=None):
        now=self.clock();present=set();ready=[]
        earliest=now if observed_at is None else observed_at
        for path,signature in files:
            present.add(path);previous=self.entries.get(path)
            if previous is None or previous[0]!=signature:
                self.entries[path]=(signature,now,False)
            elif not previous[2] and signature[2]>0 and earliest-previous[1]>=self.seconds:
                ready.append((path,signature))
        for path in self.entries.keys()-present:del self.entries[path]
        return ready

    def handled(self,path,signature):
        previous=self.entries.get(path)
        if previous and previous[0]==signature:self.entries[path]=(signature,previous[1],True)


def scan_prts(folder: Path):
    files=[]
    for path in folder.glob("*.PRT"):
        try:files.append((path,file_signature(path)))
        except FileNotFoundError:continue
    return sorted(files,key=lambda item:item[1][3])


def sha256(path: Path,stop_event=None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while True:
            if stop_event is not None and stop_event.is_set():raise MonitorStopped()
            chunk=source.read(1024*1024)
            if not chunk:break
            digest.update(chunk)
    return digest.hexdigest()


def stable(path: Path, seconds: float,stop_event=None) -> bool:
    try:
        first = file_signature(path)
    except OSError:
        return False
    if stop_event is None:time.sleep(seconds)
    elif stop_event.wait(seconds):return False
    try:
        second = file_signature(path)
    except OSError:
        return False
    return first[2]>0 and first==second


def move_unique(source: Path, destination_dir: Path) -> Path:
    """Move sem substituir um PRT que apareça durante a escolha do nome.

    O teste ``exists()`` seguido de ``shutil.move()`` tinha uma janela de
    corrida em que uma publicação concorrente podia ser sobrescrita em
    sistemas POSIX. O helper do núcleo reserva o nome atomicamente e também
    trata movimentos entre volumes.
    """
    destination_dir.mkdir(parents=True, exist_ok=True)
    for index in range(1_000_000):
        suffix = "" if index == 0 else f"_{index}"
        candidate = destination_dir / f"{source.stem}{suffix}{source.suffix}"
        try:
            os.link(source, candidate)
        except FileExistsError:
            continue
        except OSError as link_error:
            if link_error.errno != errno.EXDEV:
                # Hard links podem estar proibidos mesmo no mesmo volume;
                # neste caso a cópia privada abaixo ainda pode ser segura.
                pass
            fd, temporary_name = tempfile.mkstemp(
                prefix=".print-agent-", suffix=".part", dir=destination_dir
            )
            temporary = Path(temporary_name)
            try:
                with source.open("rb") as origin, os.fdopen(fd, "wb") as target:
                    shutil.copyfileobj(origin, target, 1024 * 1024)
                    target.flush()
                    os.fsync(target.fileno())
                try:
                    _path_helpers._rename_noreplace(str(temporary), str(candidate))
                except FileExistsError:
                    continue
            finally:
                temporary.unlink(missing_ok=True)
        try:
            source.unlink()
        except OSError:
            # A hard-link publication must not leave two copies when the
            # original cannot be removed; roll back only our own destination.
            try:
                candidate.unlink()
            except OSError:
                pass
            raise
        return candidate
    raise FileExistsError("Não foi possível encontrar nome único para mover o arquivo.")


def move_printed(source: Path, destination_dir: Path) -> Path:
    """Move o PRT impresso; o PrintExp pode segurar o arquivo por alguns segundos."""
    for attempt in range(MOVE_ATTEMPTS):
        try:
            return move_unique(source, destination_dir)
        except PermissionError:
            if attempt + 1 == MOVE_ATTEMPTS:
                raise
            time.sleep(MOVE_RETRY_SECONDS)
    raise AssertionError("inalcançável")


def move_sidecar(source: Path, destination: Path, log: logging.Logger) -> bool:
    """Leva o .meta.json junto do PRT sem substituir metadados concorrentes."""
    sidecar = source.with_name(source.name + ".meta.json")
    target = destination.with_name(destination.name + ".meta.json")
    try:
        if sidecar.is_symlink() or not sidecar.is_file() or target.exists():
            return False
        try:
            # No mesmo volume, o hard-link reserva o destino atomicamente antes
            # de remover a origem; o teste target.exists() sozinho tinha corrida.
            os.link(sidecar, target)
        except FileExistsError:
            return False
        except OSError as link_error:
            if link_error.errno != errno.EXDEV:
                raise
            fd, temporary_name = tempfile.mkstemp(
                prefix=".print-agent-meta-", suffix=".part", dir=target.parent
            )
            temporary = Path(temporary_name)
            try:
                with sidecar.open("rb") as origin, os.fdopen(fd, "wb") as output:
                    shutil.copyfileobj(origin, output, 1024 * 1024)
                    output.flush()
                    os.fsync(output.fileno())
                try:
                    _path_helpers._rename_noreplace(str(temporary), str(target))
                except FileExistsError:
                    return False
            finally:
                temporary.unlink(missing_ok=True)
        sidecar.unlink()
        return True
    except OSError as exc:
        log.warning("Metadados de %s não acompanharam o PRT (%s).", source.name, type(exc).__name__)
        return False


def print_request_id(path: Path) -> str | None:
    """Identificador do pedido de impressão, gravado pelo AutoRIP no .meta.json do PRT.

    A mesma arte refeita ou reimpressa gera um arquivo idêntico (mesmo nome, mesmo
    conteúdo); só este identificador diz que é um pedido novo, e não o arquivo antigo."""
    sidecar = path.with_name(path.name + ".meta.json")
    try:
        if sidecar.is_symlink() or sidecar.stat().st_size > 64 * 1024:
            return None
        value = json.loads(sidecar.read_text(encoding="utf-8")).get("print_id")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{8,64}", value) else None


def file_handler(path: Path) -> logging.Handler:
    """Registro em disco com tamanho limitado (o agente fica ligado por meses)."""
    return logging.handlers.RotatingFileHandler(
        path, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8")


def setup_logging(path: Path) -> logging.Logger:
    logger = logging.getLogger("PrintExpAgent")
    logger.setLevel(logging.INFO)
    for handler in list(logger.handlers):
        logger.removeHandler(handler);handler.close()
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    handler = file_handler(path)
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    if sys.stderr is not None:
        logger.addHandler(logging.StreamHandler())
    return logger


def process(path: Path, config: Config, state: State, driver: PrintExpDriver, log: logging.Logger, stop_event=None,settled_signature=None) -> bool:
    if settled_signature is not None and config.auto_print and not config.dry_run:
        raise ValueError("A impressão exige sua própria verificação de estabilidade.")
    try:
        if settled_signature is None and not stable(path,config.stable_seconds,stop_event):
            if stop_event is None or not stop_event.is_set():log.warning("Arquivo não estabilizou: %s",path.name)
            return False
        if stop_event is not None and stop_event.is_set():return False
        before=file_signature(path)
        if settled_signature is not None and before!=settled_signature:return False
        digest=sha256(path,stop_event)
        if before!=file_signature(path):
            log.warning("Arquivo mudou durante a leitura; aguardando estabilização: %s",path.name)
            return False
    except (MonitorStopped,FileNotFoundError):
        return False
    except PermissionError:
        log.warning("Arquivo indisponível para leitura; nova tentativa na próxima varredura: %s",path.name)
        return False
    previous = state.state_for(path.name, digest)
    print_id = print_request_id(path)
    if previous is not None and print_id:
        earlier = state.print_id_for(path.name, digest)
        # "" = impresso sem identificador por esta versão: o .meta.json pode só ter
        # chegado atrasado, então não vale como pedido novo.
        if earlier != "" and earlier != print_id:
            log.info("Novo pedido de impressão do mesmo arquivo: %s", path.name)
            previous = None
    if previous == "concluido":
        log.info("Ignorando trabalho já concluído: %s", path.name)
        return True

    if previous not in (None,"detectado","aguardando_autorizacao"):
        # Um pedido sem confirmação não pode virar uma segunda impressão.
        return True
    if stop_event is not None and stop_event.is_set():
        return False
    if previous=="aguardando_autorizacao" and (config.dry_run or not config.auto_print):
        return True

    state.set(path, digest, "detectado", print_id=print_id or "")
    if config.dry_run or not config.auto_print:
        state.set(path, digest, "aguardando_autorizacao")
        log.info("Modo seguro: %s aguardando auto_print=true (dry_run=%s)", path.name, config.dry_run)
        return True

    printed, awake = False, KeepAwake()
    try:
        awake.hold()                  # o Windows não pode suspender com a impressão em andamento
        state.set(path, digest, "carregando")
        driver.open_job(path)
        state.set(path, digest, "carregado")
        if stop_event is not None and stop_event.is_set():
            state.set(path,digest,"revisao_manual","Monitoramento parado após carregar; confira o trabalho no PrintExp.")
            return True
        driver.start_print()
        state.set(path, digest, "impressao_solicitada")
        if not driver.wait_confirmation():
            raise TimeoutError("O PrintExp não confirmou a conclusão da impressão.")
        state.set(path, digest, "concluido")
        printed = True
        destination = move_printed(path, config.printed_folder)
        log.info("Impressão confirmada: %s", destination.name)
        move_sidecar(path, destination, log)
    except Exception as exc:
        message = review_message(exc)
        if printed:
            message = ("Já foi impresso, mas o arquivo não pôde ir para a pasta de impressos. "
                       f"Mova-o você mesmo; não imprima de novo. ({message})")
        state.set(path, digest, "revisao_manual", message)
        log.exception("Trabalho colocado em revisão manual: %s", path.name)
    finally:
        awake.release()
    return True


def run(config: Config, log: logging.Logger, once: bool = False, stop_event=None, on_jobs=None, on_started=None) -> None:
    stop_event=stop_event or threading.Event()
    lock_path = config.state_db.with_suffix(".lock")
    lock_handle = lock_path.open("a+")
    if portalocker is None:
        lock_handle.close()
        raise RuntimeError("portalocker não está instalado.")
    try:
        portalocker.lock(lock_handle, portalocker.LOCK_EX | portalocker.LOCK_NB)
    except portalocker.exceptions.LockException as exc:
        lock_handle.close()
        raise RuntimeError("O agente PrintExp já está em execução.") from exc

    state=None
    try:
        state = State(config.state_db,on_change=on_jobs)
        driver = PrintExpDriver(config, log)
        tracker=SafeFileTracker(config.stable_seconds) if not once and (config.dry_run or not config.auto_print) else None
        settled={}                      # impressão automática: arquivos já resolvidos, sem reler
        log.info("PrintExpAgent %s iniciado", VERSION)
        log.info("Monitorando %s", config.output_folder)
        for name in state.recover_interrupted():
            log.warning("O agente foi interrompido durante %s; confira na revisão manual.", name)
        problem = ""
        if on_started and not stop_event.is_set():on_started()
        with (advertise_receiver(config.printexp_port, log) if config.network_discovery and not once else nullcontext()):
            while not stop_event.is_set():
                scan_started=tracker.clock() if tracker is not None else None
                # Rede ou pen drive fora do ar: avisa uma vez e volta sozinho quando a pasta voltar.
                now=folder_problem(config.output_folder) if not once else ""
                files=[]
                if not now:
                    try:files=scan_prts(config.output_folder)
                    except OSError as exc:
                        if once:raise
                        now=f"A pasta de entrada do agente falhou durante a leitura ({config.output_folder}). {operator_os_error(exc) or exc}"
                if now!=problem:
                    if now:log.warning("%s O monitoramento continua tentando.",now,extra={"agent_problem":now})
                    else:log.info("A pasta de entrada do agente voltou; monitoramento normal.",extra={"agent_problem":""})
                    problem=now
                if now:
                    stop_event.wait(config.poll_seconds)
                    continue
                if state.changed_outside():
                    settled.clear()
                    if on_jobs:state.publish()
                for path,signature in tracker.ready(files,observed_at=scan_started) if tracker is not None else files:
                    if stop_event.is_set():
                        break
                    request=print_request_id(path) if tracker is None else None
                    if tracker is None and settled.get(path)==(signature,request):
                        continue
                    handled=process(path,config,state,driver,log,stop_event=stop_event,
                                    settled_signature=signature if tracker is not None else None)
                    if handled:
                        if tracker is not None:tracker.handled(path,signature)
                        else:settled[path]=(signature,request)
                if tracker is None:
                    present={path for path,_ in files}
                    settled={path:value for path,value in settled.items() if path in present}
                if once:
                    return
                stop_event.wait(config.poll_seconds)
    finally:
        if state is not None:
            state.close()
        portalocker.unlock(lock_handle)
        lock_handle.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Agente local de automação do PrintExp")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--headless", action="store_true", help="executa o monitoramento sem janela")
    parser.add_argument("--gui", action="store_true", help="abre a interface do agente")
    parser.add_argument("--start", action="store_true", help="inicia o monitoramento ao abrir a interface")
    parser.add_argument("--gui-smoke", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--dry-run", action="store_true", help="não abre nem imprime trabalhos")
    parser.add_argument("--once", action="store_true", help="processa os PRTs existentes e encerra")
    parser.add_argument("--inspect", action="store_true", help="lista controles visíveis do PrintExp e encerra")
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument('--network-info', type=Path, help='grava os IPv4 locais em JSON e encerra, sem imprimir')
    parser.add_argument('--network-discovery', action='store_true', help='anuncia este computador na LAN sem observar ou imprimir arquivos')
    parser.add_argument('--print-port', type=int, default=9100, help='porta candidata anunciada para o PrintExp')
    args = parser.parse_args()

    if args.network_info:
        import zeroconf
        args.network_info.write_text(json.dumps({'local_ipv4s': local_ipv4s(), 'discovery_library': zeroconf.__version__, 'agent_version': VERSION}, ensure_ascii=False), encoding='utf-8')
        return 0
    if args.network_discovery:
        if not 1 <= args.print_port <= 65535:
            parser.error('--print-port precisa estar entre 1 e 65535')
        try:
            with advertise_receiver(args.print_port):
                while True:
                    time.sleep(1)
        except KeyboardInterrupt:
            return 0

    default_config = Path(os.environ.get("APPDATA", Path.home())) / "AutoRIP" / "print-agent.json"
    config_path = (args.config or default_config).expanduser().resolve()
    if args.gui_smoke:
        from agent.gui import smoke
        return smoke(config_path,args.gui_smoke)
    if args.gui or not (args.headless or args.once or args.inspect or args.dry_run):
        from agent.gui import launch
        return launch(config_path,auto_start=args.start or (not args.gui and config_path.exists()))
    if not config_path.exists():
        print(f"Configuração não encontrada: {config_path}", file=sys.stderr)
        return 2

    config = Config.load(config_path, dry_run=args.dry_run)
    log = setup_logging(config.log_file)
    try:
        if args.inspect:
            driver = PrintExpDriver(config, log)
            for control in driver.inspect():
                print(control)
        else:
            run(config, log, once=args.once)
    except KeyboardInterrupt:
        log.info("Agente encerrado")
    except Exception as exc:
        log.exception("Falha fatal: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
