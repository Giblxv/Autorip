"""Contas de operador do AutoRIP (ex.: Gabriel, Thomas, Jhonatan).

Tudo fica em ``accounts.json`` na pasta de dados do programa: as contas (senha
com PBKDF2 e sal próprio), a conta logada neste computador e as sessões
persistentes. O arquivo guarda só o SHA-256 de cada token de sessão: quem lê o
arquivo não consegue reaproveitar uma sessão.

Uma conta fica logada até alguém clicar em "Sair": reiniciar o programa não
pede a senha de novo. Sair desloga o computador e todos os aparelhos ligados a
ele (o celular segue a conta do PC), para a próxima pessoa entrar com a sua.
"""
import hashlib
import json
import os
import secrets
import tempfile
import threading
import time

MAX_ACCOUNTS = 50
MAX_NAME_LENGTH = 40
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 1024
MAX_SESSIONS = 64
PBKDF2_ROUNDS = 200_000
ACTIVE_SECONDS = 10 * 60      # aparelho "ativo": usou a sessão nos últimos 10 minutos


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
    if not isinstance(password, str) or not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise ValueError(f"A senha precisa ter entre {MIN_PASSWORD_LENGTH} e {MAX_PASSWORD_LENGTH} caracteres.")


def _hash_password(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), PBKDF2_ROUNDS).hex()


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
        try:
            with open(self.path, encoding="utf-8") as source:
                data = json.load(source)
        except FileNotFoundError:
            return self._empty()
        except (OSError, ValueError):
            # Arquivo ilegível: começa vazio, sem apagar o original (a próxima
            # gravação o substitui só quando alguém criar/entrar numa conta).
            return self._empty()
        result = self._empty()
        if not isinstance(data, dict):
            return result
        for item in data.get("accounts") or []:
            if (isinstance(item, dict) and isinstance(item.get("name"), str)
                    and isinstance(item.get("salt"), str) and isinstance(item.get("hash"), str)):
                result["accounts"].append({"name": item["name"], "salt": item["salt"], "hash": item["hash"]})
        names = {item["name"] for item in result["accounts"]}
        if data.get("current") in names:
            result["current"] = data["current"]
        sessions = data.get("sessions")
        if isinstance(sessions, dict) and result["current"]:
            for digest, info in list(sessions.items())[-MAX_SESSIONS:]:
                if isinstance(digest, str) and len(digest) == 64 and isinstance(info, dict):
                    result["sessions"][digest] = {"created": info.get("created", 0)}
        return result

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
            os.replace(temporary, self.path)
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

        O PC ganha uma sessão nova a cada abertura do programa; as antigas ficam
        salvas, mas não contam aqui.
        """
        now = self.clock()
        with self._lock:
            sessions = self._data["sessions"]
            for digest in [d for d in self._seen if d not in sessions]:
                del self._seen[digest]
            return sum(1 for d in sessions if now - self._seen.get(d, float("-inf")) <= window)

    def _find(self, name):
        folded = name.casefold()
        for item in self._data["accounts"]:
            if item["name"].casefold() == folded:
                return item
        return None

    # ---- alterações ----
    def create(self, name, password):
        name = clean_name(name)
        _check_password(password)
        salt = secrets.token_hex(16)
        with self._lock:
            if self._find(name) is not None:
                raise ValueError(f"Já existe uma conta chamada {name}.")
            if len(self._data["accounts"]) >= MAX_ACCOUNTS:
                raise ValueError(f"O limite é de {MAX_ACCOUNTS} contas.")
            self._data["accounts"].append({"name": name, "salt": salt, "hash": _hash_password(password, salt)})
            self._save()
        return name

    def remove(self, name):
        with self._lock:
            item = self._find(clean_name(name))
            if item is None:
                raise ValueError("Conta não encontrada.")
            if item["name"] == self._data["current"]:
                raise ValueError("Saia da conta antes de removê-la.")
            self._data["accounts"].remove(item)
            self._save()

    def set_password(self, name, password):
        """Troca a senha de ``name``; as sessões abertas continuam valendo."""
        _check_password(password)
        salt = secrets.token_hex(16)
        digest = _hash_password(password, salt)
        with self._lock:
            item = self._find(clean_name(name))
            if item is None:
                raise ValueError("Conta não encontrada.")
            item["salt"], item["hash"] = salt, digest
            self._save()
            return item["name"]

    def verify(self, name, password):
        """Devolve o nome canônico da conta se a senha confere; senão None."""
        if not isinstance(name, str) or not isinstance(password, str) or len(password) > MAX_PASSWORD_LENGTH:
            return None
        with self._lock:
            item = self._find(name.strip())
            if item is None:
                return None
            salt, expected, canonical = item["salt"], item["hash"], item["name"]
        try:
            ok = secrets.compare_digest(expected, _hash_password(password, salt))
        except ValueError:
            return None
        return canonical if ok else None

    def login(self, name):
        """Marca ``name`` como a conta deste computador e abre uma sessão."""
        with self._lock:
            item = self._find(name)
            if item is None:
                raise ValueError("Conta não encontrada.")
            if self._data["current"] != item["name"]:
                # Outra pessoa entrou: sessões da conta anterior deixam de valer.
                self._data["sessions"] = {}
            self._data["current"] = item["name"]
            token = self._new_session()
            self._save()
        return token

    def issue(self):
        """Nova sessão para a conta já logada (PC ao abrir, celular pelo QR)."""
        with self._lock:
            if not self._data["current"]:
                return None
            token = self._new_session()
            self._save()
        return token

    def _new_session(self):
        token = secrets.token_hex(32)
        sessions = self._data["sessions"]
        digest = _token_digest(token)
        sessions[digest] = {"created": int(self.clock())}
        self._seen[digest] = self.clock()
        while len(sessions) > MAX_SESSIONS:
            del sessions[next(iter(sessions))]
        return token

    def resolve(self, token):
        """Conta da sessão ``token`` (a conta logada no PC) ou None."""
        if not isinstance(token, str) or not token or len(token) > 128:
            return None
        digest = _token_digest(token)
        with self._lock:
            if self._data["current"] and digest in self._data["sessions"]:
                self._seen[digest] = self.clock()
                return self._data["current"]
        return None

    def revoke_others(self, keep_token):
        """Encerra as sessões da conta logada, menos a de ``keep_token``.

        Serve para um celular perdido: quem clica continua logado; os outros
        aparelhos pedem login de novo (o PC volta sozinho ao reabrir).
        Devolve quantas sessões saíram.
        """
        keep = _token_digest(keep_token) if isinstance(keep_token, str) and keep_token else None
        with self._lock:
            sessions = self._data["sessions"]
            removed = [digest for digest in sessions if digest != keep]
            for digest in removed:
                del sessions[digest]
            if removed:
                self._save()
        return len(removed)

    def logout(self):
        """Desloga o computador e todos os aparelhos ligados a ele."""
        with self._lock:
            previous = self._data["current"]
            self._data["current"] = None
            self._data["sessions"] = {}
            self._save()
        return previous
