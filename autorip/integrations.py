"""Integrações opcionais, downloads limitados e outbox duravel para operação DTF."""
import base64
import json
import math
import os
import secrets
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from .imaging import Image
from .paths import patiently, publish_unique_file, safe_filename, sync_directory
from .net_safety import NoRedirect, is_loopback_host

IMG = (".png", ".tif", ".tiff", ".jpg", ".jpeg", ".webp")
MAX_API_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_ATTACHMENT_BYTES = 200 * 1024 * 1024
MAX_TRELLO_SEEN_BYTES = 8 * 1024 * 1024
# A outbox é lida inteira para reconciliar os destinos confirmados. Limites
# explícitos evitam que um arquivo corrompido ou uma fila sem drenagem consuma
# memória e bloqueie o worker de integrações indefinidamente.
MAX_OUTBOX_BYTES = 16 * 1024 * 1024
MAX_OUTBOX_ITEMS = 1024
_OUTBOX_LOCK = threading.RLock()
_OUTBOX_FLUSH_LOCK = threading.Lock()
_TRELLO_SEEN_LIMIT = 10000  # evita crescimento infinito do registro de anexos
OUTBOX_COUNT_CACHE_SECONDS = 5.0


class Backoff:
    """Espaça as novas tentativas de um destino que segue falhando.

    A primeira falha pode ser um tropeço e é repetida logo; a partir da segunda a
    espera dobra até ``limit``. Fica só na memória: reabrir o programa tenta tudo de novo."""

    def __init__(self, limit, first=30.0, clock=None):
        self.limit, self.first = limit, first
        self._clock = clock or (lambda: time.monotonic())
        self._lock = threading.Lock()
        self._entries = {}

    def ready(self, key):
        with self._lock:
            entry = self._entries.get(key)
            return entry is None or self._clock() >= entry[1]

    def failed(self, key):
        """Registra a falha e devolve quantos segundos esperar."""
        with self._lock:
            now = self._clock()
            for old in [item for item, (_, until) in self._entries.items() if now - until > 2 * self.limit]:
                del self._entries[old]
            count = min(self._entries.get(key, (0, 0))[0] + 1, 32)
            delay = 0.0 if count == 1 else min(self.limit, self.first * 2 ** (count - 2))
            self._entries[key] = (count, now + delay)
            return delay

    def succeeded(self, key):
        with self._lock:
            self._entries.pop(key, None)


_SERVICE_BACKOFF = Backoff(300.0)            # serviço fora do ar ou senha recusada
_ITEM_BACKOFF = Backoff(3600.0)              # aviso ou anexo que o serviço recusa


def _refused_item(exc):
    """O serviço está no ar, mas recusou este aviso: os outros ainda podem passar."""
    return isinstance(exc, urllib.error.HTTPError) and exc.code in (400, 409, 413, 415, 422)


def _service_key(s, name):
    """Trocar endereço, conta ou destino nos Ajustes vale como serviço novo, sem espera."""
    fields = {"webhook": ("webhook_url",), "Trello": ("trello_base", "trello_key", "trello_token", "trello_out_list"),
              "Trello entrada": ("trello_base", "trello_key", "trello_token", "trello_in_list"),
              "Notion": ("notion_base", "notion_token", "notion_db"),
              "Jira": ("jira_url", "jira_email", "jira_token", "jira_project")}[name]
    return name, hash(tuple(getattr(s, field, "") for field in fields))


def _content_length(value, limit):
    """Valida Content-Length como decimal ASCII sem converter inteiros gigantes."""
    if value is None or value == "":
        return None
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
        raise ValueError("Content-Length da integração inválido.")
    digits = value.lstrip("0") or "0"
    limit_digits = str(limit)
    if len(digits) > len(limit_digits):
        return limit + 1
    return int(digits)


