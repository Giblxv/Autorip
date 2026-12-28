"""Controle da janela; automação e SQLite vivem em uma única thread própria."""
from __future__ import annotations

from collections import deque
import contextlib
from contextlib import closing
from dataclasses import asdict
import json
import logging
import os
from pathlib import Path
import queue
import sqlite3
import sys
import tempfile
import threading
import time
from collections.abc import Mapping

from . import print_agent as core

HISTORY_READ_ATTEMPTS = 3
HISTORY_READ_TIMEOUT_SECONDS = 0.5


def defaults(config_path: Path) -> dict:
    home=config_path.parent
    state_home=Path(os.environ.get("APPDATA",Path.home()))/"AutoRIP"
    program=Path(sys.executable).parent if getattr(sys,"frozen",False) else Path(__file__).resolve().parents[1]
    folders={"output_folder":home/"Saida","printed_folder":home/"Impressos","error_folder":home/"Erro"}
    config=core.Config(program,program/"PrintExpAgent.exe",None,**folders,
                       state_db=state_home/"print-state.sqlite3",log_file=state_home/"print-agent.log")
    values={key:str(value) if isinstance(value,Path) else value for key,value in asdict(config).items()}
    values["printexp_exe"]=""
    # Reutiliza somente as pastas já escolhidas no AutoRIP, sem mudar seu JSON.
    try:
        other=json.loads((home/"autorip.json").read_text(encoding="utf-8"))
        for key in folders:
            if isinstance(other.get(key),str) and other[key].strip():values[key]=other[key]
    except (OSError,ValueError,AttributeError):
        pass
    return values


class EventLog(logging.Handler):
    def __init__(self,service):
        super().__init__();self.service=service
        self.setFormatter(logging.Formatter("%(asctime)s · %(levelname)s · %(message)s",datefmt="%H:%M:%S"))

    def emit(self,record):
        if hasattr(record,"agent_problem"):self.service.update(error=record.agent_problem)
        self.service.message(self.format(record))


