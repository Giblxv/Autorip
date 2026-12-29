"""Contas de operador do AutoRIP (ex.: Gabriel, Thomas, Jhonatan).

Tudo fica em ``accounts.json`` na pasta de dados do programa: as contas (senha
com PBKDF2 e sal próprio; a senha é opcional), a conta logada neste computador
e as sessões persistentes. O arquivo guarda só o SHA-256 de cada token de sessão: quem lê o
arquivo não consegue reaproveitar uma sessão.

Uma conta fica logada até alguém clicar em "Sair": reiniciar o programa não
pede a senha de novo. Uma sessão sem uso por IDLE_SECONDS (30 dias) deixa de
valer, e trocar a própria senha encerra as sessões dos outros aparelhos. Sair
desloga o computador e todos os aparelhos ligados a ele (o celular segue a
conta do PC), para a próxima pessoa entrar com a sua.
"""
import contextlib
import copy
import hashlib
import json
import os
import secrets
import shutil
import tempfile
import threading
import time

from .paths import patiently

MAX_ACCOUNTS = 50
MAX_NAME_LENGTH = 40
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 1024
MAX_SESSIONS = 64
PBKDF2_ROUNDS = 200_000
PAIR_SECONDS = 10 * 60        # QR do celular: vale 10 minutos até ser usado
ACTIVE_SECONDS = 10 * 60      # aparelho "ativo": usou a sessão nos últimos 10 minutos
IDLE_SECONDS = 30 * 24 * 3600 # sessão sem uso por 30 dias deixa de valer (igual às sessões antigas)
LAST_SAVE_SECONDS = 3600      # o último uso vai para o arquivo no máximo uma vez por hora


class AccountsReadOnly(RuntimeError):
    """accounts.json não pôde ser lido nesta execução: nada é gravado por cima dele."""


def clean_name(value):
    """Nome visível no índice: texto simples, espaços normalizados."""
    if not isinstance(value, str):
        raise ValueError("Informe o nome da conta.")
    text = " ".join("".join(ch if ch.isprintable() else " " for ch in value).split())
    if not text:
        raise ValueError("Informe o nome da conta.")
    if len(text) > MAX_NAME_LENGTH:
        raise ValueError(f"O nome pode ter no máximo {MAX_NAME_LENGTH} caracteres.")
    return text


def _check_password(password):
    """Senha vazia é permitida (conta sem senha); fora isso, entre MIN e MAX caracteres."""
    if password is None:
        password = ""
    if not isinstance(password, str) or (password and not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH):
        raise ValueError(f"A senha precisa ter entre {MIN_PASSWORD_LENGTH} e {MAX_PASSWORD_LENGTH} caracteres "
                         "(ou fique em branco para a conta não ter senha).")
    return password


def _password_record(password):
    """(sal, hash) da senha; conta sem senha guarda os dois vazios."""
    if not password:
        return "", ""
    salt = secrets.token_hex(16)
    return salt, _hash_password(password, salt)


def _hash_password(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), PBKDF2_ROUNDS).hex()