class TrelloMetrics:
    """Contadores locais do importador Trello, sem payload ou cardinalidade alta."""

    def __init__(self):
        self._lock = threading.Lock()
        self._invalid_payloads = 0
        self._api_failures = 0
        self._attachment_download_failures = 0

    def invalid_payload(self):
        with self._lock:
            self._invalid_payloads += 1

    def api_failure(self):
        with self._lock:
            self._api_failures += 1

    def attachment_download_failure(self):
        with self._lock:
            self._attachment_download_failures += 1

    def snapshot(self):
        with self._lock:
            return {"invalid_payloads": self._invalid_payloads,
                    "api_failures": self._api_failures,
                    "attachment_download_failures": self._attachment_download_failures}


TRELLO_METRICS = TrelloMetrics()


def _trello_seen_path(home):
    return os.path.join(home, "trello_seen.json")


def _load_trello_seen(home):
    """Preserva registros inválidos para inspeção, sem repetir downloads em silêncio."""
    try:
        with open(_trello_seen_path(home), "rb") as source:
            raw = source.read(MAX_TRELLO_SEEN_BYTES + 1)
    except FileNotFoundError:
        return []
    if len(raw) > MAX_TRELLO_SEEN_BYTES:
        raise ValueError("Registro de anexos Trello excede o limite de 8 MiB; downloads suspensos para evitar duplicação.")
    stored = json.loads(raw.decode("utf-8"))
    if (not isinstance(stored, list) or len(stored) > _TRELLO_SEEN_LIMIT
            or any(type(identifier) is not str or not 1 <= len(identifier) <= 128
                   for identifier in stored)
            or len(set(stored)) != len(stored)):
        raise ValueError("Registro de anexos Trello inválido; downloads suspensos para evitar duplicação.")
    return stored



def _req(url, data=None, headers=None, method=None, timeout=20):
    h = {"User-Agent": "AutoRIP/0.6"}
    h.update(headers or {})
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        h.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(url, data=body, headers=h,
                                     method=method or ("POST" if body is not None else "GET"))
    opener = urllib.request.build_opener(NoRedirect())
    with opener.open(request, timeout=timeout) as response:
        length = response.headers.get("Content-Length")
        if (length := _content_length(length, MAX_API_RESPONSE_BYTES)) is not None and length > MAX_API_RESPONSE_BYTES:
            raise ValueError("Resposta da integração excede o limite de 16 MiB.")
        raw = response.read(MAX_API_RESPONSE_BYTES + 1)
    if len(raw) > MAX_API_RESPONSE_BYTES:
        raise ValueError("Resposta da integração excede o limite de 16 MiB.")
    normalized = raw.lstrip()
    return json.loads(raw) if normalized[:1] in (b"{", b"[") else raw


def _trello(s, path, **query):
    parsed = urllib.parse.urlsplit(s.trello_base)
    host = (parsed.hostname or "").lower().rstrip(".")
    if not ((parsed.scheme == "https" and (host == "trello.com" or host.endswith(".trello.com")))
            or (parsed.scheme == "http" and is_loopback_host(host))):
        raise ValueError("Base Trello precisa ser HTTPS em trello.com (ou loopback para testes locais).")
    return f"{s.trello_base.rstrip('/')}{path}?{urllib.parse.urlencode(query)}"


def _trello_headers(s):
    return {"Authorization": f'OAuth oauth_consumer_key="{s.trello_key}", oauth_token="{s.trello_token}"'}


def _enabled(s):
    names = set()
    if s.webhook_url:
        names.add("webhook")
    if s.trello_key and s.trello_token and s.trello_out_list:
        names.add("Trello")
    if s.notion_token and s.notion_db:
        names.add("Notion")
    if s.jira_url and s.jira_email and s.jira_token and s.jira_project:
        names.add("Jira")
    return names


def enabled_services(s):
    return frozenset(_enabled(s))


def _notion_headers(s):
    return {"Authorization": f"Bearer {s.notion_token}", "Notion-Version": "2022-06-28"}


def _jira_headers(s):
    auth = base64.b64encode(f"{s.jira_email}:{s.jira_token}".encode()).decode()
    return {"Authorization": f"Basic {auth}"}