class AgentService:
    def __init__(self,config_path: Path,runner=core.run,driver_factory=core.PrintExpDriver):
        self.path=Path(config_path);self.runner=runner;self.driver_factory=driver_factory
        self.lock=threading.RLock();self.commands=queue.Queue();self.stop_event=threading.Event()
        self.save_done=threading.Event();self.save_done.set()
        self.status="parado";self.connection="Não verificado";self.error="";self.revision=0
        self.jobs=[];self.logs=deque(maxlen=200);self.addresses=[];self.network_busy=False
        self.closed=False;self.closing=False;self.file_handler=None
        self._network_generation=0
        self.values=defaults(self.path)
        try:
            if self.path.exists():
                raw=json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(raw,dict):raise ValueError("A configuração precisa ser um objeto JSON.")
                for key in ("program_dir","agent_exe","printexp_exe","output_folder","printed_folder","error_folder","state_db","log_file"):
                    if raw.get(key):raw[key]=str(Path(raw[key]).expanduser().resolve())
                self.values.update(raw)
        except (OSError,ValueError,TypeError) as exc:
            self.error=f"Não foi possível carregar as configurações: {exc}"
        self.log=logging.Logger("PrintExpAgent.UI",level=logging.INFO);self.log.addHandler(EventLog(self))
        self.thread=threading.Thread(target=self._work,name="printexp-automation",daemon=True);self.thread.start()
        self.commands.put(("history",dict(self.values)))
        self.refresh_network()

    def message(self,text):
        with self.lock:self.logs.append(text);self.revision+=1

    def update(self,**values):
        with self.lock:
            if any(getattr(self,key)!=value for key,value in values.items()):
                for key,value in values.items():setattr(self,key,value)
                self.revision+=1

    def snapshot(self,since=None):
        with self.lock:
            if since==self.revision:return None
            return dict(revision=self.revision,status=self.status,connection=self.connection,error=self.error,
                        jobs=[dict(row) for row in self.jobs],logs=list(self.logs),addresses=[dict(row) for row in self.addresses],
                        network_busy=self.network_busy,config=dict(self.values),closing=self.closing)

    def save(self,updates):
        with self.lock:
            if self.closing or self.closed or self.status in ("salvando","iniciando","monitorando","parando","testando"):
                raise RuntimeError("Pare o monitoramento antes de alterar as configurações.")
            values={**self.values,**updates}
            self.status="salvando";self.revision+=1;self.save_done.clear()
        try:
            for key in ("program_dir","agent_exe","printexp_exe","output_folder","printed_folder","error_folder","state_db","log_file"):
                if values.get(key):
                    value=Path(values[key]).expanduser()
                    values[key]=str((value if value.is_absolute() else self.path.parent/value).resolve())
            self.path.parent.mkdir(parents=True,exist_ok=True)
            fd,name=tempfile.mkstemp(prefix=".print-agent-",suffix=".json",dir=self.path.parent)
            temporary=Path(name)
            try:
                if hasattr(os,"fchmod"):os.fchmod(fd,0o600)
                with os.fdopen(fd,"w",encoding="utf-8") as target:
                    json.dump(values,target,ensure_ascii=False,indent=2,allow_nan=False);target.flush();os.fsync(target.fileno())
                core.Config.load(temporary)
                os.replace(temporary,self.path)
            finally:
                temporary.unlink(missing_ok=True)
            self.update(values=values,status="parado",error="",connection="Não verificado")
            self.message("Configurações salvas. O modo de impressão só muda no próximo início.")
            self.commands.put(("history",dict(values)))
        except Exception as exc:
            self.update(status="parado",error=str(exc))
            raise
        finally:self.save_done.set()

    def start(self):
        self._submit("start","iniciando")

    def test(self):
        self._submit("test","testando")

    def resolve(self,job_id,printed):
        """Decisão do operador num trabalho em revisão; vale com o monitoramento ligado ou parado."""
        with self.lock:
            if self.closing or self.closed:raise RuntimeError("O agente está encerrado. Abra a interface novamente.")
            values=dict(self.values)
        config=core.Config.load(self.path)
        message=core.resolve_review(config,job_id,printed,self.log)
        with self.lock:running=self.status in ("iniciando","monitorando","parando")
        if not running:self.commands.put(("history",values))
        return message

    def open_in_printexp(self,job_id):
        """Abre um PRT no PrintExp sem imprimir; o monitoramento em modo seguro pausa e volta sozinho."""
        with self.lock:
            if self.closing or self.closed:raise RuntimeError("O agente está encerrado. Abra a interface novamente.")
            if self.status in ("salvando","iniciando","parando","testando"):raise RuntimeError("Uma operação já está em andamento.")
            running=self.status=="monitorando"
            if running and self.values.get("auto_print") is True and self.values.get("dry_run") is not True:
                raise RuntimeError("Com a impressão automática ligada, o próprio agente abre os trabalhos.")
            if running:self.stop_event.set()
            self.status="testando";self.error="";self.revision+=1
            self.commands.put(("open",{"job":job_id,"resume":running}))

    def _submit(self,command,status):
        with self.lock:
            if self.closing or self.closed:raise RuntimeError("O agente está encerrado. Abra a interface novamente.")
            if self.status in ("salvando","iniciando","monitorando","parando","testando"):
                raise RuntimeError("Uma operação já está em andamento.")
            if not self.path.is_file():raise ValueError("Salve as configurações antes de iniciar.")
            self.stop_event.clear();self.status=status;self.error="";self.revision+=1
            self.commands.put((command,dict(self.values)))

    def stop(self):
        with self.lock:
            self.stop_event.set()
            if self.status in ("iniciando","monitorando"):self.status="parando";self.revision+=1

    def close(self):
        with self.lock:
            if self.closing:return
            self.closing=True;self._network_generation+=1;self.network_busy=False;self.revision+=1;self.stop()
            self.commands.put(("close",None))

    def refresh_network(self):
        with self.lock:
            if self.network_busy or self.closing:return
            self._network_generation+=1;generation=self._network_generation
            self.network_busy=True;self.revision+=1
        def read():
            addresses=None;failed=False
            try:addresses=self._validated_addresses(core.local_ipv4s())
            except Exception:failed=True
            with self.lock:
                if generation!=self._network_generation or self.closed:return
                if self.closing:
                    self.network_busy=False;self.revision+=1
                    return
                if not failed:
                    self.addresses=addresses;self.revision+=1
                else:
                    self.logs.append("IPv4 indisponível. Confira o adaptador Wi-Fi/Ethernet.");self.revision+=1
                self.network_busy=False;self.revision+=1
        threading.Thread(target=read,name="printexp-ipv4",daemon=True).start()

    @staticmethod
    def _validated_addresses(addresses):
        """Aceita somente o formato pequeno e serializável consumido pela GUI."""
        if not isinstance(addresses, list):
            raise ValueError("A descoberta IPv4 retornou um formato inválido.")
        result=[]
        for item in addresses:
            if not isinstance(item, Mapping):
                raise ValueError("A descoberta IPv4 retornou um endereço inválido.")
            address=item.get("address")
            interface=item.get("interface")
            if (not isinstance(address, str) or not address.strip()
                    or not isinstance(interface, str) or not interface.strip()):
                raise ValueError("A descoberta IPv4 retornou campos inválidos.")
            result.append({"address": address, "interface": interface})
        return result

    def _configure_file_logging(self, log_path):
        """Tenta habilitar o log em disco sem tornar isso pré-requisito do agente."""
        target = os.path.abspath(os.fspath(log_path))
        if (self.file_handler is not None
                and self.file_handler.baseFilename == target
                and self.file_handler.stream is not None):
            return
        try:
            Path(target).parent.mkdir(parents=True, exist_ok=True)
            handler = core.file_handler(target)
        except OSError as exc:
            self.message(f"Arquivo de log indisponível; operação continuará sem log em disco: {exc}")
            return
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        previous = self.file_handler
        self.log.addHandler(handler)
        self.file_handler = handler
        if previous is not None:
            self.log.removeHandler(previous)
            previous.close()

    def _history(self,values):
        """Lê o histórico mesmo durante um checkpoint/commit curto do WAL."""
        try:
            path=Path(values["state_db"]).expanduser().resolve()
            if not path.exists():self.update(jobs=[]);return
            for attempt in range(HISTORY_READ_ATTEMPTS):
                try:
                    with closing(sqlite3.connect(
                            path.as_uri()+"?mode=ro", uri=True,
                            timeout=HISTORY_READ_TIMEOUT_SECONDS)) as connection:
                        # O timeout da conexão cobre novas tentativas do busy
                        # handler; deixar explícito também funciona com drivers
                        # que redefinem o pragma ao abrir uma URI somente leitura.
                        connection.execute(
                            f"PRAGMA busy_timeout={int(HISTORY_READ_TIMEOUT_SECONDS * 1000)}")
                        connection.row_factory=sqlite3.Row
                        rows=connection.execute("SELECT id,filename,state,attempts,error,updated_at FROM jobs ORDER BY updated_at DESC,id DESC LIMIT 200").fetchall()
                    self.update(jobs=[dict(row) for row in rows])
                    return
                except sqlite3.OperationalError as exc:
                    message=str(exc).lower()
                    transient = "locked" in message or "busy" in message
                    if not transient or attempt + 1 >= HISTORY_READ_ATTEMPTS:
                        raise
                    time.sleep(0.05 * (attempt + 1))
        except (sqlite3.Error,ValueError,OSError,TypeError,KeyError):
            self.message("Histórico indisponível no momento; será atualizado ao iniciar.")

    def _work(self):
        com=None
        try:
            if os.name=="nt" and core.Application is not None:
                import comtypes
                comtypes.CoInitialize();com=comtypes
            while True:
                command,values=self.commands.get()
                if command=="close":self.save_done.wait();break
                if command=="history":self._history(values);continue
                if command=="open":self.stop_event.clear();self.update(status="testando")
                try:
                    config=core.Config.load(self.path)
                    actual={key:str(value) if isinstance(value,Path) else value for key,value in asdict(config).items()}
                    actual["printexp_exe"]=str(config.printexp_exe) if config.printexp_exe else ""
                    with self.lock:self.update(values={**self.values,**actual})
                    self._configure_file_logging(config.log_file)
                    if command in ("test","open"):
                        if core.portalocker is None:raise RuntimeError("portalocker não está instalado.")
                        try:
                            with core.portalocker.Lock(str(config.state_db.with_suffix(".lock")),mode="a+",timeout=0):
                                driver=self.driver_factory(config,self.log)
                                if command=="open":core.open_waiting(config,values["job"],driver,self.log)
                                else:driver.connect()
                        except core.portalocker.exceptions.LockException as exc:
                            raise RuntimeError("Pare a outra instância do agente antes de testar a conexão.") from exc
                        self.update(connection="PrintExp acessível")
                        if command=="test":self.log.info("Conexão com o PrintExp verificada. Nenhum trabalho foi enviado.")
                    else:
                        self.runner(config,self.log,stop_event=self.stop_event,on_jobs=lambda rows:self.update(jobs=rows),
                                    on_started=lambda:self.update(status="parando" if self.stop_event.is_set() else "monitorando"))
                    self.update(status="parado")
                except Exception as exc:
                    self.update(status="erro",error=str(exc))
                    self.log.exception("Operação interrompida: %s",exc)
                if command=="open" and values["resume"]:
                    with contextlib.suppress(RuntimeError,ValueError):   # fechando a janela: não recomece
                        problem=self.error;self.start()
                        if problem:self.update(error=problem)
        except Exception as exc:
            self.update(status="erro",error=f"Falha ao preparar a automação: {exc}")
        finally:
            if self.file_handler:self.file_handler.close()
            if com is not None:com.CoUninitialize()
            with self.lock:self.closed=True;self.revision+=1