def _number(value):
    """Instante salvo no arquivo; qualquer coisa que não seja número vira 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return 0
    return int(value)


def _token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Accounts:
    def __init__(self, path, clock=time.time):
        self.path = path
        self.clock = clock
        self._lock = threading.Lock()
        self._data = self._load()
        # Último uso de cada sessão, só em memória: o painel consulta o estado a
        # cada poucos segundos e gravar o arquivo a cada consulta seria desperdício.
        self._seen = {}

    # ---- arquivo ----
    def _empty(self):
        return {"version": 1, "accounts": [], "current": None, "sessions": {}}

    def _load(self):
        """Lê ``accounts.json``; nunca derruba o programa nem apaga o arquivo.

        Arquivo inexistente é instalação nova. Arquivo travado (antivírus,
        backup) é relido algumas vezes; se continuar ilegível, as contas ficam
        só leitura nesta execução para que nenhuma gravação o substitua.
        Arquivo corrompido ganha uma cópia ``.corrompido-<data>`` antes de
        qualquer gravação, e ``load_error`` explica o que houve.
        """
        self.load_error = None
        self.read_only = False
        raw = None
        for attempt in range(3):
            try:
                with open(self.path, "rb") as source:
                    raw = source.read()
                break
            except FileNotFoundError:
                return self._empty()
            except OSError as exc:
                if attempt == 2:
                    self.load_error = f"accounts.json não pôde ser lido ({exc.__class__.__name__}: {exc})"
                    self.read_only = True
                    return self._empty()
                time.sleep(0.2)
        try:
            return self._parse(json.loads(raw.decode("utf-8")))
        except (ValueError, TypeError, AttributeError, KeyError) as exc:
            backup = f"{self.path}.corrompido-{time.strftime('%Y%m%d-%H%M%S')}"
            try:
                shutil.copy2(self.path, backup)
            except OSError as copy_error:
                self.load_error = (f"accounts.json está corrompido ({exc.__class__.__name__}) e não foi possível "
                                   f"guardar uma cópia ({copy_error}); as contas ficam só leitura")
                self.read_only = True
            else:
                self.load_error = (f"accounts.json estava corrompido ({exc.__class__.__name__}); "
                                   f"cópia guardada em {os.path.basename(backup)}")
            return self._empty()

    def _parse(self, data):
        result = self._empty()
        if not isinstance(data, dict):
            raise TypeError("o conteúdo não é um objeto JSON")
        accounts = data.get("accounts") or []
        if not isinstance(accounts, list):
            raise TypeError("'accounts' não é uma lista")
        for item in accounts:
            if (isinstance(item, dict) and isinstance(item.get("name"), str)
                    and isinstance(item.get("salt"), str) and isinstance(item.get("hash"), str)):
                result["accounts"].append({"name": item["name"], "salt": item["salt"], "hash": item["hash"]})
        names = {item["name"] for item in result["accounts"]}
        current = data.get("current")
        if isinstance(current, str) and current in names:
            result["current"] = current
        sessions = data.get("sessions")
        if isinstance(sessions, dict) and result["current"]:
            for digest, info in list(sessions.items())[-MAX_SESSIONS:]:
                if isinstance(digest, str) and len(digest) == 64 and isinstance(info, dict):
                    entry = {"created": _number(info.get("created"))}
                    last = _number(info.get("last"))
                    if last:
                        entry["last"] = last
                    for flag in ("pc", "pending"):
                        if info.get(flag) is True:
                            entry[flag] = True
                    result["sessions"][digest] = entry
        return result

    @contextlib.contextmanager
    def _change(self):
        """Altera ``_data`` e grava; se a gravação falhar, a memória volta ao que está no disco."""
        if self.read_only:
            raise AccountsReadOnly(f"{self.load_error}. Feche e abra o AutoRIP de novo; se continuar, "
                                   "confira o arquivo na pasta de dados do programa.")
        previous = copy.deepcopy(self._data)
        try:
            yield self._data
            self._save()
            self.load_error = None          # arquivo novo gravado; a cópia do corrompido continua na pasta
        except BaseException:
            self._data = previous
            raise

    def _save(self):
        directory = os.path.dirname(self.path) or "."
        fd, temporary = tempfile.mkstemp(prefix=".accounts.", suffix=".tmp", dir=directory)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as target:
                json.dump(self._data, target, ensure_ascii=False, indent=1)
                target.flush()
                os.fsync(target.fileno())
            patiently(os.replace, temporary, self.path)
        except BaseException:
            try:
                os.remove(temporary)
            except OSError:
                pass
            raise

    # ---- consultas ----
    def names(self):
        with self._lock:
            return [item["name"] for item in self._data["accounts"]]

    def has_accounts(self):
        with self._lock:
            return bool(self._data["accounts"])

    def current(self):
        with self._lock:
            return self._data["current"]

    def session_count(self):
        with self._lock:
            return len(self._data["sessions"])

    def active_count(self, window=ACTIVE_SECONDS):
        """Sessões usadas nos últimos ``window`` segundos (aparelhos abertos agora).

        O PC ganha uma sessão nova a cada abertura (ou recarga) do painel; as
        antigas ficam salvas e, mesmo recentes, contam como um aparelho só.
        """
        now = self.clock()
        with self._lock:
            sessions = self._data["sessions"]
            for digest in [d for d in self._seen if d not in sessions]:
                del self._seen[digest]
            active = [d for d in sessions if now - self._seen.get(d, float("-inf")) <= window]
            phones = sum(1 for d in active if not sessions[d].get("pc"))
            return phones + (1 if len(active) > phones else 0)     # o computador conta uma vez

    def has_password(self, name):
        """True se a conta ``name`` tem senha (conta inexistente também conta como True)."""
        if not isinstance(name, str):
            return True
        with self._lock:
            item = self._find(name.strip())
            return item is None or bool(item["hash"])

    def canonical(self, name):
        """Nome cadastrado que corresponde a ``name`` (mesma normalização do cadastro) ou None."""
        try:
            name = clean_name(name)
        except ValueError:
            return None
        with self._lock:
            item = self._find(name)
            return item["name"] if item else None

    def _find(self, name):
        folded = name.casefold()
        for item in self._data["accounts"]:
            if item["name"].casefold() == folded:
                return item
        return None

    # ---- alterações ----
    def create(self, name, password):
        name = clean_name(name)
        salt, digest = _password_record(_check_password(password))
        with self._lock:
            if self._find(name) is not None:
                raise ValueError(f"Já existe uma conta chamada {name}.")
            if len(self._data["accounts"]) >= MAX_ACCOUNTS:
                raise ValueError(f"O limite é de {MAX_ACCOUNTS} contas.")
            with self._change() as data:
                data["accounts"].append({"name": name, "salt": salt, "hash": digest})
        return name

    def remove(self, name):
        with self._lock:
            item = self._find(clean_name(name))
            if item is None:
                raise ValueError("Conta não encontrada.")
            if item["name"] == self._data["current"]:
                raise ValueError("Saia da conta antes de removê-la.")
            with self._change() as data:
                data["accounts"].remove(item)

    def set_password(self, name, password):
        """Troca a senha de ``name``.

        Senha vazia tira a senha da conta. Não mexe nas sessões: quem troca a
        própria senha chama ``revoke_others`` em seguida para derrubar os outros
        aparelhos.
        """
        salt, digest = _password_record(_check_password(password))
        with self._lock:
            item = self._find(clean_name(name))
            if item is None:
                raise ValueError("Conta não encontrada.")
            canonical = item["name"]
            with self._change():
                item["salt"], item["hash"] = salt, digest
            return canonical

    def verify(self, name, password):
        """Devolve o nome canônico da conta se a senha confere; senão None."""
        if not isinstance(name, str) or not isinstance(password, str) or len(password) > MAX_PASSWORD_LENGTH:
            return None
        with self._lock:
            item = self._find(name.strip())
            if item is None:
                return None
            salt, expected, canonical = item["salt"], item["hash"], item["name"]
        if not expected:
            # Conta sem senha: entra com a senha em branco (o servidor só aceita isso no próprio PC).
            return canonical if password == "" else None
        try:
            ok = secrets.compare_digest(expected, _hash_password(password, salt))
        except ValueError:
            return None
        return canonical if ok else None

    def login(self, name, pc=False):
        """Marca ``name`` como a conta deste computador e abre uma sessão."""
        with self._lock:
            item = self._find(name)
            if item is None:
                raise ValueError("Conta não encontrada.")
            with self._change() as data:
                if data["current"] != item["name"]:
                    # Outra pessoa entrou: sessões da conta anterior deixam de valer.
                    data["sessions"] = {}
                data["current"] = item["name"]
                token = self._new_session(pc)
        return token

    def issue(self, pc=False, pending=False):
        """Nova sessão para a conta já logada (PC ao abrir, celular pelo QR).

        ``pending``: sessão embutida no QR. Vale só por PAIR_SECONDS até o
        primeiro uso, para que uma foto antiga do QR não dê acesso para sempre.
        """
        with self._lock:
            if not self._data["current"]:
                return None
            with self._change():
                self._drop_expired_pairings()
                self._drop_idle()
                token = self._new_session(pc, pending)
        return token

    def _drop_expired_pairings(self):
        now = self.clock()
        sessions = self._data["sessions"]
        for digest in [d for d, info in sessions.items()
                       if info.get("pending") and now - info.get("created", 0) > PAIR_SECONDS]:
            del sessions[digest]

    def _last_use(self, digest, info):
        return max(self._seen.get(digest, 0), _number(info.get("last")), _number(info.get("created")))

    def _drop_idle(self):
        now = self.clock()
        sessions = self._data["sessions"]
        for digest in [d for d, info in sessions.items()
                       if not info.get("pending") and now - self._last_use(d, info) > IDLE_SECONDS]:
            del sessions[digest]
            self._seen.pop(digest, None)

    def _new_session(self, pc=False, pending=False):
        token = secrets.token_hex(32)
        sessions = self._data["sessions"]
        digest = _token_digest(token)
        sessions[digest] = {"created": int(self.clock())}
        if pc:
            # Aberta pelo próprio computador: cada abertura do programa cria uma,
            # mas todas contam como um aparelho só.
            sessions[digest]["pc"] = True
        if pending:
            sessions[digest]["pending"] = True
        else:
            self._seen[digest] = self.clock()
        while len(sessions) > MAX_SESSIONS:
            # Sai a sessão usada há mais tempo (não a criada primeiro): o painel
            # aberto agora nunca é derrubado por QRs gerados ou aberturas do PC.
            victim = min((d for d in sessions if d != digest),
                         key=lambda d: self._last_use(d, sessions[d]))
            del sessions[victim]
        return token

    def resolve(self, token):
        """Conta da sessão ``token`` (a conta logada no PC) ou None."""
        if not isinstance(token, str) or not token or len(token) > 128:
            return None
        digest = _token_digest(token)
        with self._lock:
            info = self._data["sessions"].get(digest)
            if not self._data["current"] or info is None:
                return None
            if info.get("pending"):
                expired = self.clock() - info.get("created", 0) > PAIR_SECONDS
                with contextlib.suppress(OSError, AccountsReadOnly):
                    with self._change() as data:
                        if expired:
                            del data["sessions"][digest]
                        else:
                            del data["sessions"][digest]["pending"]   # QR usado: vira sessão normal
                if expired:
                    return None
            now = self.clock()
            if now - self._last_use(digest, info) > IDLE_SECONDS:
                # Sem uso há mais de 30 dias (celular esquecido, QR antigo): pede login de novo.
                self._seen.pop(digest, None)
                with contextlib.suppress(OSError, AccountsReadOnly):
                    with self._change() as data:
                        data["sessions"].pop(digest, None)
                return None
            self._seen[digest] = now
            if now - _number(info.get("last")) > LAST_SAVE_SECONDS:
                # Guarda o último uso de hora em hora: o prazo de 30 dias continua
                # valendo depois de fechar e abrir o programa.
                with contextlib.suppress(OSError, AccountsReadOnly):
                    with self._change() as data:
                        entry = data["sessions"].get(digest)
                        if entry is not None:
                            entry["last"] = int(now)
            return self._data["current"]

    def revoke_others(self, keep_token):
        """Encerra as sessões da conta logada, menos a de ``keep_token``.

        Serve para um celular perdido: quem clica continua logado; os outros
        aparelhos pedem login de novo (o PC volta sozinho ao reabrir).
        Devolve quantas sessões saíram.
        """
        keep = _token_digest(keep_token) if isinstance(keep_token, str) and keep_token else None
        with self._lock:
            removed = [digest for digest in self._data["sessions"] if digest != keep]
            if removed:
                with self._change() as data:
                    for digest in removed:
                        del data["sessions"][digest]
        return len(removed)

    def logout(self):
        """Desloga o computador e todos os aparelhos ligados a ele."""
        with self._lock:
            previous = self._data["current"]
            with self._change() as data:
                data["current"] = None
                data["sessions"] = {}
        return previous