def notion_title(s):
    """Nome da coluna de título: "Name" em inglês, "Nome" em português, ou o que a pessoa escolheu."""
    database = _req(f"{s.notion_base.rstrip('/')}/databases/{urllib.parse.quote(s.notion_db, safe='')}",
                    headers=_notion_headers(s))
    properties = database.get("properties") if isinstance(database, dict) else None
    for name, kind in (properties.items() if isinstance(properties, dict) else ()):
        if isinstance(kind, dict) and kind.get("type") == "title":
            return name
    raise ValueError("Banco do Notion sem coluna de título.")


def jira_project(s):
    project = _req(f"{s.jira_url.rstrip('/')}/rest/api/3/project/{urllib.parse.quote(s.jira_project, safe='')}",
                   headers=_jira_headers(s))
    if not isinstance(project, dict):
        raise ValueError("Resposta do Jira inválida.")
    return project


def jira_issue_type(project):
    """O tipo que serve de tarefa: "Task", "Tarefa" ou, na falta deles, o primeiro que não é subtarefa nem épico."""
    kinds = [kind for kind in project.get("issueTypes") or () if isinstance(kind, dict) and not kind.get("subtask")
             and isinstance(kind.get("id"), str) and isinstance(kind.get("name"), str)]
    plain = [kind for kind in kinds if kind.get("hierarchyLevel", 0) == 0] or kinds
    for kind in plain:
        if kind["name"].strip().casefold() in ("task", "tarefa"):
            return kind
    if not plain:
        raise ValueError("Projeto do Jira sem tipo de tarefa.")
    return plain[0]


_TARGETS = {}                                 # serviço -> coluna ou tipo aceito, enquanto o programa está aberto


def _send_adapting(key, send, usual, find):
    """Tenta o nome em inglês; recusado (400), pergunta ao serviço o nome certo e manda uma vez mais."""
    known = _TARGETS.get(key)
    try:
        return send(known or usual)
    except urllib.error.HTTPError as exc:
        if exc.code != 400:
            raise
        try:
            right = find()
        except Exception:
            raise exc from None
        if right == (known or usual):
            raise
        result = send(right)
        _TARGETS[key] = right
        return result


def _is_offline(s, offline_check=None):
    try:
        return bool(s.offline_mode or (offline_check and offline_check()))
    except Exception:
        return True


def notify_done(s, job, info, log=print, offline_check=None, already_sent=(), on_failure=None):
    """Tenta cada canal configurado de forma independente e informa o que foi confirmado."""
    required = _enabled(s)
    results = {name: False for name in required}
    already = set(already_sent or ())
    if _is_offline(s, offline_check):
        return results

    filename = safe_filename(job.get("name", "arte"))
    out_name = os.path.basename(job.get("out") or "")
    title = f"RIP pronto: {filename}"
    desc = f"{info.get('width_cm', 0):.2f} x {info.get('height_cm', 0):.2f} cm\nArquivo: {out_name}"
    repeated = job.get("repeated_of")
    repeated = safe_filename(repeated) if isinstance(repeated, str) and repeated else None
    if repeated:
        desc += f"\nAtenção: mesma arte e largura de {repeated} nas últimas 24 h; confira antes de imprimir."
    note = job.get("note") if isinstance(job.get("note"), str) else ""
    if note:
        desc += f"\nObs.: {note}"
    operator = job.get("operator") if isinstance(job.get("operator"), str) else ""
    if operator:
        desc += f"\nConta: {operator}"

    def send(name, fn):
        if name in already or name not in required or _is_offline(s, offline_check):
            return
        try:
            fn()
            results[name] = True
            log(f"Integração {name}: enviado")
        except Exception as exc:
            # Nao imprimir URLs, cabecalhos ou query strings que podem conter credenciais.
            from .integration_check import reason        # aqui dentro: aquele módulo usa este
            log(f"Integração {name}: falhou. {reason(name, exc)}")
            if on_failure is not None:
                on_failure(name, exc)

    if "webhook" in required:
        payload = dict(event="rip_done", name=filename, out=out_name,
                       width_cm=info.get("width_cm"), height_cm=info.get("height_cm"),
                       n_dots=info.get("n_dots"), n_rows=info.get("n_rows"))
        if repeated:
            payload["repeated_of"] = repeated
        if note:
            payload["note"] = note
        if operator:
            payload["operator"] = operator
        send("webhook", lambda: _req(s.webhook_url, payload))

    if "Trello" in required:
        send("Trello", lambda: _req(_trello(s, "/cards", idList=s.trello_out_list,
                                            name=title, desc=desc), headers=_trello_headers(s), method="POST"))

    if "Notion" in required:
        def notion_page(column):
            return _req(f"{s.notion_base.rstrip('/')}/pages", {
                "parent": {"database_id": s.notion_db},
                "properties": {column: {"title": [{"text": {"content": title}}]}},
                "children": [{"object": "block", "type": "paragraph",
                              "paragraph": {"rich_text": [{"type": "text", "text": {"content": desc}}]}}]},
                _notion_headers(s))
        send("Notion", lambda: _send_adapting(_service_key(s, "Notion"), notion_page, "Name", lambda: notion_title(s)))

    if "Jira" in required:
        def jira_issue(kind):
            return _req(f"{s.jira_url.rstrip('/')}/rest/api/3/issue", {
                "fields": {"project": {"key": s.jira_project}, "summary": title,
                           "issuetype": kind,
                           "description": {"type": "doc", "version": 1,
                               "content": [{"type": "paragraph", "content":[{"type":"text","text":desc}]}]}}},
                _jira_headers(s))
        send("Jira", lambda: _send_adapting(_service_key(s, "Jira"), jira_issue, {"name": "Task"},
                                            lambda: {"id": jira_issue_type(jira_project(s))["id"]}))
    return results


def _allowed_attachment_url(url, allow_loopback=False):
    try:
        parsed = urllib.parse.urlsplit(url)
        # Accessing ``port`` forces urlsplit to validate malformed or
        # out-of-range ports. Remote Trello data must not abort an import.
        _ = parsed.port
    except (TypeError, ValueError):
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.username or parsed.password or not host:
        return False
    if parsed.scheme == "http":
        return allow_loopback and is_loopback_host(host)
    if parsed.scheme != "https":
        return False
    return (host == "trello.com" or host.endswith(".trello.com")
            or host.endswith(".s3.amazonaws.com")
            or (host.startswith("s3.") and host.endswith(".amazonaws.com")))


def _download_attachment(url, path, headers, timeout=120, allow_loopback=False):
    if not _allowed_attachment_url(url, allow_loopback=allow_loopback):
        raise ValueError("URL do anexo Trello fora da allowlist HTTPS/loopback.")
    request = urllib.request.Request(url, headers={"User-Agent": "AutoRIP/0.6", **headers})

    class SafeRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, response_headers, newurl):
            if not _allowed_attachment_url(newurl, allow_loopback=allow_loopback):
                return None
            redirected = super().redirect_request(req, fp, code, msg, response_headers, newurl)
            if redirected and urllib.parse.urlsplit(req.full_url).hostname != urllib.parse.urlsplit(newurl).hostname:
                redirected.remove_header("Authorization")
            return redirected

    opener = urllib.request.build_opener(SafeRedirect())
    with opener.open(request, timeout=timeout) as response:
        if not _allowed_attachment_url(response.geturl(), allow_loopback=allow_loopback):
            raise ValueError("Redirecionamento do anexo para host não permitido.")
        content_length = response.headers.get("Content-Length")
        if ((content_length := _content_length(content_length, MAX_ATTACHMENT_BYTES)) is not None
                and content_length > MAX_ATTACHMENT_BYTES):
            raise ValueError("Anexo Trello excede 200 MiB.")
        total = 0
        with open(path, "wb") as target:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_ATTACHMENT_BYTES:
                    raise ValueError("Anexo Trello excede 200 MiB.")
                target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
    if total == 0:
        raise ValueError("Anexo Trello vazio.")
    with Image.open(path) as image:
        image.verify()
    return total


def _trello_attachments(cards, log, metric=None):
    """Filtra o payload remoto sem deixar um item inválido parar o worker."""
    invalid = False

    def mark_invalid(message):
        nonlocal invalid
        if not invalid and metric is not None:
            metric.invalid_payload()
            invalid = True
        log(message)

    if not isinstance(cards, list):
        mark_invalid("Trello: resposta de cartões ignorada (formato inválido).")
        return
    for card in cards:
        if not isinstance(card, dict):
            mark_invalid("Trello: cartão ignorado (formato inválido).")
            continue
        attachments = card.get("attachments", [])
        if not isinstance(attachments, list):
            mark_invalid("Trello: anexos do cartão ignorados (formato inválido).")
            continue
        for attachment in attachments:
            if not isinstance(attachment, dict):
                mark_invalid("Trello: anexo ignorado (formato inválido).")
                continue
            identifier = attachment.get("id")
            name = attachment.get("name")
            url = attachment.get("url")
            if (type(identifier) is not str or not 1 <= len(identifier) <= 128
                    or type(name) is not str or not name
                    or type(url) is not str or not url):
                mark_invalid("Trello: anexo ignorado (campos inválidos).")
                continue
            yield card, attachment


def pull_trello(s, seen: set, log=print, offline_check=None, seen_home=None, on_saved=None):
    """Baixa anexos permitidos e, opcionalmente, persiste recibos entre reinicios.

    O registro e gravado somente apos publicar o arquivo. Uma falha de energia
    entre esses dois passos ainda pode exigir reconciliacao manual (at-least-once).
    """
    if not (s.trello_key and s.trello_token and s.trello_in_list) or _is_offline(s, offline_check):
        return 0
    receipts = _load_trello_seen(seen_home) if seen_home is not None else []
    if seen_home is not None:
        # O registro em disco e a referencia entre reinicios; limite tambem
        # o set em memoria ao mesmo horizonte de recibos.
        seen.clear()
    seen.update(receipts)
    os.makedirs(s.hot_folder, exist_ok=True)
    if _is_offline(s, offline_check):
        return 0
    try:
        cards = _req(_trello(s, f"/lists/{s.trello_in_list}/cards", attachments="true",
                             attachment_fields="name,url,id"), headers=_trello_headers(s))
    except (urllib.error.HTTPError, urllib.error.URLError):
        TRELLO_METRICS.api_failure()
        raise
    trello_base = urllib.parse.urlsplit(s.trello_base)
    allow_loopback = trello_base.scheme == "http" and is_loopback_host(trello_base.hostname or "")
    count = 0
    for card, attachment in _trello_attachments(cards, log, TRELLO_METRICS):
        if _is_offline(s, offline_check):
            return count
        name = safe_filename(attachment["name"])
        identifier = attachment["id"]
        url = attachment["url"]
        if identifier in seen or not name.lower().endswith(IMG):
            continue
        retry_key = (seen_home, identifier)
        if not _ITEM_BACKOFF.ready(retry_key):
            continue
        if not _allowed_attachment_url(url, allow_loopback=allow_loopback):
            log("Trello: anexo ignorado (URL não permitida)")
            continue
        host = (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")
        headers = {}
        if host == "trello.com" or host.endswith(".trello.com"):
            headers = _trello_headers(s)
        fd, temporary = tempfile.mkstemp(prefix=".trello.", suffix=".part", dir=s.hot_folder)
        os.close(fd)
        try:
            try:
                _download_attachment(url, temporary, headers, allow_loopback=allow_loopback)
            except Exception as exc:
                TRELLO_METRICS.attachment_download_failure()
                # Um anexo invalido nao bloqueia os proximos; falhas no disco
                # ao publicar/registrar recibos permanecem fatais.
                delay = _ITEM_BACKOFF.failed(retry_key)
                log(f"Trello: anexo ignorado por falha no download ({type(exc).__name__}): {name}"
                    + (f"; nova tentativa em {math.ceil(delay / 60)} min." if delay else "."))
                continue
            _ITEM_BACKOFF.succeeded(retry_key)
            if _is_offline(s, offline_check):
                continue
            destination = publish_unique_file(temporary, os.path.join(s.hot_folder, name))
            if seen_home is not None:
                # Somente marcamos como visto apos um recibo duravel; se
                # a escrita falhar, alertamos e permitimos reconciliacao.
                next_receipts = [existing for existing in receipts if existing != identifier]
                next_receipts.append(identifier)
                next_receipts = next_receipts[-_TRELLO_SEEN_LIMIT:]
                _atomic_json(_trello_seen_path(seen_home), next_receipts)
                receipts = next_receipts
                seen.clear()
                seen.update(receipts)
            else:
                seen.add(identifier)
            count += 1
            card_name = card.get("name") if isinstance(card.get("name"), str) else ""
            if on_saved is not None and card_name:
                on_saved(destination, card_name)
            log(f"Trello: baixado {os.path.basename(destination)} (cartão {safe_filename(card_name)})")
        finally:
            try: os.remove(temporary)
            except OSError: pass
    return count


def trello_ready(s):
    """Conta recusada ou Trello fora do ar: espera antes de perguntar de novo, em vez de insistir a cada 10 s."""
    return _SERVICE_BACKOFF.ready(_service_key(s, "Trello entrada"))


def trello_result(s, failed):
    key = _service_key(s, "Trello entrada")
    _SERVICE_BACKOFF.failed(key) if failed else _SERVICE_BACKOFF.succeeded(key)


# ---------------- modo offline: fila de avisos ----------------
def _outbox_path(home):
    return os.path.join(home, "outbox.json")


def _atomic_json(path, value):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".outbox.", suffix=".tmp", dir=directory)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            json.dump(value, target, ensure_ascii=False)
            target.flush()
            os.fsync(target.fileno())
        patiently(os.replace, temporary, path)
        sync_directory(directory)
    except BaseException:
        try: os.close(fd)
        except OSError: pass
        try: os.remove(temporary)
        except OSError: pass
        raise


def outbox_load(home):
    path = _outbox_path(home)
    try:
        if os.path.islink(path) or os.path.getsize(path) > MAX_OUTBOX_BYTES:
            raise ValueError("Arquivo de outbox excede o limite de 16 MiB; os avisos locais foram preservados.")
        with open(path, encoding="utf-8") as source:
            items = json.load(source)
    except FileNotFoundError:
        return []
    if (not isinstance(items, list) or len(items) > MAX_OUTBOX_ITEMS
            or any(not isinstance(item, dict) for item in items)):
        raise ValueError("Arquivo de outbox inválido; os avisos locais foram preservados.")
    for item in items:
        sent = item.get("sent", [])
        if not isinstance(sent, list) or any(not isinstance(name, str) for name in sent):
            raise ValueError("Campo de status inválido na outbox; os avisos locais foram preservados.")
        required = item.get("required", [])
        if not isinstance(required, list) or any(not isinstance(name, str) for name in required):
            raise ValueError("Destinos inválidos na outbox; os avisos locais foram preservados.")
    return items


class OutboxCounter:
    """Uma contagem validada, sem reter trabalhos ou disputar o lock de envio."""
    def __init__(self):
        self._lock = threading.Lock()
        self._cached = None

    @staticmethod
    def _signature(path):
        try:
            info = os.stat(path)
        except FileNotFoundError:
            return None
        return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
                info.st_mtime_ns, info.st_ctime_ns)

    def count(self, home):
        home = os.path.abspath(home)
        path = _outbox_path(home)
        with self._lock:
            try:
                signature = self._signature(path)
                cached = self._cached
                if (cached is not None and cached[0] == path and cached[1] == signature
                        and time.monotonic() - cached[3] < OUTBOX_COUNT_CACHE_SECONDS):
                    return cached[2]
                self._cached = None
                count = len(outbox_load(home))
                # Troca/remoção durante a leitura não deve fixar um snapshot velho.
                if self._signature(path) == signature:
                    self._cached = (path, signature, count, time.monotonic())
                return count
            except BaseException:
                self._cached = None
                raise


def outbox_add(home, job, info, *, services=None):
    with _OUTBOX_LOCK:
        items = outbox_load(home)
        if len(items) >= MAX_OUTBOX_ITEMS and services is not None:
            # Avisos que só esperam um serviço já retirado dos Ajustes não podem
            # travar os novos para sempre: saem os mais antigos deles.
            stuck = [item for item in items if item.get("required")
                     and not (set(item["required"]) - set(item.get("sent", []))) & set(services)]
            drop = {id(item) for item in stuck[:len(items) - MAX_OUTBOX_ITEMS + 1]}
            items = [item for item in items if id(item) not in drop]
        if len(items) >= MAX_OUTBOX_ITEMS:
            raise ValueError("A outbox atingiu o limite de 1024 avisos; drene os destinos antes de adicionar novos.")
        job_id = job.get("id")
        if job_id and any(item.get("job_id") == job_id for item in items):
            return False
        item = {"id": secrets.token_hex(12), "job_id": job_id,
                "job": {k: job.get(k) for k in ("name", "out", "repeated_of", "note", "operator")
                        if k in ("name", "out") or job.get(k)},
                "info": info, "sent": []}
        if services is not None:
            item["required"] = sorted(set(services))
        items.append(item)
        _atomic_json(_outbox_path(home), items)
        return True


def _repair_outbox_ids(items):
    """Garante uma identidade única para cada aviso antes de reconciliá-lo.

    Versões antigas podiam gravar itens sem ``id`` e um arquivo parcialmente
    editado também pode conter IDs repetidos. O flush usa o ID como chave de
    atualização; sem esta normalização dois avisos poderiam compartilhar o
    mesmo conjunto de confirmações e um deles ser removido por engano.
    """
    seen = set()
    changed = False
    for item in items:
        identifier = item.get("id")
        if (type(identifier) is not str or not 1 <= len(identifier) <= 128
                or identifier in seen):
            while True:
                identifier = secrets.token_hex(12)
                if identifier not in seen:
                    break
            item["id"] = identifier
            changed = True
        seen.add(identifier)
    return changed


def outbox_flush(s, home, log=print, offline_check=None):
    """Retenta cada servico pendente e remove somente notificacoes confirmadas."""
    if _is_offline(s, offline_check):
        return 0
    active = _enabled(s)
    if not active:
        return 0
    with _OUTBOX_FLUSH_LOCK:
        with _OUTBOX_LOCK:
            items = outbox_load(home)
            changed = _repair_outbox_ids(items)
            for item in items:
                targets = sorted(set(item.get("required", [])) | active)
                if item.get("required") != targets:
                    item["required"] = targets
                    changed = True
            if changed:
                _atomic_json(_outbox_path(home), items)
        if not items:
            return 0
        updates = {}
        completed_ids = set()
        # Serviço fora do ar: não insiste com cada aviso guardado (um tempo limite por aviso).
        paused = {name for name in active if not _SERVICE_BACKOFF.ready(_service_key(s, name))}
        for item in items:
            if _is_offline(s, offline_check):
                break
            required = set(item["required"])
            job, info = item.get("job", {}), item.get("info", {})
            sent = set(item.get("sent", []))
            if not isinstance(job, dict) or not isinstance(info, dict):
                continue
            if required.issubset(sent):
                completed_ids.add(item["id"])
                continue
            waiting = {name for name in active - sent - paused if not _ITEM_BACKOFF.ready((home, item["id"], name))}
            if active <= sent | paused | waiting:
                continue

            def failure(name, exc, item=item):
                if _refused_item(exc):
                    _ITEM_BACKOFF.failed((home, item["id"], name))
                else:
                    paused.add(name)
                    _SERVICE_BACKOFF.failed(_service_key(s, name))

            results = notify_done(s, job, info, log, offline_check=offline_check,
                                  already_sent=sent | paused | waiting, on_failure=failure)
            for name, ok in results.items():
                if ok:
                    sent.add(name)
                    _SERVICE_BACKOFF.succeeded(_service_key(s, name))
            if required.issubset(sent):
                completed_ids.add(item["id"])
            else:
                updates[item["id"]] = sorted(sent)
        with _OUTBOX_LOCK:
            current = outbox_load(home)
            remaining = []
            for item in current:
                identifier = item.get("id")
                if identifier in completed_ids:
                    continue
                if identifier in updates:
                    item["sent"] = updates[identifier]
                remaining.append(item)
            _atomic_json(_outbox_path(home), remaining)
        completed = len(completed_ids)
        if completed:
            log(f"Fila offline: {completed} aviso(s) confirmado(s)")
        return completed
