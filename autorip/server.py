"""Painel local do AutoRIP: servidor HTTP (127.0.0.1) + fila de jobs + modo automático + senha."""
import contextlib
import ipaddress
import socket
import platform
import unicodedata
from collections import deque
import os, sys, json, time, math, hashlib, secrets, tempfile, threading, queue, traceback, webbrowser, io, shutil, stat
import re
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import urllib.error
from urllib.parse import urlparse, parse_qs, urlsplit
from dataclasses import asdict
from contextlib import contextmanager
from . import __version__
from .watermarks import WatermarkCache
from .layout import LayoutItem, content_box, inspect_image, layout_to_svg, sheet_height
from .nesting import nest_layout, utilization
from .config import Settings
from .config_recovery import keep_copy, load_settings
from .event_log import EventLog
from .film_roll import FilmRoll
from .first_steps import FirstSteps
from .hot_notes import HotNotes
from .keep_awake import KeepAwake
from .sheet_compose import compose_sheet, save_sheet, sheet_dpi
from .engine import NotEnoughSpace, Rip
from .prt import read_header
from .prints import PrintCatalog
from . import cloud_drive
from .watcher import EXTS, FolderWake, HOT_FOLDER_METRICS, _signature, _stable_files
from .paths import (ProcessLock, publish_unique_file, safe_filename, move_unique, next_available_path,
                    patiently, read_archive_marker, remove_archive_marker, write_archive_marker,
                    file_sha256, source_signature_matches, write_json_atomic)
from . import art_tools, backup, folder_browser, icc_profiles, integration_check, proof_art, prt_preview
from . import integrations, agent, updater, printexp_network, printexp_tcp, ai_accounts, ink, report
from .mobile_access import MobileAccess
from .accounts import Accounts, AccountsReadOnly, clean_name as clean_account_name
from PIL import ImageDraw
from .imaging import Image
from .http_request import (MAX_JSON_DEPTH, MAX_REQUEST_HEADER_BYTES, MAX_REQUEST_HEADER_FIELDS,  # noqa: F401
                           _DeadlineHeaderReader, _is_ascii_decimal, _validate_json_depth,
                           _validate_request_framing, _validate_request_headers, parse_json_object)
from .journal import (INFO_FIELDS, SOURCE_DPI_FIELDS, marked_output, never_published, new_print_id, reconcile,
                      release_unpublished, require_same_source, still_unpublished, write_output_metadata)
from .net_safety import is_loopback_host
from .os_errors import is_disk_full, operator_os_error
from .redaction import _redact_diagnostic_log
from .server_metrics import ServerMetrics
from .sessions import MAX_SESSIONS, SESSION_IDLE_SECONDS, SessionTokens  # noqa: F401
from .thumbnails import (_encode_thumbnail, _load_thumbnail, _save_thumbnail_atomic,  # noqa: F401
                         _SourcePreview, _thumbnail_owned, _write_thumbnail_atomic)
import segno

# Uploads de arte nao possuem teto artificial; permanecem protegidos por
# Content-Length valido, espaco livre em disco e validacao do formato pelo Pillow.
MAX_UPLOAD_BYTES = None
MIN_FREE_DISK_BYTES = 128 * 1024 * 1024
MAX_IMAGE_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_BRAND_LOGO_BYTES = MAX_IMAGE_UPLOAD_BYTES
MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_PENDING_JOBS = 100
MAX_JOB_HISTORY = 50
DUPLICATE_WINDOW_SECONDS = 24 * 3600
MAX_RECENT_ART = 500
MOBILE_ADDRESS_CHECK_SECONDS = 30.0
UNSUPPORTED_CHECK_SECONDS = 10.0
FOLDER_CHECK_SECONDS = 5.0
OUTPUT_RETRY_SECONDS = 2.0
# Pastas de produção conferidas o tempo todo: (ajuste, nome na tela).
WATCHED_FOLDERS = (("hot_folder", "entrada"), ("output_folder", "saída"), ("printed_folder", "impressos"),
                   ("done_folder", "concluídos"), ("error_folder", "erros"))
DIAGNOSTIC_LOG_LINES = 400
# Abaixo disto a arte impressa começa a mostrar serrilhado a uma distância normal de leitura.
LOW_PRINT_DPI = 150
UNSUPPORTED_EXTS = (".pdf", ".psd", ".psb", ".ai", ".eps", ".cdr", ".svg", ".gif", ".bmp", ".heic", ".heif", ".avif",
                    ".zip", ".rar", ".7z")
MAX_LOG_BYTES = 5 * 1024 * 1024
MAX_DONE_LISTING = 60
RECENT_ART_FILE = "artes_recentes.json"
MAX_DUPLICATE_HASH_BYTES = 1024 * 1024 * 1024
LOW_DISK_BYTES = 3 * 1024 ** 3
MAX_PRINTED_BATCH = 500
LAST_SHEET_FILE = "folha.json"
ROLL_LOW_M = 3.0
EMPTY_FILM_WARN_CM = 2.0
BATCH_IDLE_SECONDS = 8.0
REQUEST_SUFFIX = ".request.json"
_SHEET_NOTE = re.compile(r"(?: · |^)Folha com \d+ peça\(s\) de \d+ arte\(s\)$")
MAX_SHEET_PIECES = 300
REDO_RESERVE_BYTES = 128 * 1024 ** 2
DISK_CHECK_SECONDS = 15.0
PRINTED_CLEANUP_SECONDS = 3600.0
RIP_TIME_SAMPLES = 20
MIN_RIP_TIME_SAMPLES = 3
MAX_STATE_HISTORY = 12
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128
MAX_PRINTED_HISTORY = 40
MAX_SEARCH_SECONDS = 4.0
PRINTED_SCAN_SECONDS = 30.0
SECRET_FIELDS = ("trello_key", "trello_token", "notion_token", "jira_token", "anthropic_key")


MAX_HTTP_WORKERS = 64


class AutoRIPHTTPServer(ThreadingHTTPServer):
    """Listener com concorrência limitada que não prende o processo ao fechar.

    O encerramento do painel pode ser solicitado enquanto um navegador ainda
    envia um upload ou mantém uma conexão aberta. ``ThreadingHTTPServer``
    aguarda threads não-daemon em ``server_close`` por padrão; isso faria o
    fechamento da janela depender do timeout do cliente. O worker e o journal
    já protegem as operações de produção, então as threads HTTP podem ser
    descartadas com o processo durante o shutdown.
    """

    daemon_threads = True
    block_on_close = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Cada conexão aceita mantém um worker até ser encerrada. Limitar a
        # quantidade impede clientes lentos simultâneos de esgotarem threads.
        self._worker_slots = threading.BoundedSemaphore(MAX_HTTP_WORKERS)

    def process_request(self, request, client_address):
        if not self._worker_slots.acquire(blocking=False):
            # Informe o cliente para tentar novamente, sem criar mais uma thread.
            try:
                request.settimeout(0.25)
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\n"
                                b"Connection: close\r\nContent-Length: 0\r\n"
                                b"Retry-After: 1\r\n\r\n")
            except OSError:
                pass
            finally:
                try:
                    self.shutdown_request(request)
                except OSError:
                    pass
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._worker_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._worker_slots.release()


MAX_LOGIN_TRACKED_IPS = 1024
MAX_NOTE_LENGTH = 120
# Timeout por inatividade não basta: bytes espaçados podem manter uma conexão
# e o lock global de upload ocupados sem limite. O prazo total escala com o corpo.
REQUEST_BODY_MIN_RATE_BYTES_PER_SECOND = 64 * 1024
REQUEST_BODY_GRACE_SECONDS = 60.0
# Um cliente lento não deve conseguir manter o worker ocupado durante os 180 s
# do timeout do socket apenas enviando um byte de cabeçalho por vez.
REQUEST_HEADER_TIMEOUT_SECONDS = 15.0


def _clean_note(value):
    """Uma linha de texto: sem caracteres de controle, espaços colapsados, no máximo MAX_NOTE_LENGTH."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("A observação precisa ser texto.")
    text = " ".join("".join(ch if ch.isprintable() else " " for ch in value).split())
    if len(text) > MAX_NOTE_LENGTH:
        raise ValueError(f"A observação pode ter no máximo {MAX_NOTE_LENGTH} caracteres.")
    return text


def _label_customer(note):
    """Começo da observação que cabe no índice do filme, sem partir a palavra no meio."""
    note = _SHEET_NOTE.sub("", note or "").strip()
    return note if len(note) <= 40 else note[:41].rsplit(" ", 1)[0][:40]


def _fold(text):
    """Sem acento e sem maiúsculas: "sao" acha "São"."""
    return "".join(ch for ch in unicodedata.normalize("NFD", str(text)) if not unicodedata.combining(ch)).casefold()


def _search_words(query):
    return _fold(query if isinstance(query, str) else "")[:120].split()


def _matches(words, *texts):
    haystack = _fold(" ".join(str(text) for text in texts if text))
    return all(word in haystack for word in words)


def _marker_operator(marker):
    """Conta gravada no marcador de recuperação ("" se ausente ou inválida)."""
    try:
        return clean_account_name(marker.get("operator")) if marker.get("operator") else ""
    except ValueError:
        return ""


class UpdateBusyError(RuntimeError):
    """Atualização recusada porque um RIP está em andamento."""


class InsufficientStorageError(Exception):
    pass


class QueueFullError(RuntimeError):
    """Capacidade temporariamente ocupada por trabalhos ou entradas em preparação."""


class JobPaused(Exception):
    """Interrupcao cooperativa segura no limite de uma tira de RIP."""


class JobCancelled(Exception):
    """Cancelamento cooperativo sem publicar um PRT parcial."""


_DAMAGED_IMAGE_HINTS = ("truncated", "broken", "corrupt", "decoder error", "decoding error",
                        "unrecognized data stream", "premature end", "could not create decoder object",
                        "failed to read next frame")
# Falta de codec no Pillow ("decoder X not available", "WEBP support not installed") é
# problema da instalação, não do arquivo: reexportar não resolveria; mantém o texto original.
_MISSING_CODEC_HINTS = ("not available", "support not installed")


def operator_image_error(exc):
    """Mensagem em português para uma arte ilegível, ou ``None`` se não for o caso.

    O Pillow descreve o problema em inglês e com o caminho interno do arquivo;
    o operador precisa saber o que fazer. O detalhe técnico continua no registro."""
    if any(hint in str(exc).lower() for hint in _MISSING_CODEC_HINTS):
        return None
    if isinstance(exc, Image.UnidentifiedImageError):
        return ("Não é uma imagem válida (arquivo corrompido ou em outro formato). "
                "Exporte a arte de novo em PNG e envie outra vez.")
    if isinstance(exc, SyntaxError) or (isinstance(exc, OSError) and exc.errno is None
                                        and any(hint in str(exc).lower() for hint in _DAMAGED_IMAGE_HINTS)):
        return ("A imagem está incompleta ou corrompida (cópia ou download interrompido?). "
                "Copie ou exporte o arquivo de novo e envie outra vez.")
    return None


class AlreadySent(ValueError):
    """O trabalho já foi (ou pode ter sido) enviado ao PrintExp; reenviar pede confirmação.

    ``previous``: horário da última tentativa, que o painel devolve ao confirmar."""

    def __init__(self, message, previous):
        super().__init__(message)
        self.previous = previous


def _stamp_printed(path):
    """Mover preserva a data do arquivo; o histórico de impressos ordena pela hora da impressão."""
    try:
        if not os.path.islink(path):
            os.utime(path)
    except OSError:
        pass                                    # arquivo preso pelo PrintExp: fica a data antiga


def _load_recent_art(path, now):
    """Histórico de artes das últimas 24 h; arquivo ausente ou estranho vira histórico vazio."""
    try:
        if os.path.islink(path) or os.path.getsize(path) > 4 * 1024 * 1024:
            return {}
        with open(path, encoding="utf-8") as source:
            data = json.load(source)
    except (OSError, ValueError):
        return {}
    recent = {}
    items = data.get("items") if isinstance(data, dict) and data.get("version") == 1 else None
    for item in items if isinstance(items, list) else []:
        if not (isinstance(item, list) and len(item) == 5):
            continue
        digest, width, name, seen, source = item
        if (isinstance(digest, str) and len(digest) == 64
                and all(char in "0123456789abcdef" for char in digest) and isinstance(name, str)
                and (width is None or (isinstance(width, (int, float)) and not isinstance(width, bool)))
                and isinstance(seen, (int, float)) and not isinstance(seen, bool)
                and 0 <= now - seen <= DUPLICATE_WINDOW_SECONDS and (source is None or isinstance(source, str))):
            recent[(digest, width)] = (name, float(seen), source)
    while len(recent) > MAX_RECENT_ART:
        del recent[next(iter(recent))]
    return recent


def _art_key(path, width_cm):
    """Conteúdo + largura pedida; None quando não dá para ler (o aviso é só um extra)."""
    try:
        if os.path.getsize(path) > MAX_DUPLICATE_HASH_BYTES:
            return None
        return (file_sha256(path), None if width_cm is None else round(float(width_cm), 3))
    except (OSError, ValueError):
        return None


def _source_key(path):
    """Identidade de fila comum ao caminho original, aliases e casing Windows."""
    return os.path.normcase(os.path.realpath(path))


def _format_dpi(value):
    return f"{value:.0f}" if abs(value - round(value)) < 0.05 else f"{value:.1f}"


def source_dpi_note(info):
    """Trecho de log com o DPI lido do arquivo de origem."""
    x, y = info.get("source_dpi_x"), info.get("source_dpi_y")
    if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
        return ""
    dpi = _format_dpi(x) if abs(x - y) < 0.05 else f"{_format_dpi(x)} x {_format_dpi(y)}"
    if info.get("source_dpi_assumed"):
        return f"  (arquivo sem DPI; usado {dpi} dpi)"
    return f"  (arquivo {dpi} dpi)"


def job_size_summary(info):
    """Tamanho final e DPI do arquivo, exibidos no card do trabalho."""
    summary = {"width_cm": round(float(info["width_cm"]), 2),
               "height_cm": round(float(info["height_cm"]), 2)}
    for key in ("source_dpi_x", "source_dpi_y"):
        if isinstance(info.get(key), (int, float)):
            summary[key] = info[key]
    if "source_dpi_x" in summary:
        summary["source_dpi_assumed"] = bool(info.get("source_dpi_assumed"))
    if isinstance(info.get("print_dpi"), (int, float)):
        summary["print_dpi"] = info["print_dpi"]
    for key in ("rotated", "opaque"):
        if info.get(key):
            summary[key] = True
    return summary


def _prt_length_cm(path):
    """Comprimento de rolo que o PRT gasta, com as margens; ``None`` se não dá para ler."""
    try:
        header = read_header(path)
        return header["n_rows"] / header["dpi_y"] * 2.54
    except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError):
        return None


def empty_film_cm(preview, info):
    """Centímetros de rolo gastos com borda vazia da arte, medidos na miniatura (0 = quase nada ou não dá para medir)."""
    if preview is None or preview.mode != "RGBA" or not info.get("height_cm"):
        return 0.0
    with preview.getchannel("A") as alpha:
        box = alpha.point(lambda value: 255 if value > 8 else 0).getbbox()
    if box is None:
        return 0.0
    # O comprimento do rolo é a altura da arte, ou a largura quando ela foi girada.
    side = 0 if info.get("rotated") else 1
    empty = 1 - (box[side + 2] - box[side]) / preview.size[side]
    wasted = info["height_cm"] * empty
    return wasted if empty >= .1 and wasted >= EMPTY_FILM_WARN_CM else 0.0


def art_warnings(info, white=True, empty_cm=0.0):
    """O que o operador precisa ver antes de gastar filme: fundo impresso e arte sem resolução."""
    warnings = []
    if info.get("opaque") and white:
        warnings.append("a arte não tem transparência: o fundo inteiro será impresso, com branco atrás")
    dpi = info.get("print_dpi")
    if isinstance(dpi, (int, float)) and 0 < dpi < LOW_PRINT_DPI:
        warnings.append(f"resolução baixa no tamanho impresso ({dpi:.0f} dpi): pode sair serrilhada")
    if empty_cm > 0:
        warnings.append(f"a arte tem {f'{empty_cm:.1f}'.replace('.', ',')} cm de borda vazia no comprimento do filme: "
                        "recorte antes, ou monte pelo Planejar folha, que desconta as bordas")
    return warnings


# Cópias pela metade do próprio programa: PRT em gravação, folha, refazer, reimpressão, publicação e anexo.
_LEFTOVER = re.compile(r"\.(?:.+\.prt|folha|redo|reprint|publish|move|trello|prova|ajuste)\.[a-z0-9_]{8}\.part", re.IGNORECASE)


def _journal_folders(settings, home):
    """Onde pode haver arte com journal: a entrada, a reserva do modo automático e cada envio pelo painel."""
    inbox = os.path.join(home, "manual")
    folders = [settings.hot_folder, os.path.join(settings.hot_folder, ".autorip_processing"), inbox]
    with contextlib.suppress(OSError), os.scandir(inbox) as entries:
        folders += [entry.path for entry in entries if entry.is_dir(follow_symlinks=False)]
    return folders


def remove_leftovers(settings):
    """Apaga o que uma queda de energia deixou pela metade; devolve quantos arquivos e bytes.

    Só pode rodar com as travas das pastas na mão e antes de a fila começar: aí nenhum
    desses arquivos está em uso. O original de cada um continua no lugar dele."""
    count = size = 0
    folders = {os.path.realpath(path) for path in (settings.output_folder, settings.temp_folder, settings.hot_folder,
                                                   os.path.join(settings.hot_folder, ".autorip_processing")) if path}
    for folder in folders:
        try:
            with os.scandir(folder) as entries:
                found = [entry for entry in entries
                         if _LEFTOVER.fullmatch(entry.name) and entry.is_file(follow_symlinks=False)]
        except OSError:
            continue
        for entry in found:
            with contextlib.suppress(OSError):
                length = entry.stat(follow_symlinks=False).st_size
                os.remove(entry.path)
                count, size = count + 1, size + length
    return count, size


def _has_art(folder, limit=200):
    """Há arte solta nesta subpasta? Olha só os primeiros itens, para não pesar em pastas enormes."""
    try:
        with os.scandir(folder) as entries:
            return any(entry.name.lower().endswith(EXTS) for _, entry in zip(range(limit), entries))
    except OSError:
        return False


def _output_disks(settings):
    found = []
    for folder in (settings.output_folder, getattr(settings, "temp_folder", "")):
        with contextlib.suppress(OSError, ValueError):
            if folder:
                found.append(shutil.disk_usage(folder))
    return found


def _free_bytes(settings):
    """Espaço livre no disco mais apertado entre os que recebem o PRT; ``None`` se não der para saber."""
    return min((disk.free for disk in _output_disks(settings)), default=None)


def _total_bytes(settings):
    return min((disk.total for disk in _output_disks(settings)), default=0)


def _size_text(size):
    return f"{size / 1024 ** 3:.1f} GB".replace(".", ",") if size >= 1024 ** 3 else f"{size // 1024 ** 2} MB"


def _disk_full(settings, needed=0):
    """O que dizer quando não cabe mais um PRT ("" = tem espaço)."""
    free = _free_bytes(settings)
    if free is None or free >= max(needed, MIN_FREE_DISK_BYTES):
        return ""
    asks = f", e esta arte precisa de {_size_text(needed)}" if needed else ""
    return (f"O disco está cheio: {_size_text(free)} livres{asks}. Libere espaço, por exemplo apagando os PRTs já "
            "impressos. A arte recomeça sozinha.")


def folder_error(folder):
    """Motivo pelo qual a pasta não pode ser usada agora ("" = tudo certo); recria a que foi apagada."""
    try:
        os.makedirs(folder, exist_ok=True)
        with os.scandir(folder):
            return ""
    except OSError as exc:
        return operator_os_error(exc) or "A pasta não abre. Confira se a unidade ou a rede está conectada."


def _parse_width_cm(value):
    if value is None or value == "":
        return None
    try:
        if isinstance(value, bool):
            raise ValueError()
        width = float(value)
        if not math.isfinite(width) or not 0 < width <= 300:
            raise ValueError()
    except (ValueError, TypeError, OverflowError):
        raise ValueError("A largura precisa estar entre 0 e 300 cm.") from None
    return width


def res_path(*p):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, "autorip", *p)


# Ativos públicos do painel: caminho HTTP -> (arquivo em autorip/ui, tipo, limite).
UI_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8", None),
    "/index.html": ("index.html", "text/html; charset=utf-8", None),
    "/looney.css": ("looney.css", "text/css; charset=utf-8", None),
    **{f"/{name}": (name, "application/javascript; charset=utf-8", None) for name in (
        "planner.js", "printexp-network.js", "printexp-panel.js", "pickers.js", "mobile-connect.js", "ai-accounts.js",
        "uploads.js", "motion.js")},
    **{f"/{name}": (name, "image/png", 256 * 1024) for name in (
        "brand-mark.png", "mobile-android-qr.png", "mobile-ios-guide-qr.png")},
    "/backdrop.webp": ("backdrop.webp", "image/webp", 512 * 1024),
}
# O painel pode carregar vários scripts, folhas de estilo e imagens. O limite é
# agregado para que uma instalação futura com muitos assets não retenha tudo
# indefinidamente; uma entrada individual maior que ele é servida, mas não é
# armazenada.
MAX_UI_ASSET_CACHE_BYTES = 8 * 1024 * 1024
_ui_asset_cache = {}
_ui_asset_lock = threading.Lock()
_ui_asset_inflight = {}


class _UiAssetLoad:
    """Resultado compartilhado enquanto uma thread carrega um asset do disco."""

    def __init__(self):
        self.done = threading.Event()
        self.result = None
        self.error = None


def _finish_ui_asset_load(name, load, result=None, error=None):
    """Publica o resultado e acorda waiters, inclusive quando o resultado falha."""
    with _ui_asset_lock:
        load.result = result
        load.error = error
        if _ui_asset_inflight.get(name) is load:
            del _ui_asset_inflight[name]
        load.done.set()


def _ui_asset(path):
    """Retorna (bytes, tipo, ETag), False se indisponível ou None se não é ativo."""
    spec = UI_ASSETS.get(path)
    if spec is None:
        return None
    name, ctype, limit = spec
    with _ui_asset_lock:
        cached = _ui_asset_cache.get(name)
        if cached is not None:
            # Reinsere no fim para que o primeiro item seja o menos usado.
            _ui_asset_cache[name] = _ui_asset_cache.pop(name)
            SERVER_METRICS.asset(cache_hit=True)
            return cached
        load = _ui_asset_inflight.get(name)
        if load is None:
            load = _ui_asset_inflight[name] = _UiAssetLoad()
            loader = True
        else:
            loader = False
    if not loader:
        SERVER_METRICS.asset_coalesced()
        load.done.wait()
        if load.error is not None:
            raise load.error
        return load.result
    SERVER_METRICS.asset()
    try:
        with open(res_path("ui", name), "rb") as source:
            data = source.read() if limit is None else source.read(limit + 1)
    except OSError:
        SERVER_METRICS.asset_failure()
        _finish_ui_asset_load(name, load, False)
        return False
    except Exception as exc:
        SERVER_METRICS.asset_failure()
        _finish_ui_asset_load(name, load, error=exc)
        raise
    except BaseException as exc:
        _finish_ui_asset_load(name, load, error=exc)
        raise
    if limit is not None and len(data) > limit:
        SERVER_METRICS.asset_rejection()
        _finish_ui_asset_load(name, load, False)
        return False
    entry = (data, ctype, '"' + hashlib.sha256(data).hexdigest()[:32] + '"')
    with _ui_asset_lock:
        cached = _ui_asset_cache.get(name)
        if cached is not None:
            _ui_asset_cache[name] = _ui_asset_cache.pop(name)
            result = cached
        elif len(data) <= MAX_UI_ASSET_CACHE_BYTES:
            cached_bytes = sum(len(item[0]) for item in _ui_asset_cache.values())
            while _ui_asset_cache and cached_bytes + len(data) > MAX_UI_ASSET_CACHE_BYTES:
                first = next(iter(_ui_asset_cache))
                removed = _ui_asset_cache.pop(first)
                cached_bytes -= len(removed[0])
            _ui_asset_cache[name] = entry
            result = entry
        else:
            result = entry
    _finish_ui_asset_load(name, load, result)
    return result


def _read_binary_file(path, maximum=None):
    """Lê um asset e libera o descritor antes de enviar o corpo HTTP.

    Quando há um orçamento, lê no máximo um byte além dele para evitar que um
    arquivo legado ou alterado fora do painel cause uma alocação sem limite.
    """
    with open(path, "rb") as source:
        data = source.read() if maximum is None else source.read(maximum + 1)
    if maximum is not None and len(data) > maximum:
        return None
    return data


def home_dir():
    h = os.environ.get("AUTORIP_HOME")
    if not h:
        h = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "AutoRIP")
    existed = os.path.isdir(h)
    os.makedirs(h, mode=0o700, exist_ok=True)
    if not existed and os.name != "nt":
        try: os.chmod(h, 0o700)
        except OSError: pass
    return h


class App:
    def __init__(self):
        self.home = home_dir()
        self.cfg_path = os.path.join(self.home, "autorip.json")
        self.auth_path = os.path.join(self.home, "auth.json")
        self.hot_history_path = os.path.join(self.home, "hot_folders.json")
        self.events = EventLog(self.home)
        self.s, config_notice = load_settings(self.cfg_path, base=self.home)
        self.s.validate()
        self.config_notice = config_notice
        if os.path.isfile(self.cfg_path):
            keep_copy(self.cfg_path)
        self.ai_provider_summary = ai_accounts.summary(self.s)
        self.rip = Rip(self.s)
        self._watermark_cache = WatermarkCache()
        self._layout_lock = threading.Lock()
        self._compose_lock = threading.Lock()
        self.film_roll = FilmRoll(self.home)
        self.first_steps = FirstSteps(self.home)
        self.hot_notes = HotNotes(self.home)
        self.art_lock = threading.Lock()          # uma arte ajustada por vez: cada uma ocupa muita memória
        self.hot_subfolders = []
        self.queue_done = None
        self._batch = []
        self._batch_started, self._batch_finished = 0.0, None
        self._awake = KeepAwake()      # só o processador da fila usa: a trava vale para a thread dele
        self.mobile_access = None
        self.unsupported_files = []
        self.mobile_access_lock = threading.RLock()
        # O worker de integrações pode estar aguardando o próximo polling;
        # um evento próprio permite acordá-lo durante o encerramento do painel.
        self._integration_stop_event = threading.Event()
        self._integration_thread = None
        self._integration_state_lock = threading.Lock()
        self._integration_shutdown_requested_at = None
        self._integration_stopped_at = None
        self.auto = self.s.auto_mode
        self.jobs, self.log_lines, self.tokens = [], [], SessionTokens()
        self.update_offer = None
        self._update_checking = threading.Lock()
        self._update_wake = threading.Event()
        self.accounts = Accounts(os.path.join(self.home, "accounts.json"))
        if self.accounts.load_error:
            self.log_lines.append(time.strftime("%H:%M:%S ") + "ERRO: contas: " + self.accounts.load_error)
        self.q = queue.Queue()
        self.lock = threading.RLock()
        self.settings_lock = threading.RLock()
        self.print_lock = threading.Lock()
        self._hot_listing_lock = threading.Lock()
        self.printexp_network_lock = threading.Lock()
        self.printexp_send_lock = threading.Lock()
        self.print_catalog = PrintCatalog()
        self._outbox_counter = integrations.OutboxCounter()
        self.upload_lock = threading.Lock()
        self.upload_receive_lock = threading.Lock()
        self.login_attempts = {}
        self._printed_by_panel = set()
        self.archive_pending = {}
        self.invalid_journal_alerts = set()
        self.queued_sources = set()
        self._admission_reservations = set()
        self.source_jobs = {}
        self._recent_art = _load_recent_art(os.path.join(self.home, RECENT_ART_FILE), time.time())
        self._recent_art_seq = 0
        self._recent_art_saved = 0
        self._recent_art_save_lock = threading.Lock()
        self.job_controls = {}
        self._watch_locks = []
        self._output_locks = []
        self._active_output_key = None
        self._known_hot_folders = [os.path.normcase(os.path.realpath(self.s.hot_folder))]
        try:
            with open(self.hot_history_path, encoding="utf-8") as source:
                history = json.load(source)
            if isinstance(history, list):
                for folder in history[:100]:
                    if isinstance(folder, str) and folder and os.path.isabs(folder) and os.path.isdir(folder):
                        canonical = os.path.normcase(os.path.realpath(folder))
                        if canonical not in self._known_hot_folders:
                            self._known_hot_folders.append(canonical)
        except (OSError, ValueError):
            pass
        self.inbox = os.path.join(self.home, "manual"); os.makedirs(self.inbox, exist_ok=True)
        self.processing_folder = os.path.join(self.s.hot_folder, ".autorip_processing")
        # Travas que serve() não conseguiu pegar porque a pasta estava fora do ar.
        self._locks_missing = set()
        self.folder_problems = []
        self._check_folders()
        if not folder_error(self.s.hot_folder):
            os.makedirs(self.processing_folder, exist_ok=True)
        if config_notice:
            self.log("ERRO: " + config_notice)
        if self.rip.icc_error:
            self.log(self.rip.icc_error)
        elif not self.s.icc_path:
            self.log("AVISO: sem perfil ICC, a cor é aproximada. Escolha o perfil da impressora em Configurações.")
        # Observador e aviso no log antes de servir pedidos: o estado do painel
        # não muda depois por causa disso.
        self._wake = FolderWake(metrics=HOT_FOLDER_METRICS)
        try:
            self._wake.watch(self.s.hot_folder)
        except OSError:
            pass
        self.log(self._wake_message(self._wake.active, self.s.poll_seconds))
        threading.Thread(target=self._worker, daemon=True).start()
        threading.Thread(target=self._watch, daemon=True).start()
        if getattr(sys, "frozen", False):
            threading.Thread(target=self._update_loop, daemon=True).start()

    # ---- atualização: procura sozinho, instala só quando o operador aceita ----
    def _update_loop(self):
        while True:
            self.check_for_update()
            self._update_wake.wait(updater.RECHECK_SECONDS)
            self._update_wake.clear()

    def check_for_update(self, force=True, manual=False):
        """Procura e baixa a versão nova (conferida pelo SHA-256); nunca instala.

        A procura automática respeita a opção auto_update; o botão do painel
        (manual=True) procura mesmo com ela desligada. Modo offline sempre bloqueia.
        """
        if not self._update_checking.acquire(blocking=False):
            return self.update_offer
        try:
            with self.settings_lock:
                enabled, offline = self.s.auto_update, self.s.offline_mode
            if offline or not (enabled or manual):
                return self.update_offer
            state = updater.stage_latest(self.home, __version__, offline=offline, force=force, log=self.log)
            if state and state.get("version") and (not self.update_offer or self.update_offer.get("version") != state["version"]):
                self.log(f"Atualização disponível: AutoRIP {state['version']}. Clique em Atualizar agora no painel.")
            self.update_offer = state or None
            return self.update_offer
        finally:
            self._update_checking.release()

    def update_summary(self):
        offer = self.update_offer
        if not offer or not offer.get("version"):
            return None
        return {"version": offer["version"], "notes_url": offer.get("notes_url", "")}

    def install_update(self):
        """Roda o instalador conferido e encerra o AutoRIP para ele substituir os arquivos."""
        offer = self.update_offer
        if not offer:
            raise FileNotFoundError("Nenhuma atualização pronta para instalar.")
        with self.lock:
            busy = sum(job.get("status") in ("processando", "pausando", "cancelando") for job in self.jobs)
        if busy:
            raise UpdateBusyError("Há um RIP em andamento. Espere terminar (ou pause a fila) e clique em Atualizar de novo.")
        with self.lock:
            receiving = bool(self._admission_reservations)
        if receiving:
            raise UpdateBusyError("Uma arte está sendo recebida. Espere o envio terminar e clique em Atualizar de novo.")
        if self.printexp_send_lock.locked():
            raise UpdateBusyError("Um trabalho está sendo enviado ao PrintExp. Espere terminar e clique em Atualizar de novo.")
        if not updater.install_staged(offer, self.home, log=self.log):
            self.update_offer = None
            raise RuntimeError("O instalador baixado não confere mais; ele será baixado de novo.")
        self.log(f"Atualizando para o AutoRIP {offer['version']}; o programa fecha e abre de novo sozinho.")
        return offer["version"]

    def log(self, msg):
        with self.lock:
            self.log_lines.append(time.strftime("%H:%M:%S ") + msg); self.log_lines[:] = self.log_lines[-200:]
        events = self.__dict__.get("events")
        if events is not None:
            events.write(msg)

    def _log_failure(self, what, error):
        """Falha que se repete a cada varredura: uma linha quando começa, outra quando passa.

        Sem isso, uma pasta de rede fora do ar enchia o registro e apagava o resto do dia."""
        known = self.__dict__.setdefault("_repeated_failures", {})
        text = None if error is None else f"{type(error).__name__}: {error}"
        if known.get(what) == text:
            return
        if text is None:
            known.pop(what, None)
            self.log(f"Voltou ao normal: {what}")
        else:
            known[what] = text
            self.log(f"Falha {what}: {operator_os_error(error) or text}")

    def _check_folders(self, now=None):
        """Pasta de produção em rede ou pen drive fora do ar: avisa no painel e volta sozinha."""
        now = time.monotonic() if now is None else now
        if now < getattr(self, "_folder_check_at", 0.0):
            return self.folder_problems
        self._folder_check_at = now + FOLDER_CHECK_SECONDS
        with self.settings_lock:
            folders = [(key, label, getattr(self.s, key)) for key, label in WATCHED_FOLDERS]
        problems = []
        for key, label, folder in folders:
            error = folder_error(folder)
            if not error and key in self._locks_missing:
                error = self._take_missing_lock(key, folder)
            if error:
                problems.append(dict(key=key, folder=label, path=folder, error=error))
        before = {item["key"]: item for item in self.folder_problems}
        after = {item["key"]: item for item in problems}
        for key, item in after.items():
            if before.get(key) != item:
                self.log(f"ERRO: pasta de {item['folder']} fora do ar ({item['path']}). {item['error']}")
        for key, item in before.items():
            if key not in after:
                self.log(f"Pasta de {item['folder']} voltou; o trabalho continua.")
        self.folder_problems = problems
        return problems

    def _take_missing_lock(self, key, folder):
        name, locks = ((".autorip.watch.lock", self._watch_locks) if key == "hot_folder"
                       else (".autorip.output.lock", self._output_locks))
        try:
            lock = ProcessLock(os.path.join(folder, name)).acquire()
        except RuntimeError:
            return "Outro AutoRIP já está usando esta pasta. Feche o outro ou escolha outra pasta nos Ajustes."
        except OSError as exc:
            return operator_os_error(exc) or "A pasta não aceita gravação."
        with self.settings_lock:
            locks.append(lock)
        self._locks_missing.discard(key)
        return ""

    def _folder_blocked(self, *keys):
        return any(item["key"] in keys for item in self.__dict__.get("folder_problems") or ())

    @staticmethod
    def _output_lock_key(folder):
        path = os.path.join(folder, ".autorip.output.lock")
        return os.path.normcase(os.path.realpath(path))

    def _prune_output_locks(self):
        current = self._output_lock_key(self.s.output_folder)
        keep = {current}
        if self._active_output_key:
            keep.add(self._active_output_key)
        retained = []
        for lock in self._output_locks:
            key = os.path.normcase(os.path.realpath(lock.path))
            if key in keep:
                retained.append(lock)
            else:
                lock.release()
        self._output_locks[:] = retained

    def _finish_output_use(self):
        with self.settings_lock:
            self._active_output_key = None
            self._prune_output_locks()

    def _archive_input(self, source, target_folder, job, label):
        try:
            archived = move_unique(source, target_folder)
            remove_archive_marker(source)
            self._cleanup_manual_folder(source)
            if label == "pasta de concluídos":
                try:
                    os.utime(archived)     # "Concluídos" ordena pela hora em que terminou, não pela da arte
                except OSError:
                    pass
            with self.lock:
                was_pending = self.archive_pending.pop(source, None) is not None
                if job is not None:
                    job["archive_pending"] = False
                    if was_pending:
                        job["error"] = (job.get("error", "") + " Arquivamento recuperado.").strip()[:500]
            if label == "pasta de erros":
                self._remember_retry(job, archived)       # também quando o arquivamento foi adiado
            return archived
        except Exception as primary_error:
            hot = os.path.normcase(os.path.realpath(self.s.hot_folder))
            recovery = None
            # Erros vão para pastas próprias: só elas aparecem em "Pasta de erros", nunca um RIP que deu certo.
            folders = self.ERROR_RECOVERY_FOLDERS if label == "pasta de erros" else self.RECOVERY_FOLDERS
            for suffix in folders:
                candidate = os.path.join(self.home, suffix)
                if os.path.normcase(os.path.realpath(candidate)) != hot:
                    recovery = candidate
                    break
            fallback_error = None
            if recovery:
                try:
                    archived = move_unique(source, recovery)
                    remove_archive_marker(source)
                    self._cleanup_manual_folder(source)
                    warning = f"Falha ao arquivar em {label}; entrada preservada em {os.path.basename(recovery)}."
                    with self.lock:
                        was_pending = self.archive_pending.pop(source, None) is not None
                        if job is not None:
                            job["archive_pending"] = False
                            if not was_pending:
                                job["error"] = (job.get("error", "") + " " + warning).strip()[:500]
                    self.log(warning)
                    if label == "pasta de erros":
                        self._remember_retry(job, archived)   # destino real: a pasta de recuperação
                    return archived
                except Exception as exc:
                    fallback_error = exc
            warning = (f"Entrada pendente em processamento: falha ao arquivar em {label} "
                       f"({type(primary_error).__name__}) e no fallback "
                       f"({type(fallback_error).__name__ if fallback_error else 'indisponivel'}).")
            with self.lock:
                pending = self.archive_pending.get(source)
                attempt = pending[4] + 1 if pending else 0
                delay = min(60, 2 ** attempt)
                self.archive_pending[source] = (target_folder, job, label,
                                                time.monotonic() + delay, attempt)
                if job is not None:
                    job["archive_pending"] = True
                    if not pending:
                        job["error"] = (job.get("error", "") + " " + warning).strip()[:500]
            self.log(warning)
            return None

    def _retry_archive_pending(self):
        now = time.monotonic()
        with self.lock:
            due = [(path, data) for path, data in self.archive_pending.items() if data[3] <= now]
        for path, (folder, job, label, _next_try, _attempt) in due:
            if not os.path.lexists(path):
                with self.lock:
                    # Não sobrescreva um registro mais novo capturado após `due`.
                    current = self.archive_pending.get(path)
                    if current == (folder, job, label, _next_try, _attempt):
                        self.archive_pending.pop(path, None)
                        if job is not None:
                            job["archive_pending"] = False
                            job["error"] = (job.get("error", "") +
                                            " Entrada pendente de arquivamento não encontrada.").strip()[:500]
                continue
            self._archive_input(path, folder, job, label)

    def _flush_outbox_in_background(self, settings):
        threading.Thread(target=integrations.outbox_flush, args=(settings, self.home, self.log),
                         kwargs={"offline_check": lambda: self.s.offline_mode}, daemon=True).start()

    def _recover_marked_source(self, source, settings):
        # A estabilidade e o snapshot do watcher podem anteceder um enqueue.
        # Reconsulte a fila viva antes de tocar no journal de um job ativo/pausado.
        with self.lock:
            if _source_key(source) in self.queued_sources:
                return True
        marker = read_archive_marker(source)
        if marker is None:
            if os.path.lexists(source + ".autorip.json"):
                with self.lock:
                    first_warning = source not in self.invalid_journal_alerts
                    if first_warning:
                        if len(self.invalid_journal_alerts) >= 256:
                            self.invalid_journal_alerts.clear()
                        self.invalid_journal_alerts.add(source)
                if first_warning:
                    self.log("ATENCAO: journal inválido em " + os.path.basename(source)
                             + "; arte preservada para revisão manual, sem repetir RIP.")
                return True
            with self.lock:
                self.invalid_journal_alerts.discard(source)
            return False
        with self.lock:
            self.invalid_journal_alerts.discard(source)
        if not source_signature_matches(source, marker):
            self.log(f"Aviso: journal sem identidade correspondente; preservando {os.path.basename(source)} em erros.")
            self._archive_input(source, settings.error_folder, None, "pasta de erros")
            return True
        if never_published(marker) or still_unpublished(marker, settings.printed_folder):
            remove_archive_marker(source)
            return False
        output = marked_output(marker)
        if marker["phase"] == "processing" and not output:
            self.log(f"ATENÇÃO: o computador desligou bem na hora de salvar o PRT de {os.path.basename(source)}, e ele não está "
                     "na pasta de saída. Para não imprimir em dobro, a arte vai para a pasta de erros: se ela ainda não "
                     "foi impressa, use “Voltar para a fila”.")
        if marker["phase"] == "success" and not output:
            # Uma fase success sem o PRT do hash exato não é prova suficiente para concluir o job.
            self.log(f"Aviso: PRT do journal não confere ou não foi encontrado; entrada {os.path.basename(source)} vai para erros para revisão.")
        if reconcile(marker, output):
            try: write_archive_marker(source, marker)
            except OSError: pass
        phase = marker["phase"]
        if phase == "success":
            info = marker.get("info")
            if output and isinstance(info, dict) and not marker.get("metadata_written"):
                try:
                    try:
                        recovered_note = _clean_note(marker.get("note", ""))
                    except ValueError:
                        recovered_note = ""
                    self._write_output_metadata(output, info, recovered_note, _marker_operator(marker), True)
                    marker["metadata_written"] = True
                    write_archive_marker(source, marker)
                except Exception as metadata_error:
                    self.log(f"Recuperação aguardando metadados auxiliares ({type(metadata_error).__name__}).")
                    return True
            services = integrations.enabled_services(settings)
            if not marker.get("outbox_handled"):
                if services and isinstance(info, dict) and marker.get("job_id"):
                    try:
                        job = {"id": marker["job_id"], "name": marker.get("name", os.path.basename(source)),
                               "out": output or os.path.join(marker.get("output_dir", ""), marker.get("output", ""))}
                        if isinstance(marker.get("repeated_of"), str) and marker["repeated_of"]:
                            job["repeated_of"] = safe_filename(marker["repeated_of"])
                        if isinstance(marker.get("note"), str) and marker["note"]:
                            try:
                                job["note"] = _clean_note(marker["note"])
                            except ValueError:
                                pass
                        if _marker_operator(marker):
                            job["operator"] = _marker_operator(marker)
                        integrations.outbox_add(self.home, job, info, services=services)
                    except Exception as outbox_error:
                        self.log(f"Recuperação aguardando registro na outbox ({type(outbox_error).__name__}).")
                        return True
                marker["outbox_handled"] = True
                try: write_archive_marker(source, marker)
                except OSError as marker_error:
                    self.log(f"Recuperação aguardando gravação do journal ({type(marker_error).__name__}).")
                    return True
                if services and not settings.offline_mode:
                    self._flush_outbox_in_background(settings)
            target, label = settings.done_folder, "pasta de concluídos"
        else:
            target, label = settings.error_folder, "pasta de erros"
        self.log(f"Recuperando entrada sem repetir o RIP: {os.path.basename(source)}")
        self._archive_input(source, target, None, label)
        return True

    def _cleanup_manual_folder(self, source):
        inbox = os.path.realpath(self.inbox)
        parent = os.path.realpath(os.path.dirname(source))
        try:
            inside = parent != inbox and os.path.commonpath((inbox, parent)) == inbox
        except ValueError:
            return
        if not inside:
            return
        # Windows pode manter o arquivo recém-movido aberto por alguns milissegundos
        # devido ao antivírus/indexador. Nunca removemos conteúdo: somente tentamos
        # rmdir em uma pasta vazia e limpeza do sidecar conhecido, com retry.
        for attempt in range(10):
            try:
                if not os.path.lexists(source):
                    try: os.remove(source + ".request.json")
                    except FileNotFoundError: pass
                os.rmdir(parent)
                return
            except FileNotFoundError:
                return
            except OSError:
                if attempt < 9:
                    time.sleep(0.05)

    def _keep_in_hot_folder(self, path, name):
        """Guarda a arte enviada na pasta de entrada, sem RIP, para montar uma folha depois."""
        with self.settings_lock:
            if self.s.auto_mode:
                raise ValueError("Desligue o modo automático para guardar artes: com ele ligado, elas vão direto para o RIP.")
            folder = os.path.realpath(self.s.hot_folder)
        kept = os.path.basename(move_unique(path, folder))
        self.log(f"Arte guardada na pasta de entrada: {kept}")
        return {"kept": kept}

    def receive_upload(self, handler, name, width_value, note_value="", keep=False, clear=False):
        width = _parse_width_cm(width_value)
        note = _clean_note(note_value)
        raw_length = handler.headers.get("Content-Length", "0")
        if not _is_ascii_decimal(raw_length):
            raise ValueError("Content-Length inválido.")
        length = int(raw_length)
        if length <= 0:
            raise ValueError("O arquivo enviado está vazio.")
        # Recepção continua serializada para verificar disco entre envios; o
        # observador só compartilha o lock curto de publicação, não o de rede.
        with self._reserve_admission() as reservation, self.upload_receive_lock:
            if shutil.disk_usage(self.inbox).free < length + MIN_FREE_DISK_BYTES:
                raise InsufficientStorageError("Espaço livre insuficiente; mantenha ao menos 128 MB de reserva para o RIP.")
            folder = os.path.join(self.inbox, secrets.token_hex(12))
            os.makedirs(folder, mode=0o700, exist_ok=False)
            if clear:
                name = os.path.splitext(name)[0] + ".png"
            path = os.path.join(folder, safe_filename(name))
            temporary = os.path.join(folder, ".upload.part")
            request_path = path + ".request.json"
            try:
                handler._save_request_body(temporary, MAX_UPLOAD_BYTES)
                try:
                    with Image.open(temporary) as image:
                        image.verify()
                except (OSError, SyntaxError) as exc:
                    message = operator_image_error(exc)
                    if message is None:
                        raise
                    raise ValueError(message) from exc   # o painel já mostra o nome do arquivo
                if clear:
                    cleared = os.path.join(folder, ".fundo.part")
                    try:
                        with self.art_lock, open(cleared, "wb") as target:
                            art_tools.save(temporary, target, art_tools.options({"background": True}))
                            target.flush()
                            os.fsync(target.fileno())
                        patiently(os.replace, cleared, temporary)
                    finally:
                        with contextlib.suppress(OSError):
                            patiently(os.remove, cleared)
                if keep:
                    patiently(os.replace, temporary, path)
                    kept = self._keep_in_hot_folder(path, name)
                    with contextlib.suppress(OSError):
                        os.rmdir(folder)
                    return kept
                # Persista a medida ANTES de tornar a imagem visível à recuperação.
                request = {"version": 1, "width_cm": width, "sha256": file_sha256(temporary)}
                if note:
                    request["note"] = note          # a recuperação após reinício mantém a observação
                write_json_atomic(request_path, request)
                with self.upload_lock:
                    try:
                        patiently(os.replace, temporary, path)
                        return self.enqueue(path, width, move_to_done=True, _reservation=reservation, note=note)
                    except BaseException:
                        # Não libere para recuperação uma imagem cujo pedido
                        # falhou; o sidecar e o restante são limpos abaixo.
                        try: os.remove(path)
                        except OSError: pass
                        raise
            except BaseException:
                for candidate in (temporary, path, request_path):
                    try: os.remove(candidate)
                    except OSError: pass
                try: os.rmdir(folder)
                except OSError: pass
                raise

    def _enqueue_manual_recovery(self, path):
        request_path = path + ".request.json"
        width = None  # Compatibilidade com uploads anteriores sem sidecar.
        note = ""
        if os.path.lexists(request_path):
            try:
                if os.path.islink(request_path) or os.path.getsize(request_path) > 8192:
                    raise ValueError("sidecar inválido")
                with open(request_path, encoding="utf-8") as source:
                    request = json.load(source)
                if not isinstance(request, dict) or request.get("version") != 1:
                    raise ValueError("versão inválida")
                width = request["width_cm"]
                if width is not None and (isinstance(width, bool) or not isinstance(width, (int, float))
                                          or not math.isfinite(width) or not 0 < width <= 300):
                    raise ValueError("largura inválida")
                if request.get("sha256") != file_sha256(path):
                    raise ValueError("identidade da imagem não confere")
                note = _clean_note(request.get("note", ""))
            except (OSError, ValueError, KeyError, TypeError):
                with self.lock:
                    first_warning = request_path not in self.invalid_journal_alerts
                    if len(self.invalid_journal_alerts) >= 256:
                        self.invalid_journal_alerts.clear()
                    self.invalid_journal_alerts.add(request_path)
                if first_warning:
                    self.log("ATENCAO: parametros de upload inválidos; arte preservada para revisão: "
                             + os.path.basename(path))
                return None
        return self.enqueue(path, width, move_to_done=True, _recovery=True, note=note)

    def list_hot_files(self):
        with self.settings_lock:
            folder = os.path.realpath(self.s.hot_folder)
        # Coordene somente estas consultas: cada pedido faz uma varredura nova.
        with self._hot_listing_lock:
            return self._scan_hot_files(folder)

    RECOVERY_FOLDERS = ("archive_recovery", "archive_recovery_1", "archive_recovery_2")
    ERROR_RECOVERY_FOLDERS = tuple(name + "_erros" for name in RECOVERY_FOLDERS)

    def _error_folders(self):
        """Pasta de erros e as pastas de recuperação (usadas quando o arquivamento normal falha)."""
        with self.settings_lock:
            folders = [("erros", os.path.realpath(self.s.error_folder))]
        folders += [("recuperacao:" + name, os.path.realpath(os.path.join(self.home, name)))
                    for name in self.ERROR_RECOVERY_FOLDERS]
        return folders

    @staticmethod
    def _named_file(folder, name, missing):
        """Caminho de um arquivo direto da pasta pelo nome real; recusa caminhos, ocultos e links."""
        if (not isinstance(name, str) or not name or len(name) > 255 or name != os.path.basename(name)
                or any(ch in name for ch in "/\\\0") or name.startswith(".") or not name.lower().endswith(EXTS)):
            raise FileNotFoundError(missing)
        path = os.path.join(folder, name)
        if os.path.islink(path) or not os.path.isfile(path):
            raise FileNotFoundError(missing)
        return path

    def list_error_files(self):
        """Artes na pasta de erros (falharam ou foram canceladas), para voltar à fila."""
        files = []
        hot = os.path.normcase(os.path.realpath(self.s.hot_folder))
        with self._hot_listing_lock:
            for where, folder in self._error_folders():
                if where != "erros" and (os.path.normcase(folder) == hot or not os.path.isdir(folder)):
                    continue
                for item in self._scan_hot_files(folder, with_file=True):
                    item["where"] = where
                    files.append(item)
        return files

    def enqueue_error_file(self, name, width_value="", where="erros"):
        """Move uma arte da pasta de erros de volta à fila (sobrevive a reinício, ao contrário do ↻)."""
        width = _parse_width_cm(width_value)
        folders = dict(self._error_folders())
        missing = "Arquivo não encontrado na pasta de erros."
        if where not in folders:
            raise FileNotFoundError(missing)
        if where != "erros" and (os.path.normcase(folders[where])
                                 == os.path.normcase(os.path.realpath(self.s.hot_folder))):
            raise FileNotFoundError(missing)
        source = self._named_file(folders[where], name, missing)
        with self.settings_lock:
            processing = os.path.join(os.path.realpath(self.s.hot_folder), ".autorip_processing")
        job = self._enqueue_hot_source(source, processing, width)
        self.log(f"Pasta de erros: {safe_filename(name)} voltou para a fila")
        return job

    def list_done_files(self, limit=MAX_DONE_LISTING, query=""):
        """Artes já processadas (pasta de concluídos), mais recentes primeiro, para refazer em outro tamanho."""
        with self.settings_lock:
            folder = os.path.realpath(self.s.done_folder)
        with self._hot_listing_lock:
            files = self._scan_hot_files(folder, with_file=True)
        words = _search_words(query)
        if words:
            files = [item for item in files if _matches(words, item.get("file") or item["name"])]
        files.sort(key=lambda item: item["mtime"], reverse=True)
        return files[:limit]

    def redo_done_file(self, name, width_value=""):
        """Copia uma arte dos concluídos para a fila (o arquivo arquivado fica onde está)."""
        width = _parse_width_cm(width_value)
        with self.settings_lock:
            folder = os.path.realpath(self.s.done_folder)
        source = self._named_file(folder, name, "Arquivo não encontrado na pasta de concluídos.")
        safe_name = safe_filename(name)
        with self.settings_lock:
            hot_folder = self.s.hot_folder
        needed = os.path.getsize(source)
        if shutil.disk_usage(hot_folder).free < needed + REDO_RESERVE_BYTES:
            raise InsufficientStorageError(
                f"Falta espaço para copiar {safe_name} de volta à fila ({needed / 1024 ** 2:.0f} MB). "
                "Libere espaço no disco da pasta de entrada.")
        with self._reserve_admission() as reservation:
            os.makedirs(self.processing_folder, exist_ok=True)
            # Cópia oculta (.part, ignorada pela varredura) e publicação sem sobrescrever.
            fd, staging = tempfile.mkstemp(prefix=".redo.", suffix=".part", dir=self.processing_folder)
            try:
                with os.fdopen(fd, "wb") as target, open(source, "rb") as origin:
                    shutil.copyfileobj(origin, target, 1024 * 1024)
                    target.flush()
                    os.fsync(target.fileno())
                final = publish_unique_file(staging, os.path.join(self.processing_folder, safe_name))
            finally:
                try:
                    patiently(os.remove, staging)
                except OSError:
                    pass
            try:
                self._keep_request(final, width)
                job = self.enqueue(final, width, move_to_done=True, _reservation=reservation)
            except BaseException:
                try:
                    os.remove(final)
                except OSError:
                    pass
                raise
        self.log(f"Refazer: {safe_name} voltou para a fila" + (f" com {width:g} cm" if width else ""))
        return job

    @staticmethod
    def _scan_hot_files(folder, with_file=False):
        result = []
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    name = entry.name
                    if name.startswith(".") or not name.lower().endswith(EXTS):
                        continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if not stat.S_ISREG(info.st_mode):
                            continue
                        row = {"name": safe_filename(name), "size": info.st_size, "mtime": info.st_mtime}
                        if with_file:
                            row["file"] = name      # nome real (em POSIX pode ter ":" etc.); "name" é o rótulo
                        result.append((name.casefold(), row))
                    except OSError:
                        continue
        except OSError:
            return []
        result.sort(key=lambda item: item[0])
        return [item for _, item in result]

    def plan_layout(self, data):
        """Planeja uma fotografia da hot folder sem mover ou enfileirar as artes."""
        return self._plan_layout(data)[0]

    def compose_layout(self, data):
        """Junta as artes do planejamento numa folha só e põe essa folha na fila de RIP.

        As artes continuam na pasta de entrada, a não ser que o operador peça para
        tirá-las de lá (``archive``): aí vão para os concluídos depois da folha pronta."""
        archive = data.get("archive", False) if isinstance(data, dict) else False
        if type(archive) is not bool:
            raise ValueError("A opção de tirar as artes da pasta precisa ser sim ou não.")
        customer = data.get("note", "") if isinstance(data, dict) else ""
        if not isinstance(customer, str) or len(customer) > 80:
            raise ValueError("Cliente ou pedido pode ter no máximo 80 caracteres.")
        customer = _clean_note(customer)
        if not self._compose_lock.acquire(blocking=False):
            raise ValueError("Já existe uma folha sendo montada. Espere ela entrar na fila.")
        try:
            plan, items, sources = self._plan_layout(data)
            width, height = plan["sheet_width_cm"], plan["sheet_height_cm"]
            dpi = sheet_dpi(items, width, height)
            with self.settings_lock:
                processing = os.path.join(os.path.realpath(self.s.hot_folder), ".autorip_processing")
                done_folder = self.s.done_folder
                reader = Rip(Settings(**asdict(self.s)))      # leitor próprio: o do RIP pode estar em uso
            with self._reserve_admission() as reservation:
                os.makedirs(processing, exist_ok=True)
                pixels = width * height * (dpi / 2.54) ** 2
                if shutil.disk_usage(processing).free < pixels * 4 + REDO_RESERVE_BYTES:
                    raise InsufficientStorageError("Falta espaço no disco da pasta de entrada para montar a folha.")

                def open_art(item):
                    source, signature, box = sources[item.name]
                    if _signature(source) != signature:
                        raise ValueError(f"A arte {item.name} mudou durante a montagem; calcule o encaixe de novo.")
                    image = reader._load_source(source)[0]
                    if box is None or box == (0, 0, *image.size):
                        return image
                    with image:
                        return image.crop(box)

                sheet = compose_sheet(items, width, height, dpi, open_art)
                fd, staging = tempfile.mkstemp(prefix=".folha.", suffix=".part", dir=processing)
                try:
                    with os.fdopen(fd, "wb") as target:
                        save_sheet(sheet, target, dpi)
                        target.flush()
                        os.fsync(target.fileno())
                    sheet.close()
                    final = publish_unique_file(
                        staging, os.path.join(processing, time.strftime("folha-%Y-%m-%d-%H%M.png")))
                finally:
                    with contextlib.suppress(OSError):
                        patiently(os.remove, staging)
                note = f"Folha com {len(items)} peça(s) de {len(sources)} arte(s)"
                note = _clean_note(f"{customer} · {note}" if customer else note)
                self._keep_request(final, width, note)
                job = self.enqueue(final, width, move_to_done=True, _reservation=reservation, note=note)
            left = []
            if archive:
                for name, (source, signature, _) in sources.items():
                    try:
                        if _signature(source) != signature:
                            raise OSError("a arte mudou")
                        move_unique(source, done_folder)
                    except OSError:
                        left.append(name)
            self.log(f"Folha montada: {job['name']}  {width:.1f} x {height:.1f} cm, {len(items)} peça(s), {dpi} dpi")
            return {"name": job["name"], "dpi": dpi, "pieces": len(items), "sheet_height_cm": height, "left": left}
        except MemoryError as exc:
            raise ValueError("Faltou memória para montar a folha. Feche outros programas ou divida em duas folhas.") from exc
        finally:
            self._compose_lock.release()

    def fill_layout(self, data):
        """Quantas vezes o conjunto escolhido cabe num comprimento de rolo (o "metro" que a loja vende)."""
        length = data.get("fill_cm") if isinstance(data, dict) else None
        if isinstance(length, bool) or not isinstance(length, (int, float)) or not 1 <= length <= 3000:
            raise ValueError("Informe até quantos centímetros de rolo encher (de 1 a 3000).")
        plan, packed, _ = self._plan_layout(data)
        if plan["sheet_height_cm"] > length + 1e-6:
            used, asked = (f"{value:.1f}".replace(".", ",") for value in (plan["sheet_height_cm"], length))
            raise ValueError(f"As peças escolhidas já ocupam {used} cm de rolo; não cabem em {asked} cm.")
        # O limite pela área evita calcular folhas que com certeza não cabem.
        area = sum(item.width_cm * item.height_cm for item in packed)
        useful = plan["sheet_width_cm"] * length
        low, high = 1, max(1, min(MAX_SHEET_PIECES // len(packed), int(useful / area)))

        def height(times):
            items = [dict(item, quantity=item.get("quantity", 1) * times) for item in data["items"]]
            return self._plan_layout(dict(data, items=items))[0]["sheet_height_cm"]

        while low < high:
            middle = (low + high + 1) // 2
            if height(middle) <= length + 1e-6:
                low = middle
            else:
                high = middle - 1
        return {"times": low, "limit": low == MAX_SHEET_PIECES // len(packed)}

    def bring_hot_subfolder(self, name):
        """Traz para a entrada as artes de uma pasta largada dentro dela, com o nome da pasta na frente."""
        with self.settings_lock:
            folder = os.path.realpath(self.s.hot_folder)
        if not isinstance(name, str) or name not in self.hot_subfolders:
            raise FileNotFoundError("Essa pasta não está mais na entrada; atualize a lista.")
        source = os.path.join(folder, name)
        if os.path.islink(source) or os.path.dirname(os.path.realpath(source)) != folder:
            raise FileNotFoundError("Essa pasta não está mais na entrada; atualize a lista.")
        with os.scandir(source) as entries:
            paths = sorted(entry.path for entry in entries if entry.name.lower().endswith(EXTS)
                           and not entry.name.startswith(".") and entry.is_file(follow_symlinks=False))
        moved = 0
        for path, _ in _stable_files(paths, wait=0.5):       # quem ainda está sendo copiado fica para depois
            try:
                move_unique(path, folder, f"{name[:80]} - {os.path.basename(path)}")
                moved += 1
            except (OSError, ValueError):
                continue
        with contextlib.suppress(OSError):
            os.rmdir(source)                                 # só sai se ficou vazia
        self._unsupported_check_at = 0.0
        self._check_unsupported_files()
        self.log(f"Hot folder: {moved} arte(s) trazidas da pasta {name}")
        return {"moved": moved, "left": len(paths) - moved}

    def enqueue_proof(self):
        """Arte de prova de 10 × 10 cm, para conferir a impressora em material barato."""
        with self.settings_lock:
            processing = os.path.join(os.path.realpath(self.s.hot_folder), ".autorip_processing")
            mirrored = self.s.mirror
        note = "Prova da impressora: confira tamanho, lado, cor e branco"
        with self._reserve_admission() as reservation:
            os.makedirs(processing, exist_ok=True)
            fd, staging = tempfile.mkstemp(prefix=".prova.", suffix=".part", dir=processing)
            try:
                with os.fdopen(fd, "wb") as target:
                    proof_art.save(target, mirrored)
                final = publish_unique_file(staging, os.path.join(processing, "arte-de-prova.png"))
            finally:
                with contextlib.suppress(OSError):
                    patiently(os.remove, staging)
            self._keep_request(final, None, note)
            return self.enqueue(final, None, move_to_done=True, _reservation=reservation, note=note)

    def _plan_layout(self, data):
        if not isinstance(data, dict):
            raise ValueError("Informe as opções e as artes da folha.")
        width = data.get("sheet_width_cm", 58)
        margin = data.get("margin_cm", .2)
        gap = data.get("gap_cm", .2)
        rotate = data.get("allow_rotation", False)
        # Valide a geometria antes de consultar arquivos.
        nest_layout([], width, margin, gap, rotate)
        width, margin, gap = map(float, (width, margin, gap))
        trim = data.get("trim", False)
        if type(trim) is not bool:
            raise ValueError("A opção de descontar as bordas vazias precisa ser sim ou não.")
        requested = data.get("items")
        if not isinstance(requested, list) or not 1 <= len(requested) <= MAX_SHEET_PIECES:
            raise ValueError(f"Selecione de 1 a {MAX_SHEET_PIECES} peças por planejamento.")
        checked, total = [], 0
        for item in requested:
            if not isinstance(item, dict):
                raise ValueError("Cada arte precisa informar nome, largura e quantidade.")
            name, quantity = item.get("name"), item.get("quantity", 1)
            if (not isinstance(name, str) or not name or len(name) > 255
                    or safe_filename(name) != name or name.startswith(".")
                    or not name.lower().endswith(EXTS)):
                raise ValueError("Selecione um arquivo de imagem da hot folder.")
            if type(quantity) is not int or quantity < 1 or total + quantity > MAX_SHEET_PIECES:
                raise ValueError(f"O planejamento permite até {MAX_SHEET_PIECES} peças, contando as cópias.")
            total += quantity
            checked.append((name, _parse_width_cm(item.get("width_cm")), quantity))
        with self.settings_lock:
            folder = os.path.realpath(self.s.hot_folder)
        items, sources = [], {}
        for index, (name, requested_width, quantity) in enumerate(checked):
            source = os.path.join(folder, name)
            if (os.path.commonpath((folder, os.path.realpath(source))) != folder
                    or os.path.islink(source) or _signature(source) is None):
                raise FileNotFoundError("Uma arte não está mais na hot folder; atualize a lista.")
            before = _signature(source)
            try:
                info = inspect_image(source)
            except FileNotFoundError:
                raise FileNotFoundError("Uma arte saiu da hot folder; atualize a lista.") from None
            except (OSError, ValueError) as exc:
                raise ValueError(f"Não foi possível ler as dimensões de {name}.") from exc
            if before != _signature(source):
                raise ValueError("Uma arte mudou durante a leitura; tente novamente.")
            size_px, size_cm, box = (info.width_px, info.height_px), (info.width_cm, info.height_cm), None
            if trim and info.has_alpha:
                left, top, right, bottom = box = self._content_box(source, before, name)
                size_cm = (size_cm[0] * (right - left) / size_px[0], size_cm[1] * (bottom - top) / size_px[1])
                size_px = (right - left, bottom - top)
            sources[name] = (source, before, box)
            w = requested_width if requested_width is not None else min(size_cm[0], width - 2 * margin)
            h = w * size_cm[1] / size_cm[0]
            for copy in range(quantity):
                items.append(LayoutItem(f"{index}:{copy}", name, "", *size_px, w, h))
        packed = nest_layout(items, width, margin, gap, rotate)
        plan = {"items": [item.as_dict() for item in packed], "sheet_width_cm": width,
                "sheet_height_cm": sheet_height(packed, margin, gap),
                "margin_cm": margin, "gap_cm": gap,
                "utilization": utilization(packed, width, margin, gap),
                "svg": layout_to_svg(packed, width, margin, gap)}
        # A janela do programa não guarda nada entre aberturas: a última folha fica no disco,
        # e o próximo planejamento (também no celular) já começa com o mesmo filme.
        sheet = {"sheet_width_cm": width, "margin_cm": margin, "gap_cm": gap, "allow_rotation": rotate, "trim": trim}
        if sheet != self.last_sheet():
            with contextlib.suppress(OSError):
                write_json_atomic(os.path.join(self.home, LAST_SHEET_FILE), sheet)
        return plan, packed, sources

    def _content_box(self, path, signature, name):
        """Área com desenho da arte; guarda o resultado, porque encher a folha recalcula várias vezes."""
        boxes = self.__dict__.setdefault("_content_boxes", {})
        key = (path, signature)
        if key not in boxes:
            try:
                box = content_box(path)
            except (OSError, ValueError, MemoryError) as exc:
                raise ValueError(f"Não foi possível ler {name}.") from exc
            if box is None:
                raise ValueError(f"{name} está vazia: não há nada para imprimir nela.")
            while len(boxes) >= 512:
                boxes.pop(next(iter(boxes)), None)
            boxes[key] = box
        return boxes[key]

    def last_sheet(self):
        """Medidas da última folha calculada, ou ``{}`` na primeira vez ou com o arquivo estragado."""
        try:
            with open(os.path.join(self.home, LAST_SHEET_FILE), encoding="utf-8") as source:
                sheet = json.loads(source.read(4096))
            values = [sheet[key] for key in ("sheet_width_cm", "margin_cm", "gap_cm")]
            if (all(type(value) in (int, float) and 0 <= value <= 58 for value in values) and values[0] > 0
                    and type(sheet["allow_rotation"]) is bool):
                return {**{key: sheet[key] for key in ("sheet_width_cm", "margin_cm", "gap_cm", "allow_rotation")},
                        "trim": sheet.get("trim", True) is True}
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return {}

    def enqueue_hot_file(self, name, width_value=""):
        width = _parse_width_cm(width_value)
        safe_name = safe_filename(name)
        with self.settings_lock:
            folder = os.path.realpath(self.s.hot_folder)
            processing = os.path.join(folder, ".autorip_processing")
        source = os.path.join(folder, safe_name)
        return self._enqueue_hot_source(source, processing, width)

    def _enqueue_hot_source(self, source, processing, width=None):
        if not os.path.isfile(source) or os.path.islink(source):
            raise FileNotFoundError("Arquivo não encontrado na hot folder.")
        with self._reserve_admission() as reservation:
            note = self.hot_notes.take(source)
            claimed = move_unique(source, processing, os.path.basename(source))
            self._keep_request(claimed, width, note)
            return self.enqueue(claimed, width, move_to_done=True, _reservation=reservation, note=note)

    def _keep_request(self, path, width, note=""):
        """Guarda ao lado da arte a largura e a observação do pedido.

        Sem isso, uma queda de energia deixava a arte presa na pasta interna no modo manual,
        ou a refazia no tamanho do arquivo em vez do tamanho pedido."""
        info = os.stat(path, follow_symlinks=False)
        request = {"version": 1, "width_cm": width, "size": info.st_size, "mtime_ns": info.st_mtime_ns}
        if note:
            request["note"] = note
        try:
            write_json_atomic(path + REQUEST_SUFFIX, request)
        except OSError as exc:
            self.log(f"Aviso: o pedido de {os.path.basename(path)} não foi gravado para recuperação ({type(exc).__name__}).")

    @staticmethod
    def _read_request(path):
        """(largura, observação) do pedido guardado, ou ``None`` se não há ou é de outro arquivo."""
        try:
            info = os.stat(path, follow_symlinks=False)
            with open(path + REQUEST_SUFFIX, encoding="utf-8") as source:
                request = json.loads(source.read(8192))
            if (request["version"], request["size"], request["mtime_ns"]) != (1, info.st_size, info.st_mtime_ns):
                return None
            return _parse_width_cm(request["width_cm"]), _clean_note(request.get("note", ""))
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _enqueue_batch(self, sources, enqueue_one):
        """Põe várias artes na fila; para na fila cheia e conta o que ficou para trás."""
        added, left = 0, 0
        for index, source in enumerate(sources):
            try:
                enqueue_one(source)
                added += 1
            except QueueFullError:
                left += len(sources) - index
                break
            except (OSError, ValueError):
                left += 1                         # sumiu ou está aberta em outro programa
        return {"added": added, "left": left}

    def enqueue_all_hot(self, width_value=""):
        """RIP de todas as artes da pasta de entrada, na ordem da lista, com a mesma largura."""
        width = _parse_width_cm(width_value)
        with self.settings_lock:
            folder = os.path.realpath(self.s.hot_folder)
        processing = os.path.join(folder, ".autorip_processing")
        paths = [os.path.join(folder, item["file"]) for item in self._scan_hot_files(folder, with_file=True)]
        stable = [path for path, _ in _stable_files(paths, wait=0.5)]
        result = self._enqueue_batch(stable, lambda path: self._enqueue_hot_source(path, processing, width))
        result["left"] += len(paths) - len(stable)      # ainda sendo copiadas para a pasta
        self.log(f"Pasta de entrada: {result['added']} arte(s) na fila" + (f" com {width:g} cm" if width else ""))
        return result

    def enqueue_all_errors(self, width_value=""):
        """Devolve à fila todas as artes da pasta de erros (queda de energia, disco cheio, pasta fora do ar)."""
        _parse_width_cm(width_value)                    # largura errada é do pedido, não de cada arte
        items = self.list_error_files()
        return self._enqueue_batch(items, lambda item: self.enqueue_error_file(item["file"], width_value, item["where"]))

    def clear_finished(self):
        """Tira da lista os trabalhos terminados; nenhum arquivo é apagado."""
        with self.lock:
            gone = [job for job in self.jobs if job.get("id") not in self.job_controls
                    and job.get("status") in ("pronto", "erro", "cancelado")]
            ids = {job["id"] for job in gone}
            self.jobs[:] = [job for job in self.jobs if job["id"] not in ids]
            for job_id in ids:
                self.__dict__.get("_retry_sources", {}).pop(job_id, None)
        return {"removed": len(gone)}

    def _queue_used(self):
        """Com self.lock adquirido: inclui entradas ainda não publicadas na fila."""
        return len(self.queued_sources) + len(self._admission_reservations)

    def _has_capacity(self):
        with self.lock:
            return self._queue_used() < MAX_PENDING_JOBS

    @contextmanager
    def _reserve_admission(self):
        reservation = object()
        with self.lock:
            if self._queue_used() >= MAX_PENDING_JOBS:
                raise QueueFullError("Fila cheia: aguarde um trabalho terminar antes de enviar mais artes.")
            self._admission_reservations.add(reservation)
        try:
            yield reservation
        finally:
            with self.lock:
                self._admission_reservations.discard(reservation)

    def _retained_jobs(self, history_limit):
        """Com self.lock adquirido: mantém ativos e os últimos N finalizados."""
        kept = []
        finished = 0
        for job in reversed(self.jobs):
            if job.get("id") not in self.job_controls:
                if finished >= history_limit:
                    continue
                finished += 1
            kept.append(job)
        return kept[::-1]

    def _schedule_job(self, control):
        """Com self.lock adquirido: no máximo uma referência pendente por job."""
        if not control["queued"]:
            control["queued"] = True
            self.q.put(control["item"])

    def enqueue(self, path, width_cm=None, move_to_done=True, *, _reservation=None, _recovery=False, note=""):
        if width_cm is not None and (isinstance(width_cm, bool) or not isinstance(width_cm, (int, float)) or not math.isfinite(width_cm) or width_cm <= 0 or width_cm > 300):
            raise ValueError("A largura precisa estar entre 0 e 300 cm.")
        note = _clean_note(note)
        job = dict(id=secrets.token_hex(8), name=safe_filename(os.path.basename(path)), status="fila", progress=0.0, out="", error="")
        operator = self.accounts.current() if getattr(self, "accounts", None) is not None else None
        if operator:
            job["operator"] = operator  # vai para o índice impresso nas margens
        if note:
            job["note"] = note          # antes de publicar: o worker grava a observação no marcador
        control = {"pause": threading.Event(), "cancel": threading.Event(), "queued": False,
                   "item": (job, path, width_cm, move_to_done)}
        source_key = _source_key(path)
        art_key = _art_key(path, width_cm)
        with self.settings_lock:
            hold = self.s.hold_new_jobs
        if hold:
            control["pause"].set()
            job.update(status="pausado", held=True, error="Aguardando liberação: clique em ▶ Liberar.")
        with self.lock:
            if source_key in self.queued_sources:
                return self.source_jobs[source_key]
            if _reservation is not None:
                if _reservation not in self._admission_reservations:
                    raise RuntimeError("Reserva de admissão indisponível.")
                self._admission_reservations.remove(_reservation)
            elif self._queue_used() >= MAX_PENDING_JOBS:
                raise QueueFullError("Fila cheia: aguarde um trabalho terminar antes de enviar mais artes.")
            art_snapshot = self._note_repeated_art(job, art_key, time.time(), source_key, recovery=_recovery)
            self.queued_sources.add(source_key)
            self.source_jobs[source_key] = job
            self.job_controls[job["id"]] = control
            self.jobs.append(job)
            self.jobs[:] = self._retained_jobs(MAX_JOB_HISTORY)
            if hold:
                self.log(f"Fila: {job['name']} aguardando liberação")
            else:
                self._schedule_job(control)
        self._save_recent_art(art_snapshot)
        return job

    def _note_repeated_art(self, job, art_key, now, source_key=None, recovery=False):
        """Com self.lock: avisa (sem bloquear) se a mesma arte e largura entrou nas últimas 24 h.

        Só a recuperação do mesmo arquivo (erro ou reinício no meio do trabalho) não conta; reenviar
        o mesmo arquivo pela hot folder conta. Devolve um retrato para gravar fora do lock."""
        if art_key is None:
            return None
        recent = self.__dict__.setdefault("_recent_art", {})
        for key in [k for k, (_, seen, _) in recent.items() if now - seen > DUPLICATE_WINDOW_SECONDS]:
            del recent[key]
        previous = recent.pop(art_key, None)
        if previous is not None and not (recovery and previous[2] == source_key):
            job["repeated_of"] = previous[0]
            self.log(f"Aviso: {job['name']} é a mesma arte de {previous[0]} enviada há "
                     f"{max(1, round((now - previous[1]) / 60))} min — confira antes de imprimir")
        recent[art_key] = (job["name"], now, source_key)
        while len(recent) > MAX_RECENT_ART:
            del recent[next(iter(recent))]
        self._recent_art_seq = self.__dict__.get("_recent_art_seq", 0) + 1
        return self._recent_art_seq, [[k[0], k[1], *v] for k, v in recent.items()]

    def _save_recent_art(self, snapshot):
        """Grava o histórico de artes (sobrevive a um reinício); falha de disco não para a fila."""
        if snapshot is None or "_recent_art_save_lock" not in self.__dict__:
            return
        seq, items = snapshot
        with self._recent_art_save_lock:
            if seq <= self._recent_art_saved:
                return                              # um retrato mais novo já foi gravado
            try:
                write_json_atomic(os.path.join(self.home, RECENT_ART_FILE), {"version": 1, "items": items})
                self._recent_art_saved = seq
            except (OSError, ValueError, TypeError):
                pass

    def _queue_eta(self, jobs, waiting):
        """Com self.lock: segundos para esvaziar a fila; ignora amostras/ETAs inválidos."""
        if type(waiting) is not int or waiting < 0:
            return None

        def seconds(value):
            if isinstance(value, bool):
                return None
            try:
                value = float(value)
            except (TypeError, ValueError, OverflowError):
                return None
            return value if math.isfinite(value) and value > 0 else None

        samples = [value for sample in (self.__dict__.get("_rip_seconds") or ())
                   if (value := seconds(sample)) is not None]
        if len(samples) < MIN_RIP_TIME_SAMPLES:
            return None
        samples.sort()
        middle = (samples[len(samples) // 2] if len(samples) % 2
                  else samples[len(samples) // 2 - 1] / 2 + samples[len(samples) // 2] / 2)
        try:
            current = math.fsum(
                eta if eta is not None else middle
                for job in jobs if job.get("status") == "processando"
                for eta in (seconds(job.get("eta", middle)),)
            )
            total = math.fsum((current, middle * waiting))
        except OverflowError:
            return None
        return int(round(total)) if math.isfinite(total) and total > 0 else None

    def disk_warning(self, now=None):
        """Aviso no painel antes de um RIP falhar por falta de espaço (cache curto: pasta de rede pode ser lenta)."""
        now = time.monotonic() if now is None else now
        cached = self.__dict__.get("_disk_cache")
        if cached and now - cached[0] < DISK_CHECK_SECONDS:
            return cached[1]
        with self.settings_lock:
            folders = [("saída", self.s.output_folder)]
            if getattr(self.s, "temp_folder", ""):
                folders.append(("temporária", self.s.temp_folder))
        warning = None
        for label, folder in folders:
            try:
                free = shutil.disk_usage(folder).free
            except (OSError, ValueError):
                continue
            if free < LOW_DISK_BYTES and (warning is None or free < warning["free_bytes"]):
                warning = dict(folder=label, free_bytes=free, free_gb=round(free / 1024 ** 3, 1))
        self._disk_cache = (now, warning)
        return warning

    def _release_source(self, path, job=None, finish=None):
        """Libera a arte para um novo pedido; ``finish`` (ex.: status final) entra no mesmo instante.

        Anunciar "pronto"/"erro" antes de liberar deixava uma janela em que um novo
        pedido da mesma arte recebia de volta o trabalho já terminado, e o RIP pedido
        era ignorado sem aviso."""
        source_key = _source_key(path)
        with self.lock:
            if job is not None and finish:
                job.update(finish)
            self.queued_sources.discard(source_key)
            job = self.source_jobs.pop(source_key, None)
            if job:
                self.job_controls.pop(job.get("id"), None)
                # Uma arte pausada antiga pode terminar depois das mais novas.
                # O histórico deve refletir a conclusão, não apenas o enqueue.
                if job in self.jobs:
                    self.jobs.remove(job)
                    self.jobs.append(job)
            self.jobs[:] = self._retained_jobs(MAX_JOB_HISTORY)

    def send_to_printexp(self, job_id, again=None):
        """Experimental: manda o PRT de um trabalho pronto ao receptor TCP do PrintExp.

        Reenviar um trabalho já enviado (ou cujo envio parou depois de passar dados)
        só com ``again`` igual ao horário da última tentativa, o que o operador viu e
        confirmou: o servidor confere, não só o painel, porque outro aparelho ou uma
        tela desatualizada podem não saber de um envio mais recente."""
        with self.settings_lock:
            settings = self.s
            enabled, host, port = settings.printexp_tcp_send, settings.printexp_host, settings.printexp_port
        if not enabled:
            raise ValueError("Ative “Enviar ao PrintExp por TCP (experimental)” em Configurações › Conexão PrintExp.")
        if not host:
            raise ValueError("Informe o IPv4 do PrintExp (127.0.0.1 se estiver neste computador) e a porta.")
        with self.lock:
            job = next((item for item in self.jobs if item.get("id") == job_id), None)
            if job is None or job.get("status") != "pronto":
                raise ValueError("Só trabalhos prontos podem ser enviados.")
            name, path = job.get("name", ""), job.get("out", "")
        if not self.printexp_send_lock.acquire(blocking=False):
            raise RuntimeError("Um envio ao PrintExp já está em andamento; aguarde.")
        try:
            with self.lock:
                previous = job.get("printexp_sent") or job.get("printexp_unconfirmed")
                incomplete = not job.get("printexp_sent")
            if previous and again != previous:
                what = "teve um envio interrompido" if incomplete else "já foi enviado"
                raise AlreadySent(f"{name} {what} ao PrintExp às {previous}. Confira a fila do PrintExp: "
                                  "enviar de novo pode imprimir duas vezes.", previous)
            if previous:
                self.log(f"PrintExp TCP: reenvio confirmado de {name} (anterior às {previous})")
            self.log(f"PrintExp TCP: enviando {name} para {host}:{port}…")
            try:
                result = printexp_tcp.send_file(path, host, port)
            except printexp_tcp.SendError as exc:
                self.log(f"PrintExp TCP: FALHOU {name}: {exc}")
                if exc.sent:                        # a última tentativa é a que o operador precisa conferir
                    with self.lock:
                        job["printexp_unconfirmed"] = time.strftime("%H:%M:%S")
                        job.pop("printexp_sent", None)
                raise ValueError(str(exc)) from exc
            self.log(printexp_tcp.summary(name, result))
            self._report("Enviado ao PrintExp (TCP)", name, os.path.basename(path), seconds=result.get("seconds"))
            with self.lock:
                job["printexp_sent"] = time.strftime("%H:%M:%S")
                job.pop("printexp_unconfirmed", None)
            return result
        finally:
            self.printexp_send_lock.release()

    def control_job(self, job_id, action):
        if action not in ("pause", "resume", "cancel"):
            raise ValueError("Ação de fila inválida.")
        with self.lock:
            job = next((item for item in self.jobs if item.get("id") == job_id), None)
            control = self.job_controls.get(job_id)
            if job is None or control is None:
                raise ValueError("Trabalho não encontrado ou já finalizado.")
            if control["cancel"].is_set():
                if action == "cancel":
                    return dict(job)
                raise ValueError("O cancelamento deste trabalho já foi solicitado.")
            status = job.get("status")
            if action == "pause":
                if status not in ("fila", "processando"):
                    raise ValueError("Somente trabalhos na fila ou em processamento podem ser pausados.")
                control["pause"].set()
                job["status"] = "pausando" if status == "processando" else "pausado"
                self.log(f"Fila: pausa solicitada para {job['name']}")
                return dict(job)
            if action == "resume":
                if status != "pausado":
                    raise ValueError("Somente trabalhos pausados podem ser retomados.")
                control["pause"].clear()
                job["status"] = "fila"
                self._schedule_job(control)
                if job.pop("held", False):
                    job["error"] = ""
                    self.log(f"Fila: {job['name']} liberado")
                else:
                    self.log(f"Fila: retomando {job['name']} desde o inicio seguro")
                return dict(job)
            if status in ("pronto", "erro", "cancelado"):
                raise ValueError("O trabalho já terminou.")
            control["cancel"].set()
            job["status"] = "cancelando"
            # Pausados podem já ter saído de q. Acorde o worker para arquivar
            # a entrada e liberar a capacidade, sem I/O no handler HTTP.
            self._schedule_job(control)
            self.log(f"Fila: cancelamento solicitado para {job['name']}")
            return dict(job)

    def _waiting_items(self):
        """Com self.lock: itens válidos da fila do worker, na ordem de execução."""
        with self.q.mutex:
            pending = list(self.q.queue)
        return [item for item in pending
                if self.job_controls.get(item[0].get("id"), {}).get("item") is item
                and self.job_controls[item[0]["id"]]["queued"]
                and item[0].get("status") == "fila"]

    def set_job_note(self, job_id, note):
        """Observação livre (cliente, pedido) em qualquer trabalho do painel; vazio apaga."""
        clean = _clean_note(note)
        with self.lock:
            job = next((item for item in self.jobs if item.get("id") == job_id), None)
            if job is None:
                raise KeyError("Trabalho não encontrado.")
            if job.get("status") in ("pronto", "erro", "cancelado") or job.get("out"):
                # Relatório e integrações já foram gravados: mudar só o cartão os deixaria divergentes.
                # ``out`` existe desde a publicação do PRT, um pouco antes de o status virar "pronto".
                raise ValueError("A observação só pode mudar antes de o trabalho terminar.")
            if clean:
                job["note"] = clean
            else:
                job.pop("note", None)
            view = dict(job)
            control = self.job_controls.get(job_id)
            source = control["item"][1] if control else None
        if source:
            self._persist_note(source, clean)
        self.log(f"Observação em {job['name']}: {clean}" if clean else f"Observação removida de {job['name']}")
        return view

    def _persist_note(self, source, note):
        """Envio pelo painel: regrava a observação no sidecar de recuperação (sobrevive a reinício)."""
        request_path = source + ".request.json"
        try:
            if os.path.islink(request_path) or not os.path.isfile(request_path) or os.path.getsize(request_path) > 8192:
                return
            with open(request_path, encoding="utf-8") as current:
                request = json.load(current)
            if not isinstance(request, dict) or request.get("version") != 1:
                return
            if note:
                request["note"] = note
            else:
                request.pop("note", None)
            write_json_atomic(request_path, request)
        except (OSError, ValueError) as exc:
            self.log(f"Aviso: observação não gravada para recuperação ({type(exc).__name__}).")

    def move_job(self, job_id, where):
        """Muda a posição de um trabalho que espera na fila (topo, subir, descer).

        Reordena a própria fila do worker; o trabalho em processamento e os
        pausados não se movem. A lista do painel acompanha a nova ordem.
        """
        if where not in ("top", "up", "down"):
            raise ValueError("Posição inválida.")
        with self.lock:
            job = next((item for item in self.jobs if item.get("id") == job_id), None)
            control = self.job_controls.get(job_id)
            if job is None or control is None or job.get("status") != "fila" or not control["queued"]:
                raise ValueError("Só trabalhos aguardando na fila podem mudar de posição.")
            live = self._waiting_items()
            with self.q.mutex:
                pending = self.q.queue
                index = next((i for i, item in enumerate(live) if item[0] is job), None)
                if index is None:
                    # O worker já retirou o item e está começando este trabalho.
                    raise ValueError("Este trabalho já está começando; não dá mais para mudar a posição.")
                target = {"top": 0, "up": max(0, index - 1), "down": min(len(live) - 1, index + 1)}[where]
                if target != index:
                    live.insert(target, live.pop(index))
                    ordered = iter(live)
                    # Mantém itens obsoletos (já descartados pelo worker) onde estão.
                    replaced = [next(ordered) if any(item is other for other in live) else item for item in pending]
                    pending.clear()
                    pending.extend(replaced)
                order = [item[0] for item in live]
            slots = [i for i, item in enumerate(self.jobs) if any(item is other for other in order)]
            for slot, item in zip(slots, order):
                self.jobs[slot] = item
            if target != index:
                self.log(f"Fila: {job['name']} na posição {target + 1} de {len(live)}")
            return dict(job, position=target + 1, waiting=len(live))

    def control_queue(self, action):
        """Para (pausa) ou libera (retoma) de uma vez todos os trabalhos possíveis."""
        if action not in ("pause_all", "resume_all", "release_held"):
            raise ValueError("Ação de fila inválida.")
        wanted = ("fila", "processando") if action == "pause_all" else ("pausado",)
        single = "pause" if action == "pause_all" else "resume"
        changed = 0
        with self.lock:
            for job in list(self.jobs):
                control = self.job_controls.get(job.get("id"))
                if (control is None or control["cancel"].is_set()
                        or job.get("status") not in wanted
                        or (action == "release_held" and not job.get("held"))):
                    continue
                self.control_job(job["id"], single)
                changed += 1
        self.log(f"Fila: {'parada' if single == 'pause' else 'liberada'} ({changed} trabalho(s))")
        return {"action": action, "changed": changed}

    def _watch_printed(self, now=None):
        """Registra no relatório os PRTs que chegam à pasta de impressos por fora
        do painel (agente PrintExp). A primeira leitura só memoriza o que já existe.

        Um nome novo só conta depois de aparecer em duas varreduras sem ter sido
        marcado pelo painel: um "✔ Impresso" no meio da varredura não duplica.
        """
        now = time.monotonic() if now is None else now
        if now < getattr(self, "_printed_next_scan", 0.0):
            return 0
        self._printed_next_scan = now + PRINTED_SCAN_SECONDS
        with self.settings_lock:
            folder = self.s.printed_folder
            output_folder = self.s.output_folder
        try:
            names = {entry.name for entry in os.scandir(folder)
                     if entry.name.lower().endswith(".prt") and entry.is_file(follow_symlinks=False)}
        except OSError:
            return 0
        if getattr(self, "_printed_folder", None) != folder:
            self._printed_folder, self._printed_known, self._printed_pending = folder, names, set()
            return 0
        with self.lock:
            ours = set(self._printed_by_panel)
            self._printed_by_panel &= names              # some quando sai da pasta
        fresh = names - self._printed_known - ours
        confirmed = sorted(self._printed_pending & fresh)
        self._printed_pending = fresh - set(confirmed)
        self._printed_known = (self._printed_known & names) | set(confirmed) | ours
        for name in confirmed:
            self._adopt_orphan_metadata(output_folder, folder, name)
            _stamp_printed(os.path.join(folder, name))
            size_cm = self._printed_size_cm(os.path.join(folder, name))
            self._report("Impresso (agente)", name, name, *size_cm,
                         note=self._read_output_note(os.path.join(folder, name)),
                         film_cm=_prt_length_cm(os.path.join(folder, name)))
        return len(confirmed)

    def _adopt_orphan_metadata(self, output_folder, printed_folder, name):
        """O agente move só o .PRT: leva junto o .meta.json que ficou órfão na saída."""
        orphan = os.path.join(output_folder, name + ".meta.json")
        target = os.path.join(printed_folder, name + ".meta.json")
        with self.print_lock:
            try:
                if (os.path.lexists(os.path.join(output_folder, name)) or os.path.lexists(target)
                        or os.path.islink(orphan) or not os.path.isfile(orphan)):
                    return False
                move_unique(orphan, printed_folder, name + ".meta.json")
                return True
            except OSError:
                return False                        # fica para a limpeza manual; o relatório usa o cabeçalho

    def _printed_size_cm(self, path):
        """Medidas do PRT: o agente move só o .PRT, então sem .meta.json lê o cabeçalho."""
        size_cm = self._read_output_metadata(path)
        if size_cm is not None:
            return size_cm
        try:
            header = read_header(path)
            return (header["n_dots"] / header["dpi_x"] * 2.54, header["n_rows"] / header["dpi_y"] * 2.54)
        except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError):
            return (None, None)

    def printed_storage(self, days, now=None):
        """Quanto espaço os PRTs impressos ocupam, e quanto dele é de antes de ``days`` dias."""
        with self.settings_lock:
            folder = self.s.printed_folder
        limit = (time.time() if now is None else now) - days * 86400
        total = {"count": 0, "bytes": 0, "old_count": 0, "old_bytes": 0, "days": days}
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return total
        for entry in entries:
            if not entry.name.lower().endswith(".prt"):
                continue
            with contextlib.suppress(OSError):
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISREG(info.st_mode):
                    for prefix in ("", "old_") if info.st_mtime < limit else ("",):
                        total[prefix + "count"] += 1
                        total[prefix + "bytes"] += info.st_size
        return total

    def clean_old_printed(self, days):
        """Apaga agora os PRTs impressos há mais de ``days`` dias; a arte original não é tocada."""
        if type(days) is not int or not 1 <= days <= 3650:
            raise ValueError("Informe de quantos dias para trás apagar (de 1 a 3650).")
        before = self.printed_storage(days)
        self._clean_printed(force=True, days=days)
        after = self.printed_storage(days)
        return {"removed": before["count"] - after["count"], "freed": max(0, before["bytes"] - after["bytes"])}

    def remove_hot_file(self, name):
        """Tira uma arte da entrada sem imprimir: vai para os concluídos, de onde pode voltar."""
        if not isinstance(name, str) or not name:
            raise ValueError("Informe o nome do arquivo da hot folder.")
        with self.settings_lock:
            folder, done_folder = os.path.realpath(self.s.hot_folder), self.s.done_folder
        source = os.path.join(folder, safe_filename(name))
        if not source.lower().endswith(EXTS) or not os.path.isfile(source) or os.path.islink(source):
            raise FileNotFoundError("Essa arte não está mais na entrada; atualize a lista.")
        moved = move_unique(source, done_folder)
        self.log(f"Tirada da entrada sem imprimir: {os.path.basename(source)}")
        return {"name": os.path.basename(moved)}

    def _adjustable_art(self, name, where):
        with self.settings_lock:
            folder = {"entrada": self.s.hot_folder, "concluidos": self.s.done_folder}.get(where)
        if folder is None:
            raise ValueError("Pasta desconhecida.")
        return self._named_file(os.path.realpath(folder), name, "Essa arte não está mais na pasta; atualize a lista.")

    def preview_art(self, name, where, chosen=None):
        source = self._adjustable_art(name, where)
        info = os.stat(source)
        key = (source, info.st_size, info.st_mtime_ns)
        with self.art_lock, io.BytesIO() as output:
            # Cada opção marcada pede outra prévia: abrir de novo uma arte grande levaria segundos.
            cached = self.__dict__.get("_art_preview", (None, None))
            pixels = cached[1] if cached[0] == key else art_tools.reduced(source)
            self._art_preview = (key, pixels)
            art_tools.preview(pixels, output, chosen)
            return output.getvalue()

    def adjust_art(self, name, where, chosen):
        """Põe na entrada um PNG novo com os ajustes. A original que estava na entrada vai para os concluídos."""
        source = self._adjustable_art(name, where)
        with self.settings_lock:
            hot_folder, done_folder = os.path.realpath(self.s.hot_folder), self.s.done_folder
        if shutil.disk_usage(hot_folder).free < 4 * os.path.getsize(source) + MIN_FREE_DISK_BYTES:
            raise InsufficientStorageError("Falta espaço no disco da pasta de entrada para guardar a arte ajustada.")
        note = self.hot_notes.take(source) if where == "entrada" else ""
        fd, staging = tempfile.mkstemp(prefix=".ajuste.", suffix=".part", dir=hot_folder)
        try:
            with self.art_lock, os.fdopen(fd, "wb") as target:
                saved = art_tools.save(source, target, chosen)
                target.flush()
                os.fsync(target.fileno())
            final = publish_unique_file(staging, os.path.join(hot_folder, os.path.splitext(name)[0] + " (ajustada).png"))
        except BaseException:
            if note and os.path.isfile(source):
                self.hot_notes.put(source, note)
            raise
        finally:
            with contextlib.suppress(OSError):
                patiently(os.remove, staging)
        if note:
            self.hot_notes.put(final, note)
        if where == "entrada" and os.path.isfile(source):      # o automático pode ter levado a original no meio
            move_unique(source, done_folder)
        self.log(f"Arte ajustada: {os.path.basename(final)}")
        return {"name": os.path.basename(final), "saved": round(saved, 3)}

    def backup_settings(self):
        """Configurações que podem sair deste computador: sem senhas, tokens, contas nem o endereço do webhook."""
        with self.settings_lock:
            values = asdict(self.s)
        return {key: value for key, value in values.items() if key not in SECRET_FIELDS and key not in BACKUP_LEFT_OUT}

    def _weekly_backup(self):
        """Confere de hora em hora; grava uma cópia por semana na pasta escolhida."""
        clock = time.monotonic()
        if clock < self.__dict__.get("_backup_check_at", 0.0):
            return
        self._backup_check_at = clock + BACKUP_CHECK_SECONDS
        with self.settings_lock:
            folder = self.s.backup_folder
        if folder:
            # Em separado: pasta de rede fora do ar demora a responder e não pode segurar a entrada de artes.
            thread = threading.Thread(target=self._save_backup, args=(folder,), name="autorip-backup", daemon=True)
            thread.start()
            return thread

    def _save_backup(self, folder):
        try:
            saved = backup.weekly(folder, self.home, self.backup_settings(), __version__)
        except OSError as exc:
            if not self.__dict__.get("_backup_failed"):              # pen drive fora: avisa uma vez, não toda hora
                self._backup_failed = True
                self.log(f"AVISO: a cópia de segurança não foi feita em {folder} ({operator_os_error(exc)}). Tento de novo sozinho.")
            return
        self._backup_failed = False
        if saved:
            self.log(f"Cópia de segurança da semana: {os.path.basename(saved)}")

    def restore_backup(self, source):
        """Soma a cópia ao que já existe aqui. Pastas que não existem neste computador ficam como estão."""
        summary, settings, brand = backup.restore(self.home, source)
        for key, data in brand.items():
            try:
                settings[key] = self.save_brand_image(key, data)
            except (ValueError, OSError):
                settings.pop(key, None)
        for key in ("brand_logo", "watermark_path"):
            if key not in brand:
                settings.pop(key, None)
        kept = [key for key in (*OPENABLE_FOLDERS, "backup_folder") if settings.get(key) and not os.path.isdir(str(settings[key]))]
        for key in (*kept, *SECRET_FIELDS, *BACKUP_LEFT_OUT):
            settings.pop(key, None)
        if summary["roll"]:
            self.film_roll = FilmRoll(self.home)
        try:
            try:
                self.apply_settings(settings)
            except (ValueError, OSError):
                # Pasta ocupada por outro AutoRIP ou que não serve aqui: vale o resto, com as pastas deste computador.
                kept = [key for key in (*OPENABLE_FOLDERS, "backup_folder") if settings.pop(key, None)]
                if not kept:
                    raise
                self.apply_settings(settings)
            summary["settings"] = True
        except (ValueError, OSError) as exc:
            summary["settings"] = False
            summary["problem"] = str(exc)
        summary["folders_kept"] = bool(kept)
        self.log(f"Cópia de segurança restaurada: {summary['rows']} linha(s) de relatório em {summary['months']} mês(es)")
        return summary

    def save_brand_image(self, key, data):
        """Grava o logo ou a marca d'água como PNG e devolve o caminho."""
        with Image.open(io.BytesIO(data)) as source:
            if source.width * source.height > 16_000_000: raise ValueError("imagem de marca acima de 16 megapixels")
            source.load(); image = source.convert("RGBA")
        folder = os.path.join(self.home, "brand"); os.makedirs(folder, exist_ok=True)
        target = os.path.join(folder, "logo.png" if key == "brand_logo" else "watermark.png")
        fd, temporary = tempfile.mkstemp(prefix=".brand.", suffix=".tmp", dir=folder); os.close(fd)
        try:
            image.save(temporary, format="PNG")
            patiently(os.replace, temporary, target)
        finally:
            try: patiently(os.remove, temporary)
            except OSError: pass
        return target

    def _clean_printed(self, now=None, force=False, days=None):
        """Apaga PRTs impressos antigos (opção, 0 = nunca). Só *.PRT comuns da pasta de impressos,
        pela data da impressão; o .meta.json vai junto. No máximo uma vez por hora."""
        clock = time.monotonic()
        if not force and clock - self.__dict__.get("_printed_cleanup_at", -PRINTED_CLEANUP_SECONDS) < PRINTED_CLEANUP_SECONDS:
            return 0
        self._printed_cleanup_at = clock
        with self.settings_lock:
            days = self.s.printed_retention_days if days is None else days
            folder = self.s.printed_folder
        if not days:
            return 0
        limit = (time.time() if now is None else now) - days * 86400
        removed, freed = 0, 0
        with self.print_lock:                       # não apaga no meio de uma reimpressão
            try:
                entries = list(os.scandir(folder))
            except OSError:
                return 0
            for entry in entries:
                if not entry.name.lower().endswith(".prt"):
                    continue
                try:
                    # os.stat, não entry.stat(): no Windows DirEntry.stat()
                    # devolve st_dev/st_ino zerados e nunca bateria abaixo.
                    info = os.stat(entry.path, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode) or info.st_mtime >= limit:
                        continue
                    # O agente PrintExp pode trocar o PRT entre a primeira
                    # consulta e esta
                    # remoção; nunca remova pelo nome sem confirmar que ainda é
                    # o mesmo arquivo que envelheceu.
                    current = os.stat(entry.path, follow_symlinks=False)
                    if (not stat.S_ISREG(current.st_mode)
                            or (current.st_dev, current.st_ino, current.st_size,
                                current.st_mtime_ns)
                            != (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)):
                        continue
                    metadata = entry.path + ".meta.json"
                    metadata_info = None
                    try:
                        candidate = os.stat(metadata, follow_symlinks=False)
                        if stat.S_ISREG(candidate.st_mode):
                            metadata_info = candidate
                    except OSError:
                        pass
                    os.remove(entry.path)
                except OSError:
                    continue                        # preso pelo PrintExp: tenta na próxima hora
                removed += 1
                freed += info.st_size
                if metadata_info is not None:
                    try:
                        current_metadata = os.stat(metadata, follow_symlinks=False)
                        if (stat.S_ISREG(current_metadata.st_mode)
                                and (current_metadata.st_dev, current_metadata.st_ino,
                                     current_metadata.st_size, current_metadata.st_mtime_ns)
                                == (metadata_info.st_dev, metadata_info.st_ino,
                                    metadata_info.st_size, metadata_info.st_mtime_ns)):
                            os.remove(metadata)
                    except OSError:
                        pass
        if removed:
            self.log(f"Limpeza: {removed} PRT(s) impressos com mais de {days} dia(s) apagados "
                     f"({freed / 1024 ** 3:.2f} GB liberados)")
        return removed

    def _note_retry_width(self, job, width_cm):
        """Largura pedida, para o ↻ quando a arte chegar à pasta de erros (mesmo que depois)."""
        with self.lock:
            widths = self.__dict__.setdefault("_retry_widths", {})
            widths[job["id"]] = width_cm
            while len(widths) > MAX_JOB_HISTORY:
                del widths[next(iter(widths))]

    def _remember_retry(self, job, archived):
        """Guarda onde a arte com erro/cancelada foi parar (pasta de erros ou de recuperação)."""
        if not archived or job is None:
            return
        with self.lock:
            width_cm = self.__dict__.setdefault("_retry_widths", {}).pop(job["id"], None)
            retry = self.__dict__.setdefault("_retry_sources", {})
            retry[job["id"]] = (archived, width_cm, os.path.dirname(archived))
            while len(retry) > MAX_JOB_HISTORY:
                del retry[next(iter(retry))]
            job["retryable"] = True

    def retry_job(self, job_id):
        """Devolve a arte da pasta de erros à fila, com a mesma largura (novo trabalho)."""
        with self.lock:
            entry = self.__dict__.get("_retry_sources", {}).get(job_id)
            job = next((item for item in self.jobs if item.get("id") == job_id), None)
        if entry is None or job is None or job.get("status") not in ("erro", "cancelado"):
            raise ValueError("Este trabalho não pode ser tentado de novo (a arte não está mais na pasta de erros).")
        archived, width_cm, archive_folder = entry
        folder = os.path.normcase(os.path.realpath(archive_folder))
        if (os.path.islink(archived) or not os.path.isfile(archived)
                or os.path.normcase(os.path.realpath(os.path.dirname(archived))) != folder):
            with self.lock:
                self._retry_sources.pop(job_id, None)
                job.pop("retryable", None)
            raise FileNotFoundError("A arte não está mais na pasta onde foi arquivada.")
        with self._reserve_admission() as reservation:
            with self.lock:
                if self._retry_sources.pop(job_id, None) is None:
                    raise ValueError("Este trabalho já foi enviado de novo.")
                job.pop("retryable", None)
            try:
                os.makedirs(self.processing_folder, exist_ok=True)
                claimed = move_unique(archived, self.processing_folder, os.path.basename(archived))
            except BaseException:
                with self.lock:
                    self._retry_sources[job_id] = entry
                    job["retryable"] = True
                raise
            note = _clean_note(job.get("note", ""))
            self._keep_request(claimed, width_cm, note)
            new_job = self.enqueue(claimed, width_cm, move_to_done=True, _reservation=reservation, _recovery=True, note=note)
        self.log(f"Tentar de novo: {job['name']} voltou para a fila")
        return new_job

    def _scheduled_release(self, now=None):
        """Libera os segurados quando o relógio cruza ``hold_release_time`` (uma vez por dia).

        Só conta a passagem do horário entre duas verificações: abrir o AutoRIP
        depois do horário não libera nada de surpresa.
        """
        with self.settings_lock:
            when = self.s.hold_release_time
        stamp = time.localtime() if now is None else now
        current = (time.strftime("%Y-%m-%d", stamp), time.strftime("%H:%M", stamp))
        previous, self._release_checked = getattr(self, "_release_checked", None), current
        if not when or previous is None:
            return 0
        crossed = (when <= current[1] and (previous[0] != current[0] or previous[1] < when))
        if not crossed:
            return 0
        released = self.control_queue("release_held")["changed"]
        self.log(f"Fila: liberação programada das {when} ({released} trabalho(s))")
        return released

    def _cancel_job(self, job, path, move, settings, message, width_cm=None):
        remove_archive_marker(path)
        if move and os.path.isfile(path) and not os.path.islink(path):
            self._note_retry_width(job, width_cm)
            self._archive_input(path, settings.error_folder, job, "pasta de erros")
        with self.lock:
            job.update(error=message, progress=job.get("progress", 0.0))
        self.log(f"CANCELADO {job['name']}: {message}")
        self._report("Cancelado", job["name"], note=job.get("note", ""), operator=job.get("operator", ""))
        self._release_source(path, job, {"status": "cancelado"})
        self._finish_output_use()

    def _worker(self):
        """Único processador da fila: uma falha inesperada encerra o trabalho, nunca o processador."""
        while True:
            self._working = None
            try:
                self._process_queue()
            except Exception as error:
                if self._working is None:                   # a própria fila falhou
                    raise
                with contextlib.suppress(Exception):
                    traceback.print_exc()
                self._rescue_job(*self._working, error)

    def _rescue_job(self, job, path, _width_cm, _move, error):
        published = self._work_output         # PRT já publicado: anunciar erro faria a arte ser impressa duas vezes
        self.log(f"ERRO {job['name']}: falha inesperada ({type(error).__name__}); a fila continua."
                 + (" O PRT já estava pronto." if published else " A arte ficou guardada para a próxima abertura."))
        with self.lock:
            if published:
                job.update(progress=1.0, out=published)
                job.pop("eta", None)
            else:
                job["error"] = (operator_os_error(error)
                                or "Falha inesperada; reabra o AutoRIP para tentar esta arte de novo.")
        for step in (lambda: self._release_source(path, job, {"status": "pronto" if published else "erro"}),
                     self._finish_output_use):
            with contextlib.suppress(Exception):
                step()

    def _close_batch(self):
        """Fila vazia depois de várias artes: um resumo para quem deixou rodando.

        Um envio do celular chega aos poucos: só depois de BATCH_IDLE_SECONDS sem nada
        novo a fila conta como terminada."""
        with self.lock:
            if self._batch_finished is None or time.perf_counter() - self._batch_finished < BATCH_IDLE_SECONDS:
                return
            jobs, self._batch = self._batch, []
            finished, self._batch_finished = self._batch_finished, None
            done = sum(job.get("status") == "pronto" for job in jobs)
            errors = sum(job.get("status") == "erro" for job in jobs)
        if done + errors < 2:
            return
        seconds = int(finished - self._batch_started)
        self.queue_done = dict(id=secrets.token_hex(4), done=done, errors=errors, seconds=seconds)
        minutes = f"{seconds // 60} min" if seconds >= 60 else f"{seconds} s"
        self.log(f"Fila terminada: {done} pronta(s) em {minutes}" + (f", {errors} com erro" if errors else ""))

    def _hold_for_output(self, item):
        """Pasta de saída fora do ar ou disco cheio: a arte espera na fila em vez de ir para a pasta de erros."""
        with self.settings_lock:
            settings = self.s
        job = item[0]
        error = folder_error(settings.output_folder)
        if error:
            waiting, note = f"Esperando a pasta de saída voltar. {error}", "espera a pasta de saída voltar."
        else:
            with self.lock:
                needed = (self.job_controls.get(job["id"]) or {}).get("needs_free", 0)
            waiting = error = _disk_full(settings, needed)
            note = f"espera na fila. {error}"
        with self.lock:
            control = self.job_controls.get(job["id"])
            if not error or control is None or control["cancel"].is_set() or control["pause"].is_set():
                if job.pop("waiting_output", False):
                    job["error"] = ""
                return False
            if not job.get("waiting_output"):
                self.log(f"Fila: {job['name']} {note}")
            job.update(waiting_output=True, error=waiting)
            with self.q.mutex:
                self.q.queue.appendleft(item)
                self.q.not_empty.notify()
        self._working = None
        time.sleep(OUTPUT_RETRY_SECONDS)
        return True

    def _requeue_without_output(self, item, control, settings, error):
        """A pasta de saída caiu no meio do RIP: a arte recomeça quando ela voltar, sem passar por erros."""
        job, path = item[0], item[1]
        if (not isinstance(error, (OSError, NotEnoughSpace)) or control is None or not os.path.isfile(path) or os.path.islink(path)):
            return False
        reason, needed = "A pasta de saída caiu no meio do RIP. A arte recomeça sozinha quando a pasta voltar.", 0
        if not folder_error(settings.output_folder):
            free = _free_bytes(settings)
            if free is None:
                return False
            if isinstance(error, NotEnoughSpace):
                needed = error.needed
                if needed > _total_bytes(settings):              # nem com o disco vazio: esperar não resolve
                    return False
            elif is_disk_full(error) and free <= LOW_DISK_BYTES:
                # O pedaço que não coube já foi apagado: só vale tentar de novo com mais espaço do que isto.
                needed = free + MIN_FREE_DISK_BYTES
            else:
                return False
            reason = _disk_full(settings, needed)
        remove_archive_marker(path)
        with self.lock:
            if control["cancel"].is_set() or control["pause"].is_set():
                return False
            job.update(status="fila", progress=0.0, waiting_output=True, error=reason)
            job.pop("eta", None)
            control["needs_free"] = needed
            control["queued"] = True
            with self.q.mutex:
                self.q.queue.appendleft(item)
                self.q.not_empty.notify()
        self.log(f"Fila: {job['name']} volta para a fila. {reason}")
        self._finish_output_use()
        return True

    def _next_item(self):
        """Próxima arte da fila; sem nenhuma, o computador volta a poder dormir."""
        if self.q.empty():
            with self.lock:
                self._batch_finished = time.perf_counter() if self._batch else None
            self._awake.release()
        return self.q.get()

    def _process_queue(self):
        while True:
            self._working = self._work_output = None
            job, path, width_cm, move = self._working = self._next_item()
            self._awake.hold()
            if self._hold_for_output((job, path, width_cm, move)):
                continue
            with self.lock:
                control = self.job_controls.get(job["id"])
                if control is None or not control["queued"]:
                    continue
                control["queued"] = False
                if control["cancel"].is_set():
                    action = "cancel"
                elif control["pause"].is_set():
                    action = "pause"
                    job["status"] = "pausado"
                else:
                    action = "run"
                    job["status"] = "processando"
            with self.settings_lock:
                settings, rip = self.s, self.rip
                self._active_output_key = self._output_lock_key(settings.output_folder)
            if action == "cancel":
                self._cancel_job(job, path, move, settings, "Cancelado antes do processamento.", width_cm)
                continue
            if action == "pause":
                self.log(f"PAUSADO {job['name']}")
                self._finish_output_use()
                continue
            self.log(f"RIP: {job['name']}")
            with self.lock:
                if not self._batch:
                    self._batch_started = time.perf_counter()
                self._batch_finished = None
                self._batch.append(job)
            out = None
            # A entrada pode desaparecer depois de entrar na fila; essa falha nao
            # pode encerrar o unico worker e bloquear os pedidos seguintes.
            try:
                source_signature = _signature(path)
            except OSError:
                source_signature = None
            marker = {"phase": "processing", "target": "done", "job_id": job["id"],
                      "name": job["name"], "output_dir": settings.output_folder,
                      "started_ns": time.time_ns(), "metadata_written": False,
                      "outbox_handled": False, "source_signature": list(source_signature or ())}
            if job.get("repeated_of"):
                marker["repeated_of"] = job["repeated_of"]      # a recuperação mantém o aviso nas integrações
            if job.get("note"):
                marker["note"] = job["note"]
            if job.get("operator"):
                marker["operator"] = job["operator"]           # a recuperação mantém a conta no PRT e nas integrações
            rip_started = None                                # erro antes do RIP: sem duração no relatório
            source_preview = _SourcePreview()
            try:
                if source_signature is None:
                    raise FileNotFoundError("Arte da fila ausente ou insegura para processamento.")
                out = next_available_path(settings.output_folder, os.path.splitext(job["name"])[0] + ".PRT")
                marker["output"] = os.path.basename(out)
                if move:
                    write_archive_marker(path, marker)
                rip_started = time.monotonic()
                def prog(p, job=job, rip_started=rip_started):
                    # Estimativa simples: ritmo médio até aqui; só depois de 5% e 1 s.
                    elapsed = time.monotonic() - rip_started
                    eta = round(elapsed * (1 - p) / p) if p >= 0.05 and elapsed >= 1 else None
                    with self.lock:
                        job["progress"] = round(p, 3)
                        if eta is None:
                            job.pop("eta", None)
                        else:
                            job["eta"] = max(0, int(eta))
                def before_publish(temporary_path, preview, move=move, marker=marker, path=path,
                                   source_signature=source_signature):
                    require_same_source(source_signature, _signature(path))
                    if not move:
                        return
                    marker["output_sha256"] = preview.get("output_sha256") or file_sha256(temporary_path)
                    marker["temporary"] = os.path.abspath(temporary_path)
                    marker["info"] = {key: preview[key] for key in INFO_FIELDS + SOURCE_DPI_FIELDS if key in preview}
                    write_archive_marker(path, marker)
                before_publish.requires_output_sha256 = move
                def control_check(control=control):
                    if control and control["cancel"].is_set():
                        raise JobCancelled()
                    if control and control["pause"].is_set():
                        raise JobPaused()
                # Índice com o nome de quem enviou (ou de quem está logado agora).
                rip.label_operator = job.get("operator") or self.accounts.current() or ""
                rip.label_customer = _label_customer(job.get("note"))
                info = rip.process(path, out, width_cm, progress=prog,
                                   before_publish=before_publish, control=control_check,
                                   source_ready=source_preview.capture)
                out = self._work_output = info.pop("output_path")
            except JobPaused:
                source_preview.close()
                remove_archive_marker(path)
                with self.lock:
                    cancelling = control["cancel"].is_set()
                    if cancelling:
                        job["status"] = "cancelando"
                    else:
                        job["status"] = "pausado"
                        job["error"] = "Pausado com segurança; retoma desde o início do RIP."
                if not cancelling:
                    self.log(f"PAUSADO {job['name']}")
                self._finish_output_use()
                continue
            except JobCancelled:
                source_preview.close()
                self._cancel_job(job, path, move, settings, "Cancelado pelo operador.", width_cm)
                continue
            except Exception as e:
                source_preview.close()
                if self._requeue_without_output((job, path, width_cm, move), control, settings, e):
                    continue
                # Nao cria journal fantasma nem arquivamento pendente para uma
                # entrada removida enquanto aguardava o worker.
                archive_source = move and os.path.isfile(path) and not os.path.islink(path)
                if archive_source:
                    marker.update(phase="error", target="error", error=str(e)[:500])
                    try:
                        write_archive_marker(path, marker)
                    except OSError as marker_error:
                        self.log(f"Aviso: falha ao gravar marcador de recuperação ({type(marker_error).__name__}).")
                with self.lock:
                    job["error"] = (operator_image_error(e) or operator_os_error(e) or str(e))[:500]
                self.log(f"ERRO {job['name']}: {type(e).__name__}: {e}")
                self._report("Erro", job["name"], seconds=None if rip_started is None else time.monotonic() - rip_started,
                             note=job.get("note", ""), operator=job.get("operator", ""))
                traceback.print_exc()
                if archive_source:
                    self._note_retry_width(job, width_cm)
                    self._archive_input(path, settings.error_folder, job, "pasta de erros")
                self._release_source(path, job, {"status": "erro"})
                self._finish_output_use()
                continue

            metadata_written = False
            try:
                self._write_output_metadata(out, info, job.get("note", ""), job.get("operator", ""))
                metadata_written = True
            except Exception as metadata_error:
                self.log(f"Aviso: metadados auxiliares não foram gravados ({type(metadata_error).__name__}).")
            empty_cm = empty_film_cm(source_preview.image, info)
            thumb = self._thumb(job["id"], path, output_name=os.path.splitext(os.path.basename(out))[0], settings=settings,
                                prepared=source_preview.take())
            warnings = art_warnings(info, settings.white_enabled, empty_cm)
            with self.lock:
                job["thumb"] = thumb
                job.update(progress=1.0, out=out, size=job_size_summary(info))   # "pronto" só ao liberar a arte
                if warnings:
                    job["warnings"] = warnings
                job.pop("eta", None)
            rip_seconds = time.monotonic() - rip_started
            with self.lock:
                self.__dict__.setdefault("_rip_seconds", deque(maxlen=RIP_TIME_SAMPLES)).append(rip_seconds)
            self._report("RIP", job["name"], os.path.basename(out), info.get("width_cm"), info.get("height_cm"),
                         rip_seconds, note=job.get("note", ""), operator=job.get("operator", ""))
            self.log(f"OK: {os.path.basename(out)}  {info['width_cm']:.2f} x {info['height_cm']:.2f} cm"
                     f"{' (girada 90° para usar a largura da folha)' if info.get('rotated') else ''}"
                     f"{source_dpi_note(info)}")
            for warning in warnings:
                self.log(f"Confira {job['name']} antes de imprimir: {warning}")
            services = integrations.enabled_services(settings)
            outbox_handled = not services
            try:
                if services:
                    integrations.outbox_add(self.home, job, info, services=services)
                outbox_handled = True
            except Exception as integration_error:
                self.log(f"Aviso: RIP pronto, mas não foi possível enfileirar notificacao: {integration_error}")
            journal_persisted = not move
            if move:
                marker.update(phase="success", target="done", output=os.path.basename(out),
                              metadata_written=metadata_written, outbox_handled=outbox_handled)
                try:
                    write_archive_marker(path, marker)
                    journal_persisted = True
                except OSError as marker_error:
                    self.log(f"Aviso: marcador de recuperação não atualizado ({type(marker_error).__name__}).")
            if services and not settings.offline_mode and (
                    not move or (metadata_written and outbox_handled and journal_persisted)):
                self._flush_outbox_in_background(settings)
            if move:
                if metadata_written and outbox_handled and journal_persisted:
                    self._archive_input(path, settings.done_folder, job, "pasta de concluídos")
                else:
                    with self.lock:
                        job["archive_pending"] = True
                    self.log(f"Recuperação pendente; entrada preservada em processamento: {job['name']}")
            self._release_source(path, job, {"status": "pronto"})
            self._finish_output_use()

    def _request_integration_shutdown(self):
        state_lock = getattr(self, "_integration_state_lock", None)
        if state_lock is None:
            self._integration_stop_event.set()
            return
        with state_lock:
            if self._integration_shutdown_requested_at is None:
                self._integration_shutdown_requested_at = time.monotonic()
        self._integration_stop_event.set()

    def _integration_status(self):
        state_lock = getattr(self, "_integration_state_lock", None)
        if state_lock is None:
            requested_at = stopped_at = None
        else:
            with state_lock:
                requested_at = self._integration_shutdown_requested_at
                stopped_at = self._integration_stopped_at
        thread = getattr(self, "_integration_thread", None)
        running = bool(thread and thread.is_alive())
        latency_ms = None
        if requested_at is not None and stopped_at is not None:
            latency_ms = round(max(0.0, stopped_at - requested_at) * 1000, 3)
        return {
            "running": running,
            "shutdown_requested": requested_at is not None,
            "shutdown_complete": requested_at is not None and stopped_at is not None,
            "shutdown_latency_ms": latency_ms,
        }

    def _pull_trello(self, settings, seen, offline_check):
        def note_card(path, card):
            # O nome do cartão costuma ser o cliente ou o pedido: acompanha a arte até o relatório.
            try:
                self.hot_notes.put(path, _clean_note(card[:MAX_NOTE_LENGTH]))
            except (OSError, ValueError) as exc:
                self.log(f"Aviso: o nome do cartão não foi guardado ({type(exc).__name__}).")
        try:
            integrations.pull_trello(settings, seen, self.log, offline_check=offline_check, seen_home=self.home,
                                     on_saved=note_card)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            integrations.trello_result(settings, failed=True)
            message = f"Entrada pelo Trello: {integration_check.reason('Trello', exc)}"
            if message != getattr(self, "_trello_said", ""):          # uma vez por problema, não a cada volta
                self._trello_said = message
                self.log(message)
            return
        integrations.trello_result(settings, failed=False)
        if getattr(self, "_trello_said", ""):
            self._trello_said = ""
            self.log("Entrada pelo Trello: voltou a funcionar.")

    def _trello_loop(self):
        seen, said = set(), ""
        stop_event = self._integration_stop_event
        try:
            while not stop_event.is_set():
                try:
                    with self.settings_lock:
                        settings = self.s
                    if not settings.offline_mode:
                        offline_check = lambda: self.s.offline_mode
                        integrations.outbox_flush(settings, self.home, self.log, offline_check=offline_check)
                        if integrations.trello_ready(settings):
                            self._pull_trello(settings, seen, offline_check)
                    said = ""
                except Exception as e:
                    # Um problema que não passa (registro danificado) aparece uma vez, não a cada 10 segundos.
                    text = f"Integrações: {e}" if type(e) is ValueError else f"Integrações: falhou ({type(e).__name__})"
                    if text != said:
                        self.log(text)
                    said = text
                with self.settings_lock:
                    poll_seconds = self.s.poll_seconds
                stop_event.wait(max(10, poll_seconds * 5))
        finally:
            state_lock = getattr(self, "_integration_state_lock", None)
            if state_lock is not None and stop_event.is_set():
                with state_lock:
                    if self._integration_stopped_at is None:
                        self._integration_stopped_at = time.monotonic()

    def _check_unsupported_files(self, now=None):
        """Avisa sobre PDF, PSD, CDR… largados na pasta de entrada, que antes ficavam lá em silêncio."""
        with self._hot_listing_lock:
            now = time.monotonic() if now is None else now
            if now < getattr(self, "_unsupported_check_at", 0.0):
                return
            self._unsupported_check_at = now + UNSUPPORTED_CHECK_SECONDS
            with self.settings_lock:
                folder = self.s.hot_folder
                own = {os.path.normcase(os.path.realpath(path)) for path in
                       (self.s.done_folder, self.s.error_folder, self.s.output_folder, self.s.printed_folder) if path}
            names, subfolders = [], []
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        if not entry.name.startswith(".") and entry.is_dir(follow_symlinks=False):
                            if os.path.normcase(os.path.realpath(entry.path)) not in own and _has_art(entry.path):
                                subfolders.append(entry.name)
                            continue
                        if (entry.name.lower().endswith(UNSUPPORTED_EXTS) and not entry.name.startswith((".", "~$"))
                                and entry.is_file(follow_symlinks=False)):
                            names.append(entry.name)
            except OSError:
                names, subfolders = [], []
            subfolders.sort(key=str.casefold)
            for name in [name for name in subfolders if name not in self.hot_subfolders][:5]:
                self.log(f"Hot folder: a pasta {name} não é lida. Tire as artes de dentro dela e solte na pasta de entrada.")
            self.hot_subfolders = subfolders
            names.sort(key=str.casefold)
            known = set(self.unsupported_files)
            for name in [name for name in names if name not in known][:5]:
                self.log(f"Hot folder: {name} não entra no RIP. Exporte a arte em PNG, TIFF, JPEG ou WebP.")
            self.unsupported_files = names

    def _check_mobile_address(self, now=None):
        now = time.monotonic() if now is None else now
        if now < getattr(self, "_mobile_check_at", 0.0):
            return
        self._mobile_check_at = now + MOBILE_ADDRESS_CHECK_SECONDS
        if self.mobile_access is not None:
            self.follow_mobile_address()

    def follow_mobile_address(self):
        """O roteador trocou o IPv4 do PC: reabre o acesso do celular no endereço novo."""
        with self.mobile_access_lock:
            manager, saved = self.mobile_access, self.s.mobile_host
            if manager is None or not self.s.mobile_enabled or not saved:
                return False
            try:
                host = manager.follow(saved)
            except ValueError as exc:
                self.log(f"Acesso pelo celular: {exc}")
                return False
            if not host:
                return False
            if host != saved:
                self.apply_settings({"mobile_host": host})
                self.log(f"Acesso pelo celular: o endereço deste computador mudou para {host}. Leia o QR Code de novo no celular.")
            return True

    def _wake_message(self, active, poll_seconds):
        return "Hot folder: " + ("eventos do sistema ativos (reação imediata)" if active
                                 else f"verificação a cada {max(0.5, poll_seconds):g} s")

    def _watch(self):
        self._integration_thread = threading.Thread(target=self._trello_loop,
                                                     name="autorip-integrations", daemon=True)
        self._integration_thread.start()
        wake = self._wake
        while True:
            if wake.consume_reconciliation():
                self.log("[RECUPERAÇÃO] Varredura completa após eventos perdidos na hot-folder.")
            for what, step in (("ao conferir as pastas", self._check_folders),
                               ("ao observar a pasta de entrada", self._scan_inputs),
                               ("na liberação programada", self._scheduled_release),
                               ("ao observar a pasta de impressos", self._watch_printed),
                               ("na limpeza de impressos antigos", self._clean_printed),
                               ("na cópia de segurança", self._weekly_backup),
                               ("ao conferir a pasta de entrada", self._check_unsupported_files),
                               ("no resumo da fila", self._close_batch),
                               ("ao conferir o acesso pelo celular", self._check_mobile_address)):
                try:
                    step()
                except Exception as e:
                    self._log_failure(what, e)
                else:
                    self._log_failure(what, None)
            with self.settings_lock:
                poll_seconds = self.s.poll_seconds
                hot_folder = self.s.hot_folder
            was_active = wake.active
            try:
                wake.watch(hot_folder)
            except OSError:
                pass
            if wake.active != was_active:  # só muda quando a pasta de entrada muda
                self.log(self._wake_message(wake.active, poll_seconds))
            wake.wait(max(0.5, poll_seconds))

    def _scan_inputs(self):
        if self._folder_blocked("hot_folder"):
            return
        self._retry_archive_pending()
        with self.settings_lock:
            settings = self.s
            auto = self.auto
            hot_folders = list(self._known_hot_folders)
        current_hot = os.path.normcase(os.path.realpath(settings.hot_folder))
        if current_hot not in hot_folders:
            hot_folders.append(current_hot)
        processing_folders = [(folder, os.path.join(folder, ".autorip_processing"))
                              for folder in hot_folders if os.path.isdir(folder)]
        current_processing = os.path.join(settings.hot_folder, ".autorip_processing")
        os.makedirs(current_processing, exist_ok=True)
        with self.lock:
            pending_archives = {_source_key(path) for path in self.archive_pending}
            queued_sources = set(self.queued_sources)
            accepting = self._queue_used() < MAX_PENDING_JOBS
        recovery_candidates = []
        for hot_folder, processing_folder in processing_folders:
            if not os.path.isdir(processing_folder):
                continue
            names = sorted(os.listdir(processing_folder))
            present = set(names)
            for n in names:
                p = os.path.join(processing_folder, n)
                art = n.removesuffix(REQUEST_SUFFIX)
                if art != n and art not in present:          # a arte já foi arquivada: o pedido acabou
                    with contextlib.suppress(OSError):
                        os.remove(p)
                    continue
                if (not n.lower().endswith(EXTS) or os.path.islink(p) or not os.path.isfile(p)
                        or _source_key(p) in queued_sources or _source_key(p) in pending_archives):
                    continue
                has_marker = os.path.lexists(p + ".autorip.json")
                if not has_marker and (not accepting or not auto and self._read_request(p) is None):
                    continue
                recovery_candidates.append(p)
        for p, _ in _stable_files(recovery_candidates, wait=0.5):
            if not self._recover_marked_source(p, settings):
                request = self._read_request(p)
                if request is None and not auto:
                    continue
                width, note = request or (None, "")
                try:
                    self.enqueue(p, width, move_to_done=True, _recovery=True, note=note)
                except QueueFullError:
                    continue
        if auto and self._has_capacity() and not self._folder_blocked("output_folder"):
            candidates = (os.path.join(settings.hot_folder, n)
                          for n in sorted(os.listdir(settings.hot_folder))
                          if n.lower().endswith(EXTS))
            # Pastas sincronizadas (Google Drive) recebem arquivos em etapas.
            for src, _ in _stable_files(candidates, wait=cloud_drive.stable_wait(settings.hot_folder)):
                try:
                    self._enqueue_hot_source(src, current_processing)
                except QueueFullError:
                    break
                except OSError:
                    continue
        # Uploads manuais ficam em subpastas privadas; retomá-los também após reinício.
        manual_candidates = []
        for root, directories, files in os.walk(self.inbox, topdown=True, followlinks=False):
            directories[:] = [name for name in directories if not os.path.islink(os.path.join(root, name))]
            for name in sorted(files):
                if not name.lower().endswith(EXTS):
                    continue
                path = os.path.join(root, name)
                with self.lock:
                    if (_source_key(path) in self.queued_sources
                            or _source_key(path) in {_source_key(p) for p in self.archive_pending}):
                        continue
                if not self._has_capacity() and not os.path.lexists(path + ".autorip.json"):
                    continue
                manual_candidates.append(path)
        for path, _ in _stable_files(manual_candidates, wait=0.5):
            with self.upload_lock:
                if not self._recover_marked_source(path, settings) and self._has_capacity():
                    try:
                        self._enqueue_manual_recovery(path)
                    except QueueFullError:
                        continue

    # ---- miniaturas ----
    def _thumb(self, jid, path, output_name=None, settings=None, size=220, prepared=None):
        im = prepared
        bg = rgb = watermark = alpha = None
        try:
            settings = settings or self.s
            thumbs = os.path.join(self.home, "thumbs"); os.makedirs(thumbs, exist_ok=True)
            if os.path.islink(thumbs):
                return ""
            by_name = os.path.join(thumbs, "by_name"); os.makedirs(by_name, exist_ok=True)
            if os.path.islink(by_name):
                return ""
            if im is None:
                im = _load_thumbnail(path, (size, size))
            bg = Image.new("RGBA", im.size, (255, 255, 255, 255)); d = ImageDraw.Draw(bg)
            for y in range(0, im.height, 10):                       # xadrez: mostra a transparencia (= area do branco)
                for x in range(0, im.width, 10):
                    if (x // 10 + y // 10) % 2: d.rectangle((x, y, x + 9, y + 9), fill=(225, 225, 225, 255))
            bg.alpha_composite(im)
            wm = settings.watermark_path
            if wm and os.path.exists(wm):                           # marca d'agua do cliente
                # A orientação da marca não era aplicada; preserve essa regra.
                bounds = (im.width // 2, im.height // 2)
                cache = getattr(self, "_watermark_cache", None)
                watermark = (cache.get(wm, bounds, _load_thumbnail) if cache is not None
                             else _load_thumbnail(wm, bounds, orient=False))
                alpha = watermark.getchannel("A").point(lambda v: int(v * settings.watermark_opacity))
                watermark.putalpha(alpha)
                bg.alpha_composite(watermark, ((im.width - watermark.width) // 2,
                                               (im.height - watermark.height) // 2))
            rgb = bg.convert("RGB")
            thumb_name = safe_filename(output_name or os.path.splitext(os.path.basename(path))[0])
            encoded = _encode_thumbnail(rgb)
            _write_thumbnail_atomic(encoded, os.path.join(thumbs, jid + ".jpg"))
            _write_thumbnail_atomic(encoded, os.path.join(by_name, thumb_name + ".jpg"))
            return f"/api/thumb?id={jid}"
        except Exception:
            return ""
        finally:
            for image in (alpha, watermark, rgb, bg):
                if image is not None:
                    image.close()
            if im is not None:
                im.close()

    def _write_output_metadata(self, prt_path, info, note="", operator="", recovering=False):
        # A observação e a conta de quem enviou acompanham o PRT até o histórico de impressos.
        write_output_metadata(prt_path, info, recovering=recovering, note=note, operator=operator)

    @staticmethod
    def _load_output_metadata(prt_path):
        """Conteúdo do .meta.json do PRT; {} se faltar ou for inválido."""
        metadata_path = prt_path + ".meta.json"
        try:
            if os.path.islink(metadata_path) or os.path.getsize(metadata_path) > 4096:
                return {}
            with open(metadata_path, encoding="utf-8") as source:
                metadata = json.load(source)
        except (OSError, ValueError, TypeError):
            return {}
        return metadata if isinstance(metadata, dict) else {}

    @classmethod
    def _read_output_field(cls, prt_path, key, clean):
        """Campo de texto do .meta.json do PRT ("" se não houver ou se o arquivo for inválido)."""
        value = cls._load_output_metadata(prt_path).get(key)
        try:
            return clean(value) if value else ""
        except (ValueError, TypeError):
            return ""

    @classmethod
    def _read_output_note(cls, prt_path):
        return cls._read_output_field(prt_path, "note", _clean_note)

    @classmethod
    def _read_output_operator(cls, prt_path):
        return cls._read_output_field(prt_path, "operator", clean_account_name)

    def _read_output_metadata(self, prt_path):
        metadata = self._load_output_metadata(prt_path)
        width, height = metadata.get("width_cm"), metadata.get("height_cm")
        try:
            if any(isinstance(value, bool) or not isinstance(value, (int, float))
                   or not math.isfinite(value) or value <= 0 for value in (width, height)):
                return None
            return float(width), float(height)
        except OverflowError:
            return None

    # ---- fila de impressao (arquivos .PRT prontos, aguardando o PrintExp) ----
    def diagnostics(self):
        """Pacote para suporte: versão, sistema, configurações sem segredos, fila, disco e log."""
        with self.settings_lock:
            settings = asdict(self.s)
        icc_path = settings.get("icc_path") or ""
        icc_profile = {
            "configured": bool(icc_path),
            "available": bool(icc_path and os.path.isfile(icc_path)) if icc_path else None,
        }
        settings["icc_path"] = "(definido)" if icc_path else ""
        for key in SECRET_FIELDS:
            settings[key] = "(definido)" if settings.get(key) else ""
        settings["ai_accounts"] = f"{len(settings.get('ai_accounts') or [])} conta(s)"
        if settings.get("jira_email"):
            settings["jira_email"] = "(definido)"
        if settings.get("webhook_url"):
            hook = urlparse(settings["webhook_url"])
            settings["webhook_url"] = f"{hook.scheme}://{hook.hostname or '?'}/… (oculto)"
        disk = {}
        for label in ("output_folder", "temp_folder", "printed_folder", "hot_folder"):
            folder = settings.get(label)
            if not folder:
                continue
            try:
                usage = shutil.disk_usage(folder)
                disk[label] = dict(free_gb=round(usage.free / 1024 ** 3, 2), total_gb=round(usage.total / 1024 ** 3, 2))
            except (OSError, ValueError) as exc:
                disk[label] = dict(error=type(exc).__name__)
        with self.lock:
            jobs = [{key: job.get(key) for key in ("name", "status", "progress", "error", "held", "repeated_of")
                     if job.get(key) not in (None, "")} for job in self.jobs[-MAX_JOB_HISTORY:]]
            queue_used = self._queue_used()
            log = [_redact_diagnostic_log(line) for line in self.log_lines]
        try:
            waiting = len(self.list_prints())
        except Exception as exc:
            waiting = f"erro: {type(exc).__name__}"
        versions = {}
        for module in ("numpy", "PIL"):
            try:
                versions[module] = getattr(__import__(module), "__version__", "?")
            except Exception:
                versions[module] = "?"
        return dict(generated=time.strftime("%Y-%m-%d %H:%M:%S %z"), version=__version__,
                    system=platform.platform(), python=sys.version.split()[0],
                    frozen=bool(getattr(sys, "frozen", False)), libraries=versions,
                    queue=dict(used=queue_used, limit=MAX_PENDING_JOBS, jobs=jobs),
                    prints_waiting=waiting, disk=disk, settings=settings, icc_profile=icc_profile, log=log,
                    log_file=[_redact_diagnostic_log(line) for line in self.events.tail(DIAGNOSTIC_LOG_LINES)],
                    folder_problems=[dict(folder=item["folder"], error=item["error"]) for item in self.folder_problems],
                    integrations=self._integration_status(),
                    hot_folder=HOT_FOLDER_METRICS.snapshot(),
                    trello=integrations.TRELLO_METRICS.snapshot(),
                    server=SERVER_METRICS.snapshot())

    def list_prints(self):
        with self.settings_lock:
            settings = self.s
            folder = settings.output_folder
            margins = (settings.margin_top_in, settings.margin_bottom_in)
        return self.print_catalog.list_prints(
            folder, margins, os.path.join(self.home, "thumbs", "by_name"),
            self._read_output_metadata, self._read_output_note)

    def _print_file(self, name):
        name = safe_filename(name)
        with self.settings_lock:
            folder = self.s.output_folder
        f = os.path.join(folder, name)
        if not name.lower().endswith(".prt") or os.path.islink(f) or not os.path.isfile(f):
            raise FileNotFoundError(f"{name} não está mais na fila de impressão.")
        from .prt import read_header
        read_header(f)
        return f

    def mark_printed(self, name):
        with self.print_lock:
            with self.settings_lock:
                f = self._print_file(name)
                printed_folder = self.s.printed_folder
            size_cm = self._read_output_metadata(f) or (None, None)
            note = self._read_output_note(f)
            film_cm, details = _prt_length_cm(f), self._load_output_metadata(f)
            moved = move_unique(f, printed_folder)
            _stamp_printed(moved)
            metadata = f + ".meta.json"
            if os.path.isfile(metadata) and not os.path.islink(metadata):
                try:
                    move_unique(metadata, printed_folder, os.path.basename(moved) + ".meta.json")
                except Exception as exc:
                    # O original ficou preso: uma cópia mantém o cliente e a medida no histórico e na reimpressão.
                    try:
                        write_json_atomic(moved + ".meta.json", details, prefix=".meta.")
                    except OSError:
                        self.log(f"Aviso: PRT movido, mas metadados auxiliares não foram arquivados ({type(exc).__name__}).")
                    with contextlib.suppress(OSError):
                        os.remove(metadata)
        self.log(f"Impresso: {os.path.basename(f)}")
        with self.lock:
            self._printed_by_panel.add(os.path.basename(moved))
        self._report("Impresso", os.path.basename(f), os.path.basename(moved), *size_cm, note=note, film_cm=film_cm)

    def print_first(self, name):
        """Passa um PRT, ou vários na ordem dada, para a frente: o painel e o agente seguem a ordem de chegada."""
        if isinstance(name, list):
            if not 1 <= len(name) <= MAX_PRINTED_BATCH or not all(isinstance(item, str) and item for item in name):
                raise ValueError("Informe os PRTs que vão para a frente.")
            for item in reversed(name):
                with contextlib.suppress(FileNotFoundError):       # impresso enquanto a lista estava na tela
                    self.print_first(item)
            return {"names": name}
        with self.print_lock:
            target = self._print_file(name)
            with self.settings_lock:
                folder = self.s.output_folder
            times = []
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.name.lower().endswith(".prt") and entry.is_file(follow_symlinks=False):
                        times.append(entry.stat(follow_symlinks=False).st_mtime_ns)
            first = min(times)
            if os.stat(target).st_mtime_ns > first or times.count(first) > 1:
                os.utime(target, ns=(first - 1_000_000_000, first - 1_000_000_000))
        self.log(f"Fila de impressão: {os.path.basename(target)} passou para a frente")
        return {"name": os.path.basename(target)}

    def mark_all_printed(self, names):
        """Marca como impressos os PRTs que estavam na tela; os que chegaram depois ficam."""
        if (not isinstance(names, list) or not 1 <= len(names) <= MAX_PRINTED_BATCH
                or not all(isinstance(name, str) and name for name in names)):
            raise ValueError("Informe os PRTs que já foram impressos.")
        done, left, gone = 0, [], 0
        for name in dict.fromkeys(names):
            try:
                self.mark_printed(name)
                done += 1
            except FileNotFoundError:
                gone += 1                         # outra tela ou o PrintExp deu baixa enquanto a lista estava aberta
            except (OSError, ValueError):
                left.append(name)                 # aberto no PrintExp ou danificado
        return {"done": done, "left": left, "gone": gone}

    def _report(self, event, name, prt="", width_cm=None, height_cm=None, seconds=None, note="", operator=None,
                film_cm=None):
        """Registra no relatório mensal; um disco cheio não pode parar a produção.

        ``operator``: conta de quem enviou o trabalho; sem ela, a conta logada agora
        (quem marcou como impresso, reimprimiu ou mandou pelo TCP)."""
        if operator is None:
            accounts = getattr(self, "accounts", None)
            operator = accounts.current() if accounts is not None else ""
        try:
            saved = report.record(self.home, event, name, prt, width_cm, height_cm, seconds, note=note or "",
                                  operator=operator or "")
            if not saved and not getattr(self, "_report_waiting", False):
                self.log("Aviso: o relatório do mês está aberto em outro programa, como o Excel. As linhas novas ficam "
                         "guardadas e entram nele quando você fechar.")
            self._report_waiting = not saved
        except Exception as exc:
            self.log(f"Aviso: relatório não atualizado ({type(exc).__name__}).")
        if event.startswith("Impresso"):
            self._use_film(film_cm or height_cm)

    def _use_film(self, height_cm):
        """Desconta do rolo o que acabou de ser impresso e avisa uma vez quando ele está no fim."""
        roll = getattr(self, "film_roll", None)
        if roll is None:
            return
        try:
            used = roll.use(height_cm)
        except OSError as exc:
            self.log(f"Aviso: a conta do rolo não foi gravada ({type(exc).__name__}).")
            return
        if used and used[0] > ROLL_LOW_M >= used[1]:
            self.log(f"Aviso: o rolo de filme está no fim: restam {used[1]:.1f} m.".replace(".", ",", 1))

    def ink_estimate(self, name):
        """Gotas, cobertura e (com volumes configurados) mL por canal de um PRT da fila."""
        f = self._print_file(name)
        with self.settings_lock:
            settings = self.s
        counts = ink.cached_count(f)
        drops = (settings.ink_drop_small_pl, settings.ink_drop_medium_pl, settings.ink_drop_large_pl)
        result = ink.estimate(counts, ink.channel_names(settings, counts["n_channels"]), drops,
                              ink_price_per_liter=settings.ink_price_per_liter,
                              film_price_per_m2=settings.film_price_per_m2)
        result["name"] = os.path.basename(f)
        if settings.sale_price_per_m > 0:
            # Cobra a arte; as margens de cima e de baixo são custo da loja.
            art_cm = result["film_length_cm"] - (settings.margin_top_in + settings.margin_bottom_in) * 2.54
            result["sale_value"] = round(max(0.0, art_cm) / 100 * settings.sale_price_per_m, 2)
        return result

    def prt_preview(self, name, layer):
        f = self._print_file(name)
        with self.settings_lock:
            settings = self.s
            varnish = settings.varnish_plane if settings.print_mode == "dtf_uv" else None
            return prt_preview.render, (f, list(settings.channel_order), list(settings.white_planes)
                                        if settings.white_enabled else [], varnish, layer)

    def list_printed(self, limit=MAX_PRINTED_HISTORY, query=""):
        """Últimos PRTs marcados como impressos (mais recentes primeiro), para reimprimir.

        ``query`` procura em toda a pasta (nome, observação e conta), não só nos últimos."""
        words = _search_words(query)
        deadline = time.monotonic() + MAX_SEARCH_SECONDS
        with self.settings_lock:
            folder = self.s.printed_folder
        rows = []
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return []
        for entry in entries:
            if not entry.name.lower().endswith(".prt"):
                continue
            try:
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISREG(info.st_mode):
                    rows.append((info.st_mtime_ns, entry.name, entry.path, info.st_size))
            except OSError:
                continue
        rows.sort(key=lambda row: (row[0], row[1]), reverse=True)
        result = []
        for mtime_ns, name, path, size in rows:
            if len(result) >= limit or (words and time.monotonic() > deadline):
                break
            if words and not _matches(words, name):
                metadata = self._load_output_metadata(path)
                if not _matches(words, name, metadata.get("note"), metadata.get("operator")):
                    continue
            try:
                size_cm = self._read_output_metadata(path)
                if size_cm is None:
                    header = read_header(path)
                    size_cm = (header["n_dots"] / header["dpi_x"] * 2.54, header["n_rows"] / header["dpi_y"] * 2.54)
                else:
                    read_header(path)            # sidecar válido não basta: o PRT precisa ser legível
            except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError):
                continue
            row = dict(name=name, mb=round(size / 1048576, 1), mtime=mtime_ns // 1_000_000_000,
                       width_cm=round(size_cm[0], 2), height_cm=round(size_cm[1], 2))
            note = self._read_output_note(path)
            if note:
                row["note"] = note
            operator = self._read_output_operator(path)
            if operator:
                row["operator"] = operator
            result.append(row)
        return result

    def reprint(self, name):
        """Copia um PRT impresso de volta para a fila (nome livre, nunca sobrescreve)."""
        name = safe_filename(name)
        with self.print_lock:
            with self.settings_lock:
                printed_folder, output_folder = self.s.printed_folder, self.s.output_folder
            source = os.path.join(printed_folder, name)
            if not name.lower().endswith(".prt") or os.path.islink(source) or not os.path.isfile(source):
                raise FileNotFoundError(f"{name} não está mais no histórico de impressos.")
            read_header(source)
            os.makedirs(output_folder, exist_ok=True)
            # Cópia nova (data de agora: entra no fim da fila), gravada oculta e
            # sincronizada antes de ganhar o nome .PRT que o PrintExp enxerga.
            fd, temporary = tempfile.mkstemp(prefix=".reprint.", suffix=".part", dir=output_folder)
            try:
                with os.fdopen(fd, "wb") as target, open(source, "rb") as origin:
                    shutil.copyfileobj(origin, target, 1024 * 1024)
                    target.flush()
                    os.fsync(target.fileno())
                final = publish_unique_file(temporary, os.path.join(output_folder, name))
            finally:
                try:
                    patiently(os.remove, temporary)
                except OSError:
                    pass
            # A cópia é idêntica à impressa: o identificador novo diz ao agente que é outro pedido.
            try:
                write_json_atomic(final + ".meta.json",
                                  {**self._load_output_metadata(source), "print_id": new_print_id()}, prefix=".meta.")
            except OSError as error:
                self.log(f"Aviso: metadados da reimpressão não foram gravados ({type(error).__name__}).")
            by_name = os.path.join(self.home, "thumbs", "by_name")
            old_thumb = os.path.join(by_name, os.path.splitext(name)[0] + ".jpg")
            new_thumb = os.path.join(by_name, os.path.splitext(os.path.basename(final))[0] + ".jpg")
            if (new_thumb != old_thumb and not os.path.islink(by_name) and os.path.isfile(old_thumb)
                    and not os.path.islink(old_thumb) and not os.path.lexists(new_thumb)):
                try:
                    shutil.copyfile(old_thumb, new_thumb)
                except OSError:
                    pass
        self.log(f"Reimpressão: {name} voltou para a fila como {os.path.basename(final)}")
        self._report("Reimpressão", name, os.path.basename(final))
        return {"name": os.path.basename(final)}

    def delete_print(self, name):
        with self.print_lock:
            with self.settings_lock:
                f = self._print_file(name)
            patiently(os.remove, f)
            metadata = f + ".meta.json"
            try: patiently(os.remove, metadata)
            except OSError: pass

            # Apaga tambem os previews do PRT excluido, sem seguir symlinks.
            thumbs_root = os.path.join(self.home, "thumbs")
            preview_names = [("by_name", os.path.splitext(os.path.basename(f))[0] + ".jpg")]
            with self.lock:
                for job in self.jobs:
                    if job.get("out") == f:
                        preview_names.append(("", job["id"] + ".jpg"))
                        job["thumb"] = ""
            if not os.path.islink(thumbs_root):
                for subdir, filename in preview_names:
                    folder = os.path.join(thumbs_root, subdir)
                    thumb = os.path.join(folder, filename)
                    if (not os.path.islink(folder) and not os.path.islink(thumb)
                            and os.path.isfile(thumb)):
                        try:
                            os.remove(thumb)
                        except OSError:
                            self.log("Aviso: miniatura antiga não pode ser removida.")
        self.log(f"Removido da fila: {os.path.basename(f)}")

    # ---- senha ----
    def has_pass(self): return os.path.exists(self.auth_path)

    def _hash(self, pw, salt): return hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 200_000).hex()

    def set_pass(self, pw):
        salt = secrets.token_hex(16)
        directory = os.path.dirname(self.auth_path)
        fd, temporary = tempfile.mkstemp(prefix=".auth.", suffix=".tmp", dir=directory)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as target:
                json.dump(dict(salt=salt, hash=self._hash(pw, salt)), target)
                target.flush(); os.fsync(target.fileno())
            patiently(os.replace, temporary, self.auth_path)
            # Uma troca de senha invalida tokens antigos (incluindo de outras abas).
            with self.lock:
                self.tokens.clear()
        except BaseException:
            try: os.close(fd)
            except OSError: pass
            try: patiently(os.remove, temporary)
            except OSError: pass
            raise

    def check_pass(self, pw):
        if not self.has_pass(): return False
        try:
            with open(self.auth_path, encoding="utf-8") as source:
                a = json.load(source)
            return secrets.compare_digest(a["hash"], self._hash(pw, a["salt"]))
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def _save_hot_history(self, folders):
        fd, temporary = tempfile.mkstemp(prefix=".hot-folders.", suffix=".tmp", dir=self.home)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as target:
                json.dump(list(dict.fromkeys(folders))[-100:], target, ensure_ascii=False)
                target.flush()
                os.fsync(target.fileno())
            patiently(os.replace, temporary, self.hot_history_path)
        except BaseException:
            try: os.close(fd)
            except OSError: pass
            try: patiently(os.remove, temporary)
            except OSError: pass
            raise

    def apply_settings(self, d):
        if not isinstance(d, dict):
            raise ValueError("As configurações precisam ser um objeto JSON.")
        with self.settings_lock:
            candidate = Settings(**asdict(self.s))
            current = asdict(candidate)
            for key, value in d.items():
                if key not in candidate.__dataclass_fields__:
                    continue
                if key in SECRET_FIELDS and value == "":
                    continue
                if key == "ai_accounts":
                    candidate.ai_accounts = ai_accounts.merge(value, self.s.ai_accounts)
                    continue
                expected = type(current[key])
                if expected is float and type(value) is int:
                    value = float(value)
                elif type(value) is not expected:
                    raise ValueError(f"Tipo inválido para a configuração {key}.")
                setattr(candidate, key, value)
            integration_check.tidy(candidate)
            candidate.canonicalize_folders(self.home)
            candidate.validate()
            # Só ao salvar pelo painel: um autorip.json antigo assim continua abrindo.
            if candidate.printexp_tcp_send and not candidate.printexp_host:
                raise ValueError("Para enviar ao PrintExp por TCP, informe o IPv4 do PrintExp "
                                 "(127.0.0.1 se ele está neste computador).")
            new_rip = Rip(candidate)
            if new_rip.icc_error:
                raise ValueError(icc_profiles.problem(candidate.icc_path) or new_rip.icc_error)
            new_watch_lock = None
            new_output_lock = None
            current_hot = os.path.normcase(self.s.hot_folder)
            candidate_hot = os.path.normcase(candidate.hot_folder)
            current_output = os.path.normcase(self.s.output_folder)
            candidate_output = os.path.normcase(candidate.output_folder)
            candidate_lock_path = os.path.join(candidate.hot_folder, ".autorip.watch.lock")
            candidate_lock_key = os.path.normcase(os.path.realpath(candidate_lock_path))
            held_lock_keys = {os.path.normcase(os.path.realpath(lock.path)) for lock in self._watch_locks}
            if self._watch_locks and candidate_hot != current_hot and candidate_lock_key not in held_lock_keys:
                try:
                    new_watch_lock = ProcessLock(candidate_lock_path).acquire()
                except RuntimeError as exc:
                    raise ValueError("A pasta de entrada já está sendo monitorada por outro processo.") from exc
            candidate_output_lock = os.path.join(candidate.output_folder, ".autorip.output.lock")
            output_lock_key = os.path.normcase(os.path.realpath(candidate_output_lock))
            held_output_keys = {os.path.normcase(os.path.realpath(lock.path)) for lock in self._output_locks}
            if self._output_locks and candidate_output != current_output and output_lock_key not in held_output_keys:
                try:
                    new_output_lock = ProcessLock(candidate_output_lock).acquire()
                except RuntimeError as exc:
                    if new_watch_lock:
                        new_watch_lock.release()
                    raise ValueError("A pasta de saída já está sendo usada por outro processo.") from exc
            try:
                for key in ("hot_folder", "output_folder", "printed_folder", "done_folder", "error_folder"):
                    os.makedirs(getattr(candidate, key), exist_ok=True)
                if candidate.temp_folder:
                    os.makedirs(candidate.temp_folder, exist_ok=True)
                history = list(self._known_hot_folders)
                if candidate_hot not in history:
                    history.append(candidate_hot)
                if current_hot not in history:
                    history.append(current_hot)
                if candidate_hot != current_hot:
                    self._save_hot_history(history)
                candidate.save(self.cfg_path)
                keep_copy(self.cfg_path)
            except BaseException:
                if new_watch_lock:
                    new_watch_lock.release()
                if new_output_lock:
                    new_output_lock.release()
                raise
            watermark_changed = candidate.watermark_path != self.s.watermark_path
            self.s, self.rip = candidate, new_rip
            self.ai_provider_summary = ai_accounts.summary(candidate)
            self.auto = candidate.auto_mode
            self._known_hot_folders = history
            if watermark_changed:
                self._watermark_cache.clear()
            if new_watch_lock:
                self._watch_locks.append(new_watch_lock)
            if new_output_lock:
                self._output_locks.append(new_output_lock)
            self._prune_output_locks()
        self.log("Configurações salvas")


APP = None
HTTP_SERVER = None
SERVER_STOP_EVENT = None
LAST_CLIENT_SEEN = 0.0
DIRECT_CLOSING = False


SERVER_METRICS = ServerMetrics()


def _bind_host():
    """Host de escuta; mantém loopback por padrão e só abre LAN por opt-in."""
    value = os.environ.get("AUTORIP_BIND_HOST", "127.0.0.1").strip()
    return value or "127.0.0.1"


def _allowed_hosts(bind_host):
    configured = os.environ.get("AUTORIP_ALLOWED_HOSTS", "").split(",")
    values = {item.strip().lower().rstrip(".") for item in configured if item.strip()}
    if not values:
        values = {"127.0.0.1", "localhost"}
    if bind_host not in ("0.0.0.0", "::"):
        values.add(bind_host.lower().rstrip("."))
    return values


def _mobile_connection_url():
    """URL QR somente para IPv4 privado/link-local que o listener realmente aceita."""
    bind_host = _bind_host().strip().lower().rstrip(".")
    public_host = os.environ.get("AUTORIP_PUBLIC_HOST", "").strip()
    candidate = public_host or bind_host
    try:
        address = ipaddress.IPv4Address(candidate)
        bound = ipaddress.IPv4Address(bind_host)
    except ipaddress.AddressValueError:
        return None
    if address.is_loopback or address.is_unspecified or not (address.is_private or address.is_link_local):
        return None
    if not bound.is_unspecified and (bound.is_loopback or bound != address):
        return None
    if address.compressed.lower() not in _allowed_hosts(bind_host):
        return None
    if HTTP_SERVER is None:
        return None
    port = int(HTTP_SERVER.server_address[1])
    if not 1 <= port <= 65535:
        return None
    return f"http://{address.compressed}:{port}/"


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def handle_one_request(self):
        """Lê a linha inicial com o mesmo prazo total aplicado aos cabeçalhos.

        A implementação da biblioteca padrão lê a request-line antes de chamar
        ``parse_request``. Sem este wrapper, um cliente que envia um byte por
        vez poderia manter uma thread ocupada pelo timeout amplo do socket,
        contornando o deadline de cabeçalhos abaixo.
        """
        reader = _DeadlineHeaderReader(self.rfile, self.connection,
                                       time.monotonic() + REQUEST_HEADER_TIMEOUT_SECONDS)
        self.rfile = reader
        try:
            self.raw_requestline = reader.readline(65537)
        except socket.timeout:
            self.close_connection = True
            SERVER_METRICS.header_timeout()
            return
        finally:
            self.rfile = reader.raw
        if len(self.raw_requestline) > 65536:
            self.requestline = ''
            self.request_version = ''
            self.command = ''
            self.send_error(414, "Request-URI Too Long")
            return
        if not self.raw_requestline:
            self.close_connection = True
            return
        if not self.parse_request():
            return
        mname = 'do_' + self.command
        if not hasattr(self, mname):
            self.send_error(501, "Unsupported method (%r)" % self.command)
            return
        method = getattr(self, mname)
        method()
        self.wfile.flush()

    def parse_request(self):
        # parse_request() já consumiu a linha inicial em handle_one_request.
        # Para os cabeçalhos, ler um byte por vez permite reaplicar o restante
        # do deadline a cada chamada ao BufferedReader; um timeout fixo no
        # socket seria renovado indefinidamente por um cliente trickle.
        reader = _DeadlineHeaderReader(self.rfile, self.connection,
                                       time.monotonic() + REQUEST_HEADER_TIMEOUT_SECONDS)
        self.rfile = reader
        try:
            if not super().parse_request():
                return False
            _validate_request_headers(self.headers)
        except socket.timeout:
            self.close_connection = True
            SERVER_METRICS.header_timeout()
            return False
        except ValueError as exc:
            self.close_connection = True
            self.send_error(431, "Request Header Fields Too Large", str(exc))
            return False
        finally:
            self.rfile = reader.raw
        return True

    def setup(self):
        super().setup()
        self.connection.settimeout(180)

    def _send(self, code, body, ctype="application/json", *, conditional=False,
              etag=None, cache="no-store", headers=None):
        reader = self.rfile
        if isinstance(reader, _RequestBody) and reader.remaining:
            if not reader.drain(MAX_DRAIN_BYTES):
                self.close_connection = True
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body, separators=(",", ":") if conditional else None).encode()
        if etag is not None and not (self.command == "GET" and code == 200):
            etag = None
        if etag is None and conditional and self.command == "GET" and code == 200:
            etag = '"' + hashlib.sha256(body).hexdigest() + '"'
        if etag is not None:
            if self.headers.get("If-None-Match", "").strip() == etag:
                code = 304
        self.send_response(code); self.send_header("Content-Type", ctype)
        if code != 304:
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        if etag is not None:
            self.send_header("ETag", etag)
            self.send_header("Vary", "X-Token")
        for header, value in (headers or {}).items():
            self.send_header(header, value)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        SERVER_METRICS.response(code)
        if code != 304:
            self.wfile.write(body)

    def _auth(self):
        incoming = self.headers.get("X-Token", "")
        with APP.lock:
            # Tokens aleatórios de 256 bits: consulta hash evita varrer/copiar
            # todas as sessões a cada polling de cada telefone.
            if bool(incoming) and incoming in APP.tokens:
                return True
        accounts = getattr(APP, "accounts", None)
        return accounts is not None and accounts.resolve(incoming) is not None

    def _host_allowed(self):
        """Aceita apenas hosts explicitamente autorizados e a porta real."""
        try:
            parsed = urlparse("//" + self.headers.get("Host", ""))
            allowed = _allowed_hosts(_bind_host())
            mobile = getattr(APP, "mobile_access", None)
            if mobile is not None:
                allowed.update(mobile.allowed_hosts())
            return (parsed.hostname and parsed.hostname.lower().rstrip(".") in allowed
                    and parsed.port == self.server.server_address[1]
                    and not parsed.username and not parsed.password
                    and not parsed.path and not parsed.query and not parsed.fragment)
        except ValueError:
            return False

    def _origin_allowed(self):
        origin = self.headers.get("Origin")
        fetch_site = self.headers.get("Sec-Fetch-Site")
        if fetch_site and fetch_site not in ("same-origin", "none"):
            return False
        if not origin:
            return True  # clientes locais fora do navegador nao enviam Origin
        parsed = urlparse(origin)
        host = self.headers.get("Host", "")
        return parsed.scheme == "http" and parsed.netloc == host and not parsed.username and not parsed.password

    def _json(self, max_bytes=MAX_JSON_BYTES):
        raw_length = self.headers.get("Content-Length", "0")
        if not _is_ascii_decimal(raw_length):
            raise ValueError("Content-Length inválido.")
        length = int(raw_length)
        if length > max_bytes:
            raise OverflowError(f"Corpo JSON acima do limite de {max_bytes} bytes.")
        data = self.rfile.read(length)
        if len(data) != length:
            raise ValueError("Corpo da requisição incompleto.")
        return parse_json_object(data)

    def _settings_public(self):
        with APP.settings_lock:
            result = asdict(APP.s)
        result["_secret_configured"] = {key: bool(result.get(key)) for key in SECRET_FIELDS}
        folder_keys = ("hot_folder", "output_folder", "printed_folder", "done_folder", "error_folder", "temp_folder")
        folder_status = {}
        for key in folder_keys:
            folder = result.get(key)
            if key == "temp_folder" and not folder:
                folder = result.get("output_folder")
            if not folder:
                folder_status[key] = "empty"
            elif not os.path.lexists(folder):
                folder_status[key] = "missing"
            elif not os.path.isdir(folder):
                folder_status[key] = "not_directory"
            else:
                folder_status[key] = "ok"
        result["_folder_status"] = folder_status
        result["_icc_problem"] = icc_profiles.problem(result["icc_path"]) if result["icc_path"] else ""
        result["_defaults"] = {key: getattr(FACTORY_SETTINGS, key) for key in FACTORY_KEYS}
        result["_local"] = self._is_loopback_client()
        for key in SECRET_FIELDS:
            result[key] = ""
        result["ai_accounts"] = ai_accounts.public(result["ai_accounts"])
        result["_ai_catalog"] = ai_accounts.catalog()
        result["_google_drive"] = cloud_drive.suggestions()
        with APP.lock:
            result["_sessions"] = APP.tokens.active_count() + APP.accounts.session_count()
            result["_active"] = APP.tokens.active_count() + APP.accounts.active_count()
        result["_account"] = APP.accounts.current()
        result["_accounts"] = APP.accounts.names()
        return result

    def _mobile_manager(self):
        with APP.mobile_access_lock:
            if APP.mobile_access is None:
                APP.mobile_access = MobileAccess(self.server, H)
            return APP.mobile_access

    def _login_limited(self):
        now = time.monotonic()
        ip = self.client_address[0]
        with APP.lock:
            attempts, blocked_until = APP.login_attempts.get(ip, ([], 0.0))
            attempts = [timestamp for timestamp in attempts if now - timestamp < 60]
            if blocked_until > now:
                APP.login_attempts[ip] = (attempts, blocked_until)
                return True
            if attempts:
                APP.login_attempts[ip] = (attempts, 0.0)
            else:
                APP.login_attempts.pop(ip, None)    # IP sem tentativas recentes não ocupa memória
            return len(attempts) >= 5

    def _record_login(self, success):
        ip = self.client_address[0]
        now = time.monotonic()
        with APP.lock:
            attempts, _ = APP.login_attempts.get(ip, ([], 0.0))
            attempts = [timestamp for timestamp in attempts if now - timestamp < 60]
            if success:
                APP.login_attempts.pop(ip, None)
            else:
                attempts.append(now)
                APP.login_attempts[ip] = (attempts, now + 60 if len(attempts) >= 5 else 0.0)
                if len(APP.login_attempts) > MAX_LOGIN_TRACKED_IPS:
                    # Muitos IPs: descarta os que já não estão bloqueados nem têm
                    # tentativa no último minuto; o bloqueio ativo é mantido.
                    for other, (times, until) in list(APP.login_attempts.items()):
                        if until <= now and not any(now - stamp < 60 for stamp in times):
                            del APP.login_attempts[other]
                    # Rajada de muitos IPs ao mesmo tempo: teto rígido. Saem primeiro
                    # os não bloqueados com a tentativa mais antiga; o IP atual fica.
                    excess = len(APP.login_attempts) - MAX_LOGIN_TRACKED_IPS
                    if excess > 0:
                        ranked = sorted((key for key in APP.login_attempts if key != ip),
                                        key=lambda key: (APP.login_attempts[key][1] > now,
                                                         max(APP.login_attempts[key][0], default=0.0)))
                        for other in ranked[:excess]:
                            del APP.login_attempts[other]

    def _is_loopback_client(self):
        return is_loopback_host(self.client_address[0])

    def _confirm_current(self, data):
        """Pede a senha de quem está logado antes de mexer em contas.

        Uma sessão aberta (celular esquecido, foto do QR) não basta para trocar
        senhas nem cadastrar ou remover contas. Conta sem senha só muda contas
        no próprio computador. Devolve True quando a senha
        confere; senão já respondeu com o erro e devolve False.
        """
        current = APP.accounts.current()
        if not current:
            self._send(403, {"error": "Entre com uma conta para fazer isso."})
            return False
        if not APP.accounts.has_password(current) and not self._is_loopback_client():
            # Conta sem senha não tem o que confirmar: aí mudar contas só no próprio computador.
            self._send(403, {"error": "A sua conta não tem senha: mude as contas pelo computador do AutoRIP."})
            return False
        if self._login_limited():
            self._send(429, {"error": "muitas tentativas; aguarde um minuto"})
            return False
        ok = APP.accounts.verify(current, data.get("current", "")) is not None
        self._record_login(ok)
        if not ok:
            # 403, não 401: 401 trancaria o painel por causa de uma senha digitada errada.
            self._send(403, {"error": "Confirme com a sua senha atual."})
        return ok

    def _post_account_auto(self, u):
        accounts = APP.accounts
        # O computador do AutoRIP continua logado entre aberturas do programa:
        # a conta salva em accounts.json vale para quem está na própria máquina.
        # Aparelhos da rede entram pelo QR (sessão embutida) ou com a senha.
        if not self._is_loopback_client():
            return self._send(403, {"error": "Disponível apenas no computador do AutoRIP."})
        self._json(max_bytes=1024)
        token = accounts.issue(pc=True)
        if token is None:
            return self._send(401, {"error": "login"})
        return self._send(200, {"token": token, "account": accounts.current()})

    def _post_account_login(self, u):
        accounts = APP.accounts
        if self._login_limited(): return self._send(429, {"error": "muitas tentativas; aguarde um minuto"})
        data = self._json(max_bytes=8192)
        name = accounts.verify(data.get("name", ""), data.get("password", ""))
        self._record_login(name is not None)
        if name is None:
            return self._send(401, {"error": "conta ou senha incorreta"})
        if not accounts.has_password(name) and not self._is_loopback_client():
            # Conta sem senha: pela rede só entra pelo QR do celular, nunca só com o nome.
            return self._send(403, {"error": "Esta conta não tem senha: entre pelo computador do AutoRIP "
                                             "ou pelo QR do celular."})
        with APP.lock:
            APP.tokens.clear()          # quem entrou com a senha antiga do painel sai junto
        token = accounts.login(name, pc=self._is_loopback_client())
        APP.log(f"Conta: {name} entrou")
        return self._send(200, {"token": token, "account": name})

    def _post_account_create(self, u):
        accounts = APP.accounts
        data = self._json(max_bytes=8192)
        first = not accounts.has_accounts()
        if not self._auth():
            if not first:
                return self._send(401, {"error": "Entre com uma conta para cadastrar outra."})
            if accounts.load_error and not self._is_loopback_client():
                # accounts.json corrompido: "primeiro acesso" só no próprio computador,
                # para ninguém na rede tomar a estação enquanto as contas estão perdidas.
                return self._send(403, {"error": "As contas do AutoRIP precisam de atenção no computador do AutoRIP."})
            if APP.has_pass() and not self._is_loopback_client():
                # Instalação que já tinha senha do painel: pela rede, a primeira conta
                # exige essa senha. No próprio computador ela é opcional.
                if self._login_limited(): return self._send(429, {"error": "muitas tentativas; aguarde um minuto"})
                legacy = data.get("panel_password", "")
                ok = isinstance(legacy, str) and len(legacy) <= MAX_PASSWORD_LENGTH and APP.check_pass(legacy)
                self._record_login(ok)
                if not ok:
                    return self._send(401, {"error": "Informe a senha atual do painel para criar a primeira conta."})
        elif not first:
            if not self._confirm_current(data):
                return None
        name = accounts.create(data.get("name"), data.get("password"))
        APP.log(f"Conta criada: {name}")
        result = {"ok": True, "account": name, "accounts": accounts.names()}
        if first:
            with APP.lock:
                APP.tokens.clear()
            result["token"] = accounts.login(name, pc=self._is_loopback_client())
        return self._send(200, result)

    def _post_account_logout(self, u):
        accounts = APP.accounts
        self._json(max_bytes=1024)
        previous = accounts.logout()
        with APP.lock:
            APP.tokens.clear()
        APP.log(f"Conta: {previous} saiu" if previous else "Conta: sessão encerrada")
        return self._send(200, {"ok": True})

    def _post_account_disconnect_others(self, u):
        accounts = APP.accounts
        # Celular perdido ou emprestado: derruba os outros aparelhos sem
        # deslogar quem clicou (nem trocar a conta do computador).
        self._json(max_bytes=1024)
        incoming = self.headers.get("X-Token", "")
        removed = accounts.revoke_others(incoming)
        with APP.lock:
            removed += APP.tokens.keep_only(incoming)
        who = accounts.current()
        APP.log(f"Conta: {who or 'painel'} desconectou {removed} outro(s) aparelho(s)")
        return self._send(200, {"ok": True, "removed": removed})

    def _post_account_password(self, u):
        accounts = APP.accounts
        data = self._json(max_bytes=8192)
        current = accounts.current()
        target = data.get("name") or current
        if not isinstance(target, str) or not target:
            raise ValueError("Informe a conta.")
        # Compara pelo nome cadastrado (mesma normalização de set_password): um
        # caractere invisível ou espaço a mais não pode pular a senha atual.
        target = accounts.canonical(target)
        if target is None:
            raise ValueError("Conta não encontrada.")
        # Sempre a senha de quem está logado, também para redefinir a senha
        # esquecida de outra conta: sem isso, uma sessão aberta num celular
        # esquecido trocaria a senha de qualquer conta e entraria nela.
        if not self._confirm_current(data):
            return None
        name = accounts.set_password(target, data.get("new"))
        removed = 0
        if name == current:
            # Trocou a própria senha: os outros aparelhos saem (quem trocou continua).
            incoming = self.headers.get("X-Token", "")
            removed = accounts.revoke_others(incoming)
            with APP.lock:
                removed += APP.tokens.keep_only(incoming)
        APP.log(f"Conta: senha de {name} trocada" + (f" por {current}" if current != name else "")
                + (f"; {removed} outro(s) aparelho(s) desconectado(s)" if removed else ""))
        return self._send(200, {"ok": True, "account": name, "removed": removed})

    def _post_account_remove(self, u):
        accounts = APP.accounts
        data = self._json(max_bytes=8192)
        if not self._confirm_current(data):
            return None
        accounts.remove(data.get("name"))
        return self._send(200, {"ok": True, "accounts": accounts.names()})

    def _issue_token(self):
        token = secrets.token_hex(32)
        with APP.lock:
            APP.tokens.add(token)
        return token

    def _save_request_body(self, path, maximum=None):
        raw_length = self.headers.get("Content-Length", "0")
        if not _is_ascii_decimal(raw_length):
            raise ValueError("Content-Length inválido.")
        length = int(raw_length)
        if length <= 0:
            raise ValueError("O arquivo enviado está vazio.")
        if maximum is not None and length > maximum:
            raise OverflowError(f"O arquivo excede o limite de {maximum // (1024 * 1024)} MiB.")
        remaining = length
        with open(path, "xb") as target:
            while remaining:
                chunk = self.rfile.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise ValueError("Upload incompleto.")
                target.write(chunk)
                remaining -= len(chunk)
            target.flush()
            os.fsync(target.fileno())
        return length

    def do_GET(self):
        """Erro inesperado vira resposta JSON, nunca conexão derrubada sem resposta."""
        SERVER_METRICS.begin()
        try:
            return self._do_get()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            SERVER_METRICS.client_disconnect()
            self.close_connection = True
        except FileNotFoundError:
            return self._send(404, {"error": "não encontrado"})
        except (ValueError, OverflowError) as exc:
            return self._send(400, {"error": str(exc)[:300]})
        except Exception as exc:
            SERVER_METRICS.internal_error()
            if APP is not None:
                APP.log(f"Painel: falha em GET {urlparse(self.path).path} ({type(exc).__name__})")
            traceback.print_exc()
            return self._send(500, {"error": operator_os_error(exc) or "Falha interna; veja o log do AutoRIP."})
        finally:
            SERVER_METRICS.end()

    def _get_state(self, u):
        global LAST_CLIENT_SEEN
        LAST_CLIENT_SEEN = time.monotonic()
        if not self._auth():
            # Mantem o monitor do browser vivo na tela de login, sem expor
            # filas, nomes de artes, logs ou caminhos de producao.
            return self._send(200, dict(version=__version__, instance=INSTANCE_ID, has_pass=APP.has_pass(),
                                        brand="AutoRIP", has_logo=False, locked=True,
                                        has_accounts=APP.accounts.has_accounts(),
                                        accounts=APP.accounts.names(),
                                        accounts_error=APP.accounts.load_error))
        with APP.lock:
            jobs = [dict(job) for job in APP._retained_jobs(MAX_STATE_HISTORY)]
            positions = {item[0]["id"]: index for index, item in enumerate(APP._waiting_items(), 1)}
            for job in jobs:
                if job.get("id") in positions:
                    job["position"] = positions[job["id"]]
            queue_used = APP._queue_used()
            queue_preparing = len(APP._admission_reservations)
            queue_eta = APP._queue_eta(jobs, len(positions))
            logs = list(APP.log_lines[-60:])
        with APP.settings_lock:
            auto = APP.auto
            settings = APP.s
            icc = os.path.basename(settings.icc_path) if settings.icc_path else "(sem perfil ICC — conversão genérica)"
            if APP.rip.icc_error:
                icc += " — erro ao carregar"
            brand = settings.brand_name
            offline = settings.offline_mode
            hot_folder = settings.hot_folder
            output_folder = settings.output_folder
            sale_price, sound_alerts = settings.sale_price_per_m, settings.sound_alerts
            sale_minimum = settings.sale_minimum
            print_speed, mirrored = settings.print_speed_m_h, settings.mirror
            phone_ok = settings.mobile_enabled
            icc_ok = bool(settings.icc_path) and not APP.rip.icc_error
            printexp_tcp_ready = bool(settings.printexp_tcp_send and settings.printexp_host)
            brand_path = os.path.join(APP.home, "brand")
            brand_dir = os.path.realpath(brand_path)
            logo_path = os.path.join(brand_dir, "logo.png")
            has_logo = (not os.path.islink(brand_path) and not os.path.islink(logo_path)
                        and os.path.isfile(logo_path)
                        and os.path.commonpath((os.path.realpath(APP.home), brand_dir)) == os.path.realpath(APP.home))
        disk_low = APP.disk_warning()
        try:
            pending = APP._outbox_counter.count(APP.home)
        except Exception:
            pending = -1
        return self._send(200, dict(version=__version__, auto=auto, has_pass=APP.has_pass(),
                                    jobs=jobs, log=logs, hot_folder=hot_folder, output_folder=output_folder,
                                    hot_folder_drive=cloud_drive.is_drive_path(hot_folder),
                                    icc=icc, brand=brand, offline=offline, pending=pending, has_logo=has_logo,
                                    queue_used=queue_used, queue_limit=MAX_PENDING_JOBS, queue_eta=queue_eta,
                                    queue_preparing=queue_preparing, printexp_tcp=printexp_tcp_ready, disk_low=disk_low,
                                    unsupported=APP.unsupported_files[:20],
                                    hot_subfolders=APP.hot_subfolders[:20], queue_done=APP.queue_done,
                                    film_roll=APP.film_roll.status(), sale_price=sale_price, sale_minimum=sale_minimum, sound=sound_alerts, print_speed=print_speed, mirrored=mirrored,
                                    first_steps=APP.first_steps.status(icc_ok=icc_ok, phone_ok=phone_ok),
                                    folder_problems=APP.folder_problems, config_notice=APP.config_notice,
                                    ai_providers=getattr(APP,"ai_provider_summary",[]),
                                    account=APP.accounts.current(), accounts=APP.accounts.names(),
                                    update=APP.update_summary()),
                      conditional=True)

    def _get_prints(self, u):
        return self._send(200, APP.list_prints(), conditional=True)

    def _get_prints_ink(self, u):
        name = parse_qs(u.query).get("name", [""])[0]
        try:
            return self._send(200, APP.ink_estimate(name))
        except FileNotFoundError:
            return self._send(404, {"error": "PRT não encontrado na fila."})
        except (OSError, ValueError) as exc:
            return self._send(400, {"error": f"Não foi possível ler o PRT: {exc}"})

    def _get_prints_preview(self, u):
        query = parse_qs(u.query)
        try:
            render, options = APP.prt_preview(query.get("name", [""])[0], query.get("layer", ["tudo"])[0])
            return self._send(200, render(*options), "image/png")
        except FileNotFoundError:
            return self._send(404, {"error": "PRT não encontrado na fila."})
        except (OSError, ValueError) as exc:
            return self._send(400, {"error": f"Não foi possível mostrar o PRT: {exc}"})

    def _get_prints_storage(self, u):
        try:
            days = int(parse_qs(u.query).get("days", ["7"])[0])
        except ValueError:
            days = 0
        if not 1 <= days <= 3650:
            return self._send(400, {"error": "Informe de quantos dias para trás."})
        return self._send(200, APP.printed_storage(days))

    def _get_report(self, u):
        query = parse_qs(u.query)
        month = query.get("month", [""])[0]
        day = month or query.get("day", [time.strftime("%Y-%m-%d")])[0]
        group = query.get("by", [""])[0]
        by_art = group in ("arte", "cliente")
        try:
            if by_art:
                with APP.settings_lock:
                    price, sale = APP.s.film_price_per_m2, APP.s.sale_price_per_m
                build = report.arts_csv if group == "arte" else report.customers_csv
                body = build(APP.home, day, price, sale).encode("utf-8")
            else:
                body = (report.month_csv if month else report.day_csv)(APP.home, day).encode("utf-8")
            # Sem ?day= vale o dia do computador do AutoRIP (o mesmo que grava o relatório),
            # não o do celular: o nome do arquivo diz qual dia veio.
            return self._send(200, body, "text/csv; charset=utf-8",
                              headers={"Content-Disposition": f'attachment; filename="autorip-{dict(arte="artes-", cliente="clientes-").get(group, "")}{day}.csv"'})
        except (ValueError, OSError) as exc:
            return self._send(400, {"error": str(exc)})

    def _post_art_preview(self, u):
        data = self._json(max_bytes=8192)
        chosen = art_tools.options(data) if data.get("after") is True else None
        try:
            return self._send(200, APP.preview_art(data.get("name"), data.get("where"), chosen), "image/png")
        except OSError as exc:
            return self._art_problem(exc)

    def _post_art_adjust(self, u):
        data = self._json(max_bytes=8192)
        try:
            return self._send(200, {"ok": True, **APP.adjust_art(data.get("name"), data.get("where"), art_tools.options(data))})
        except InsufficientStorageError:
            raise
        except OSError as exc:
            return self._art_problem(exc)

    def _art_problem(self, exc):
        if isinstance(exc, FileNotFoundError):
            return self._send(404, {"error": "Essa arte não está mais na pasta; atualize a lista."})
        return self._send(400, {"error": "Não foi possível abrir esta arte. O arquivo pode estar incompleto."})

    def _get_customers(self, u):
        query = parse_qs(u.query)
        period = query.get("month", [""])[0] or query.get("day", [time.strftime("%Y-%m-%d")])[0]
        with APP.settings_lock:
            sale = APP.s.sale_price_per_m
        try:
            found = report.customers(APP.home, period)
        except (ValueError, OSError) as exc:
            return self._send(400, {"error": str(exc)})
        for entry in found:
            entry["value"] = round(entry["meters"] * sale, 2) if sale > 0 else None
            entry["meters"] = round(entry["meters"], 2)
            del entry["area"]
        return self._send(200, {"period": period, "customers": found})

    def _get_backup(self, u):
        with io.BytesIO() as output:
            backup.write(output, APP.home, APP.backup_settings(), __version__)
            body = output.getvalue()
        return self._send(200, body, "application/zip", headers={
            "Content-Disposition": f'attachment; filename="{backup.file_name()}"'})

    def _post_backup_restore(self, u):
        length = self.headers.get("Content-Length", "0")
        if not _is_ascii_decimal(length) or int(length) <= 0:
            raise ValueError("O arquivo da cópia está vazio.")
        if int(length) > backup.MAX_UPLOAD_BYTES:
            raise OverflowError("A cópia de segurança passa de 200 MB.")
        with tempfile.TemporaryFile() as received:
            left = int(length)
            while left:
                chunk = self.rfile.read(min(left, 1024 * 1024))
                if not chunk:
                    raise ValueError("O envio da cópia parou no meio. Tente de novo.")
                received.write(chunk)
                left -= len(chunk)
            received.seek(0)
            return self._send(200, {"ok": True, **APP.restore_backup(received)})

    def _get_diagnostics(self, u):
        body = json.dumps(APP.diagnostics(), ensure_ascii=False, indent=2, default=str).encode("utf-8")
        return self._send(200, body, "application/json; charset=utf-8", headers={
            "Content-Disposition": f'attachment; filename="autorip-diagnostico-{time.strftime("%Y-%m-%d-%H%M")}.json"'})

    def _get_log(self, u):
        """Registro completo guardado em disco, com data, para procurar o que houve em outro dia."""
        return self._send(200, APP.events.text().encode("utf-8"), "text/plain; charset=utf-8", headers={
            "Content-Disposition": f'attachment; filename="autorip-registro-{time.strftime("%Y-%m-%d")}.txt"'})

    def _get_report_summary(self, u):
        query = parse_qs(u.query)
        month = query.get("month", [""])[0]
        try:
            summary = (report.month_summary(APP.home, month) if month
                       else report.day_summary(APP.home, query.get("day", [time.strftime("%Y-%m-%d")])[0]))
            with APP.settings_lock:
                price, sale = APP.s.film_price_per_m2, APP.s.sale_price_per_m
                margins_m = (APP.s.margin_top_in + APP.s.margin_bottom_in) * .0254
            if sale > 0:
                summary["sale_value"] = round(summary["film_m"] * sale, 2)
            # O rolo anda também nas margens de cada PRT; a área (m²) e a cobrança contam só a arte.
            for counts in (summary, *summary["by_account"].values()):
                counts["film_m"] = round(counts["film_m"] + counts["printed"] * margins_m, 2)
            if price > 0:
                summary["film_cost"] = round(summary["film_m2"] * price, 2)
            return self._send(200, summary)
        except (ValueError, OSError) as exc:
            return self._send(400, {"error": str(exc)})

    def _get_prints_history(self, u):
        return self._send(200, APP.list_printed(query=parse_qs(u.query).get("q", [""])[0]), conditional=True)

    def _get_done_files(self, u):
        return self._send(200, APP.list_done_files(query=parse_qs(u.query).get("q", [""])[0]), conditional=True)

    def _get_error_files(self, u):
        return self._send(200, APP.list_error_files(), conditional=True)

    def _get_layout_last(self, u):
        return self._send(200, APP.last_sheet())

    def _get_hot_files(self, u):
        return self._send(200, APP.list_hot_files(), conditional=True)

    def _get_thumb(self, u):
        q = parse_qs(u.query); jid = os.path.basename(q.get("id", [""])[0]); nm = os.path.basename(q.get("name", [""])[0])
        thumbs_path = os.path.join(APP.home, "thumbs")
        if os.path.islink(thumbs_path):
            return self._send(404, {})
        thumbs_root = os.path.realpath(thumbs_path)
        f = os.path.join(thumbs_root, "by_name", nm + ".jpg") if nm else os.path.join(thumbs_root, jid + ".jpg")
        try:
            inside = os.path.commonpath((thumbs_root, os.path.realpath(f))) == thumbs_root
            valid = inside and not os.path.islink(f) and os.path.isfile(f) and os.path.getsize(f) <= 10 * 1024 * 1024
            return self._send(200, _read_binary_file(f), "image/jpeg") if valid else self._send(404, {})
        except (OSError, ValueError):
            return self._send(404, {})

    def _get_brand_logo(self, u):
        brand_path = os.path.join(APP.home, "brand")
        brand_dir = os.path.realpath(brand_path)
        home_real = os.path.realpath(APP.home)
        if os.path.islink(brand_path) or os.path.commonpath((home_real, brand_dir)) != home_real:
            return self._send(404, {})
        f = os.path.join(brand_dir, "logo.png")
        if not os.path.islink(f) and os.path.isfile(f) and os.path.realpath(f) == os.path.join(brand_dir, "logo.png"):
            data = _read_binary_file(f, MAX_BRAND_LOGO_BYTES)
            return self._send(200, data, "image/png") if data is not None else self._send(404, {})
        return self._send(404, {})

    def _get_settings(self, u):
        return self._send(200, self._settings_public())

    def _get_icc(self, u):
        with APP.settings_lock:
            current = APP.s.icc_path
        return self._send(200, {"profiles": icc_profiles.available(APP.home, current), "current": current})

    def _post_icc(self, u):
        length = self.headers.get("Content-Length", "0")
        if not _is_ascii_decimal(length) or int(length) <= 0:
            raise ValueError("O arquivo do perfil está vazio.")
        if int(length) > icc_profiles.MAX_ICC_BYTES:
            raise OverflowError("Perfil ICC acima de 32 MB.")
        data = self.rfile.read(int(length))
        if len(data) != int(length):
            raise ValueError("O envio do perfil parou no meio. Tente de novo.")
        path, name = icc_profiles.store(APP.home, parse_qs(u.query).get("name", [""])[0], data)
        return self._send(200, {"ok": True, "path": path, "name": name})

    def _integration_settings(self, data):
        """As Configurações salvas com o que está digitado na tela, sem gravar nada."""
        with APP.settings_lock:
            candidate = Settings(**asdict(APP.s))
        for key in INTEGRATION_FIELDS:
            value = data.get(key, "")
            if not isinstance(value, str) or len(value) > 4096:
                raise ValueError("Dados da integração inválidos.")
            if key in data and not (key in SECRET_FIELDS and not value):       # segredo em branco: vale o já salvo
                setattr(candidate, key, value)
        integration_check.tidy(candidate).validate()
        # O token salvo só vai ao endereço em que foi salvo; para outro, a pessoa digita de novo.
        if not data.get("jira_token") and urlsplit(candidate.jira_url).netloc != urlsplit(APP.s.jira_url).netloc:
            candidate.jira_token = ""
        return candidate

    def _post_integrations_check(self, u):
        data = self._json(max_bytes=64 * 1024)
        service = data.get("service")
        settings = self._integration_settings(data)
        try:
            if data.get("lists") is True:
                if settings.offline_mode:
                    raise ValueError("O Modo offline está ligado. Desligue em Rede e salve para usar integrações.")
                found = integration_check.trello_lists(settings)
                return self._send(200, {"ok": True, "lists": [{"id": code, "name": name} for code, name in found]})
            return self._send(200, {"ok": True, "message": integration_check.check(settings, service)})
        except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as exc:
            name = integration_check.SERVICES.get(service, "O serviço")
            return self._send(502, {"error": integration_check.reason(name, exc)})

    def _get_folders(self, u):
        if not self._is_loopback_client():
            return self._send(403, {"error": "Escolher pasta só funciona no computador do AutoRIP."})
        return self._send(200, folder_browser.listing(parse_qs(u.query).get("path", [""])[0]))

    def _post_folders(self, u):
        data = self._json(max_bytes=8192)
        if not self._is_loopback_client():
            return self._send(403, {"error": "Criar pasta só funciona no computador do AutoRIP."})
        return self._send(200, {"ok": True, "path": folder_browser.create(data.get("parent"), data.get("name", ""))})

    def _get_printexp_network(self, u):
        try:
            return self._send(200, {"local_ipv4s": printexp_network.local_ipv4s()})
        except OSError:
            return self._send(503, {"error": "Consulta de IPv4 indisponível; use configuração manual."})

    def _get_mobile_access(self, u):
        manager = self._mobile_manager()
        url = manager.url() or _mobile_connection_url()
        return self._send(200, {"interfaces": manager.interfaces(), "url": url,
                                "enabled": bool(url), "can_disable": manager.server is not None,
                                "selected_host": APP.s.mobile_host, "port": manager.primary.server_address[1]})

    def _get_mobile_qr(self, u):
        manager = getattr(APP, "mobile_access", None)
        url = (manager.url() if manager is not None else None) or _mobile_connection_url()
        if not url:
            return self._send(409, {"error": "Ative o acesso pela rede local neste diálogo e escolha o IPv4 do computador."})
        image = io.BytesIO()
        pairing = APP.accounts.issue(pending=True)
        # O celular que lê o QR entra direto na conta logada no PC; o texto
        # exibido no diálogo continua sem a sessão.
        target = f"{url}#pair={pairing}" if pairing else url
        segno.make_qr(target, error="M").save(image, kind="svg", scale=7, border=4)
        return self._send(200, {"url": url, "svg": image.getvalue().decode("utf-8"), "paired": bool(pairing)})

    GET_ROUTES = {
        "/api/state": _get_state,
        "/api/prints": _get_prints,
        "/api/prints/ink": _get_prints_ink,
        "/api/prints/preview": _get_prints_preview,
        "/api/prints/storage": _get_prints_storage,
        "/api/report": _get_report,
        "/api/diagnostics": _get_diagnostics,
        "/api/log": _get_log,
        "/api/report/summary": _get_report_summary,
        "/api/prints/history": _get_prints_history,
        "/api/done-files": _get_done_files,
        "/api/error-files": _get_error_files,
        "/api/hot-files": _get_hot_files,
        "/api/layout/last": _get_layout_last,
        "/api/thumb": _get_thumb,
        "/api/brand-logo": _get_brand_logo,
        "/api/settings": _get_settings,
        "/api/customers": _get_customers,
        "/api/backup": _get_backup,
        "/api/icc": _get_icc,
        "/api/folders": _get_folders,
        "/api/printexp/network": _get_printexp_network,
        "/api/mobile/access": _get_mobile_access,
        "/api/mobile/qr": _get_mobile_qr,
    }
    # Toda rota exige sessão, salvo as listadas aqui.
    PUBLIC_GET = frozenset(("/api/state", "/api/brand-logo"))

    def _do_get(self):
        if not self._host_allowed():
            return self._send(403, {"error": "host local não autorizado"})
        u = urlparse(self.path)
        asset = _ui_asset(u.path)
        if asset is not None:
            if asset is False:
                return self._send(404, {"error": "não encontrado"})
            data, ctype, etag = asset
            # Ativos do pacote são imutáveis durante a execução: a memória evita
            # reler o disco e o ETag permite ao navegador revalidar com 304.
            return self._send(200, data, ctype, etag=etag, cache="no-cache")
        return self._dispatch(u, self.GET_ROUTES, self.PUBLIC_GET)

    def _dispatch(self, u, routes, public):
        handler = routes.get(u.path)
        if handler is None:
            return self._send(404, {"error": "não encontrado"})
        if u.path not in public and not self._auth():
            return self._send(401, {"error": "login"})
        return handler(self, u)

    def do_POST(self):
        SERVER_METRICS.begin()
        raw = self.rfile
        try:
            _validate_request_framing(self.headers)
        except ValueError as exc:
            self.close_connection = True
            return self._send(400, {"error": str(exc)})
        raw_length = self.headers.get("Content-Length", "0")
        try:
            body_length = int(raw_length) if _is_ascii_decimal(raw_length) else 0
        except ValueError:  # Python limita conversões de decimais extremamente longos.
            body_length = MAX_DRAIN_BYTES + 1
        except OverflowError:  # Python limita conversões de decimais extremamente longos.
            body_length = MAX_DRAIN_BYTES + 1
        self.rfile = _RequestBody(raw, body_length, getattr(self, "connection", None))
        try:
            return self._do_post()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # O cliente pode fechar a conexão enquanto uma resposta de upload
            # ou comando ainda está sendo publicada. Isso é esperado em
            # navegadores que cancelam a navegação; não deve gerar traceback.
            SERVER_METRICS.client_disconnect()
            self.close_connection = True
        except socket.timeout:
            # Não deixe um cliente lento reter uma thread ou o lock de upload.
            self.close_connection = True
        finally:
            if self.rfile.incomplete:
                SERVER_METRICS.incomplete_body()
                if self.rfile.premature_eof:
                    SERVER_METRICS.premature_eof_body()
                if self.rfile.timed_out:
                    SERVER_METRICS.body_timeout()
            self.rfile = raw
            SERVER_METRICS.end()

    def _post_mobile_access(self, u):
        data = self._json(max_bytes=4096)
        if type(data.get("enabled")) is not bool:
            raise ValueError("Informe se o acesso pelo celular deve ficar ativo.")
        manager = self._mobile_manager()
        with APP.mobile_access_lock:
            if data["enabled"]:
                previous = manager.host
                manager.enable(data.get("host", ""))
                try:
                    APP.apply_settings({"mobile_enabled": True, "mobile_host": manager.host})
                except BaseException:
                    manager.close()
                    if previous:
                        manager.enable(previous)
                    raise
            else:
                if manager.server is None and _mobile_connection_url():
                    raise ValueError("Esse acesso foi configurado externamente. Ajuste o host de inicialização para desativá-lo.")
                APP.apply_settings({"mobile_enabled": False})
                manager.close()
        return self._send(200, {"url": manager.url(), "enabled": bool(manager.url())})

    def _post_printexp_network(self, u):
        data = self._json(max_bytes=2048)
        if not APP.printexp_network_lock.acquire(blocking=False):
            return self._send(429, {"error": "Uma verificação de rede está em andamento; aguarde."})
        try:
            if u.path.endswith("/discover"):
                return self._send(200, {"receivers": printexp_network.discover_receivers()})
            return self._send(200, printexp_network.check_connection(data.get("host"), data.get("port")))
        finally:
            APP.printexp_network_lock.release()

    def _post_layout_plan(self, u):
        if not APP._layout_lock.acquire(blocking=False):
            return self._send(429, {"error": "Um planejamento está em andamento; aguarde."})
        try:
            result = APP.plan_layout(self._json(max_bytes=65536))
        finally:
            APP._layout_lock.release()
        return self._send(200, result)

    def _post_prints_clean(self, u):
        return self._send(200, APP.clean_old_printed(self._json(max_bytes=2048).get("days")))

    def _post_hot_files_remove(self, u):
        return self._send(200, APP.remove_hot_file(self._json(max_bytes=8192).get("name")))

    def _post_layout_fill(self, u):
        if not APP._layout_lock.acquire(blocking=False):
            return self._send(429, {"error": "Um planejamento está em andamento; aguarde."})
        try:
            result = APP.fill_layout(self._json(max_bytes=65536))
        finally:
            APP._layout_lock.release()
        return self._send(200, result)

    def _post_film_roll(self, u):
        meters = self._json(max_bytes=2048).get("meters")
        APP.film_roll.set_left(meters)
        return self._send(200, {"film_roll": APP.film_roll.status()})

    def _post_first_steps_hide(self, u):
        self._json(max_bytes=2048)
        APP.first_steps.finish()
        return self._send(200, {})

    def _post_proof(self, u):
        self._json(max_bytes=2048)
        return self._send(202, APP.enqueue_proof())

    def _post_hot_files_bring(self, u):
        return self._send(200, APP.bring_hot_subfolder(self._json(max_bytes=8192).get("folder")))

    def _post_layout_compose(self, u):
        return self._send(202, APP.compose_layout(self._json(max_bytes=64 * 1024)))

    def _post_auto(self, u):
        on = self._json().get("on")
        if type(on) is not bool: raise ValueError("O estado automático precisa ser booleano.")
        # Persistir a escolha antes de alterar o estado em memoria.
        APP.apply_settings({"auto_mode": on})
        APP.log("Modo automático " + ("LIGADO" if on else "desligado"))
        return self._send(200, {"auto": on})

    def _post_open_folder(self, u):
        if not self._is_loopback_client():
            # Um telefone na rede não abre janelas no computador.
            return self._send(403, {"error": "Disponível apenas no computador do AutoRIP."})
        key = self._json(max_bytes=1024).get("folder")
        if key not in OPENABLE_FOLDERS:
            raise ValueError("Pasta desconhecida.")
        with APP.settings_lock:
            path = getattr(APP.s, key) or (APP.s.output_folder if key == "temp_folder" else "")
        if not path:
            raise ValueError("Pasta não configurada.")
        os.makedirs(path, exist_ok=True)
        open_in_file_manager(path)
        return self._send(200, {"ok": True})

    def _post_update_install(self, u):
        self._json(max_bytes=1024)
        try:
            version = APP.install_update()
        except UpdateBusyError as exc:
            return self._send(409, {"error": str(exc)})
        except FileNotFoundError as exc:
            return self._send(404, {"error": str(exc)})
        except (OSError, RuntimeError) as exc:
            return self._send(500, {"error": operator_os_error(exc) or str(exc)})
        self._send(202, {"ok": True, "version": version,
                         "message": f"Instalando o AutoRIP {version}. O programa fecha e abre de novo sozinho."})
        threading.Thread(target=_close_for_update, daemon=True).start()
        return

    def _post_update_check(self, u):
        self._json(max_bytes=1024)
        if not getattr(sys, "frozen", False):
            return self._send(200, {"ok": True, "update": None,
                                    "message": "Rodando pelo código-fonte: atualize com git pull."})
        with APP.settings_lock:
            if APP.s.offline_mode:
                return self._send(200, {"ok": True, "update": APP.update_summary(),
                                        "message": "Modo offline: a procura de atualização está desligada."})
        threading.Thread(target=APP.check_for_update, kwargs={"force": True, "manual": True}, daemon=True).start()
        return self._send(202, {"ok": True, "update": APP.update_summary(),
                                "message": "Procurando atualização…"})

    def _post_shutdown(self, u):
        self._send(202, {"ok": True, "message": "AutoRIP será encerrado."})
        threading.Thread(target=shutdown_server, daemon=True).start()
        return

    def _post_printexp_send(self, u):
        data = self._json(max_bytes=2048)
        job_id = data.get("id")
        if not isinstance(job_id, str):
            raise ValueError("Informe o trabalho.")
        again = data.get("again")
        if again is not None and not isinstance(again, str):
            raise ValueError("Confirmação de reenvio inválida.")
        try:
            return self._send(200, APP.send_to_printexp(job_id, again=again))
        except AlreadySent as exc:
            return self._send(409, {"error": str(exc), "code": "already_sent", "previous": exc.previous})
        except RuntimeError as exc:
            return self._send(429, {"error": str(exc)})

    def _post_jobs_control(self, u):
        data = self._json(max_bytes=8192)
        job_id, action = data.get("id"), data.get("action")
        if not isinstance(job_id, str) or not isinstance(action, str):
            raise ValueError("O controle precisa informar id e ação.")
        return self._send(200, APP.control_job(job_id, action))

    def _post_jobs_retry(self, u):
        job_id = self._json(max_bytes=2048).get("id")
        if not isinstance(job_id, str):
            raise ValueError("Informe o trabalho.")
        try:
            return self._send(200, APP.retry_job(job_id))
        except FileNotFoundError as exc:
            return self._send(404, {"error": str(exc)})

    def _post_jobs_note(self, u):
        data = self._json(max_bytes=4096)
        job_id = data.get("id")
        if not isinstance(job_id, str) or not job_id:
            raise ValueError("Informe o trabalho.")
        try:
            return self._send(200, APP.set_job_note(job_id, data.get("note", "")))
        except KeyError:
            return self._send(404, {"error": "Trabalho não encontrado."})

    def _post_jobs_move(self, u):
        data = self._json(max_bytes=2048)
        job_id, where = data.get("id"), data.get("where")
        if not isinstance(job_id, str) or not isinstance(where, str):
            raise ValueError("Informe o trabalho e a posição.")
        return self._send(200, APP.move_job(job_id, where))

    def _post_jobs_control_all(self, u):
        action = self._json(max_bytes=2048).get("action")
        if not isinstance(action, str):
            raise ValueError("Informe a ação da fila.")
        return self._send(200, APP.control_queue(action))

    @staticmethod
    def _requested_width(data):
        width = data.get("width", "")
        if not isinstance(width, (str, int, float)) or isinstance(width, bool):
            raise ValueError("A largura precisa ser numérica.")
        return width

    def _post_done_files_redo(self, u):
        data = self._json(max_bytes=8192)
        name, width = data.get("name"), self._requested_width(data)
        if not isinstance(name, str) or not name:
            raise ValueError("Informe o nome do arquivo concluido.")
        try:
            return self._send(202, APP.redo_done_file(name, width))
        except FileNotFoundError as exc:
            return self._send(404, {"error": str(exc)})

    def _post_error_files_enqueue(self, u):
        data = self._json(max_bytes=8192)
        name, width = data.get("name"), self._requested_width(data)
        where = data.get("where", "erros")
        if not isinstance(name, str) or not name or not isinstance(where, str):
            raise ValueError("Informe o nome do arquivo da pasta de erros.")
        try:
            return self._send(202, APP.enqueue_error_file(name, width, where))
        except FileNotFoundError as exc:
            return self._send(404, {"error": str(exc)})

    def _post_hot_files_enqueue(self, u):
        data = self._json(max_bytes=8192)
        name, width = data.get("name"), self._requested_width(data)
        if not isinstance(name, str) or not name:
            raise ValueError("Informe o nome do arquivo da hot folder.")
        return self._send(202, APP.enqueue_hot_file(name, width))

    def _post_hot_files_enqueue_all(self, u):
        return self._send(202, APP.enqueue_all_hot(self._requested_width(self._json(max_bytes=8192))))

    def _post_error_files_enqueue_all(self, u):
        return self._send(202, APP.enqueue_all_errors(self._requested_width(self._json(max_bytes=8192))))

    def _post_jobs_clear(self, u):
        self._json(max_bytes=2048)
        return self._send(200, APP.clear_finished())

    def _post_upload(self, u):
        q = parse_qs(u.query)
        name = safe_filename(q.get("name", ["arte.png"])[0])
        if not name.lower().endswith(EXTS):
            return self._send(400, {"error": "formato não suportado"})
        job = APP.receive_upload(self, name, q.get("width", [""])[0], q.get("note", [""])[0],
                                 keep=q.get("keep", [""])[0] == "1", clear=q.get("clear", [""])[0] == "1")
        return self._send(202, job)

    def _post_login(self, u):
        if self._login_limited(): return self._send(429, {"error": "muitas tentativas; aguarde um minuto"})
        password = self._json(max_bytes=8192).get("password", "")
        if not isinstance(password, str) or len(password) > MAX_PASSWORD_LENGTH:
            return self._send(400, {"error": f"a senha pode ter no máximo {MAX_PASSWORD_LENGTH} caracteres"})
        success = APP.check_pass(password)
        self._record_login(success)
        if success:
            return self._send(200, {"token": self._issue_token()})
        return self._send(401, {"error": "senha incorreta"})

    def _post_logout(self, u):
        everyone = self._json(max_bytes=1024).get("all") is True
        with APP.lock:
            if everyone:
                APP.tokens.clear()
            else:
                APP.tokens.discard(self.headers.get("X-Token", ""))
            remaining = APP.tokens.active_count()
        APP.log("Painel: saiu de todos os aparelhos" if everyone else "Painel: sessão encerrada")
        return self._send(200, {"ok": True, "sessions": remaining})

    def _post_setpass(self, u):
        d = self._json(max_bytes=8192); new = d.get("new", "")
        if not isinstance(new, str) or len(new) < MIN_PASSWORD_LENGTH or len(new) > MAX_PASSWORD_LENGTH:
            return self._send(400, {"error": f"a senha precisa ter entre {MIN_PASSWORD_LENGTH} e {MAX_PASSWORD_LENGTH} caracteres"})
        with APP.lock:
            if APP.has_pass():
                if self._login_limited(): return self._send(429, {"error": "muitas tentativas; aguarde um minuto"})
                current = d.get("password", "")
                success = isinstance(current, str) and len(current) <= MAX_PASSWORD_LENGTH and APP.check_pass(current)
                self._record_login(success)
                if not success: return self._send(401, {"error": "senha atual incorreta"})
            APP.set_pass(new)
        return self._send(200, {"token": self._issue_token()})

    def _post_prints_printed(self, u):
        APP.mark_printed(self._json().get("name", "")); return self._send(200, {"ok": True})

    def _post_prints_first(self, u):
        data = self._json(max_bytes=256 * 1024)
        name = data.get("names") or data.get("name")
        if not isinstance(name, (str, list)) or not name:
            raise ValueError("Informe o PRT.")
        return self._send(200, APP.print_first(name))

    def _post_prints_printed_all(self, u):
        return self._send(200, APP.mark_all_printed(self._json(max_bytes=256 * 1024).get("names")))

    def _post_prints_reprint(self, u):
        return self._send(200, APP.reprint(self._json(max_bytes=2048).get("name", "")))

    def _post_prints_delete(self, u):
        APP.delete_print(self._json().get("name", "")); return self._send(200, {"ok": True})

    def _post_agent(self, u):
        with APP.settings_lock: settings = APP.s
        if settings.offline_mode: return self._send(400, {"error": "Modo offline ligado. Desligue em Configurações para usar o agente."})
        try:
            d = self._json()
            with APP.lock:
                jobs, logs = [dict(job) for job in APP.jobs], list(APP.log_lines)
            question = d.get("question")
            if question is not None and not isinstance(question, str):
                raise ValueError("A pergunta precisa ser texto.")
            offline_check = lambda: APP.s.offline_mode
            txt = agent.ask(settings, jobs, logs, question or None, offline_check=offline_check,
                            provider=d.get("provider"))
            APP.log("Agente de IA: sugestoes geradas"); return self._send(200, {"text": txt})
        except Exception as e:
            return self._send(502, {"error": str(e)})

    def _post_brand_image(self, u):
        length = self.headers.get("Content-Length", "0")
        if not _is_ascii_decimal(length) or int(length) <= 0:
            raise ValueError("arquivo de imagem vazio ou inválido")
        if int(length) > MAX_IMAGE_UPLOAD_BYTES: raise OverflowError("imagem de marca excede 10 MiB")
        data = self.rfile.read(int(length))
        if len(data) != int(length): raise ValueError("upload da imagem incompleto")
        key = "brand_logo" if u.path == "/api/logo" else "watermark_path"
        APP.apply_settings({key: APP.save_brand_image(key, data)})
        return self._send(200, {"ok": True})

    def _post_settings(self, u):
        APP.apply_settings(self._json()); return self._send(200, self._settings_public())

    POST_ROUTES = {
        "/api/account/auto": _post_account_auto,
        "/api/account/login": _post_account_login,
        "/api/account/create": _post_account_create,
        "/api/account/logout": _post_account_logout,
        "/api/account/disconnect-others": _post_account_disconnect_others,
        "/api/account/password": _post_account_password,
        "/api/account/remove": _post_account_remove,
        "/api/mobile/access": _post_mobile_access,
        "/api/printexp/discover": _post_printexp_network,
        "/api/printexp/check": _post_printexp_network,
        "/api/layout/plan": _post_layout_plan,
        "/api/layout/compose": _post_layout_compose,
        "/api/layout/fill": _post_layout_fill,
        "/api/prints/clean": _post_prints_clean,
        "/api/hot-files/remove": _post_hot_files_remove,
        "/api/film-roll": _post_film_roll,
        "/api/first-steps/hide": _post_first_steps_hide,
        "/api/proof": _post_proof,
        "/api/hot-files/bring": _post_hot_files_bring,
        "/api/auto": _post_auto,
        "/api/open-folder": _post_open_folder,
        "/api/update/install": _post_update_install,
        "/api/update/check": _post_update_check,
        "/api/shutdown": _post_shutdown,
        "/api/printexp/send": _post_printexp_send,
        "/api/jobs/control": _post_jobs_control,
        "/api/jobs/retry": _post_jobs_retry,
        "/api/jobs/note": _post_jobs_note,
        "/api/jobs/move": _post_jobs_move,
        "/api/jobs/control-all": _post_jobs_control_all,
        "/api/done-files/redo": _post_done_files_redo,
        "/api/error-files/enqueue": _post_error_files_enqueue,
        "/api/hot-files/enqueue": _post_hot_files_enqueue,
        "/api/hot-files/enqueue-all": _post_hot_files_enqueue_all,
        "/api/error-files/enqueue-all": _post_error_files_enqueue_all,
        "/api/jobs/clear": _post_jobs_clear,
        "/api/upload": _post_upload,
        "/api/login": _post_login,
        "/api/logout": _post_logout,
        "/api/setpass": _post_setpass,
        "/api/prints/printed": _post_prints_printed,
        "/api/prints/first": _post_prints_first,
        "/api/prints/printed-all": _post_prints_printed_all,
        "/api/prints/reprint": _post_prints_reprint,
        "/api/prints/delete": _post_prints_delete,
        "/api/agent": _post_agent,
        "/api/logo": _post_brand_image,
        "/api/icc": _post_icc,
        "/api/art/preview": _post_art_preview,
        "/api/art/adjust": _post_art_adjust,
        "/api/backup/restore": _post_backup_restore,
        "/api/integrations/check": _post_integrations_check,
        "/api/folders": _post_folders,
        "/api/watermark": _post_brand_image,
        "/api/settings": _post_settings,
    }
    # Toda rota exige sessão, salvo as que abrem uma (cada uma faz a própria verificação).
    PUBLIC_POST = frozenset(("/api/account/auto", "/api/account/login", "/api/account/create", "/api/login", "/api/setpass"))

    def _do_post(self):
        if not self._host_allowed():
            return self._send(403, {"error": "host local não autorizado"})
        u = urlparse(self.path)
        if not self._origin_allowed():
            return self._send(403, {"error": "origem da requisição não autorizada"})
        try:
            if u.path in ("/api/login", "/api/setpass") and (APP.accounts.has_accounts() or APP.accounts.load_error):
                # Com contas cadastradas, a senha única do painel deixa de abrir sessões.
                return self._send(401, {"error": "Entre com a sua conta."})
            return self._dispatch(u, self.POST_ROUTES, self.PUBLIC_POST)
        except QueueFullError as e:
            return self._send(429, {"error": str(e)})
        except FileNotFoundError as e:
            return self._send(404, {"error": operator_os_error(e) or str(e)})
        except InsufficientStorageError as e:
            return self._send(507, {"error": str(e)})
        except OverflowError as e:
            return self._send(413, {"error": str(e)})
        except AccountsReadOnly as e:
            return self._send(503, {"error": str(e)})
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        except socket.timeout:
            raise
        except Exception as e:
            SERVER_METRICS.internal_error()
            traceback.print_exc(); return self._send(500, {"error": operator_os_error(e) or str(e)})


def _can_close_idle_browser(app):
    """Autoriza desligamento por inatividade apenas quando nao ha producao.

    A queda de polling do navegador nao significa fim de um RIP ou das
    integracoes em execucao. O comando explicito /api/shutdown permanece.
    """
    with app.settings_lock:
        automatic = app.auto
        settings = app.s
        trello_active = (not settings.offline_mode and bool(settings.trello_key)
                         and bool(settings.trello_token) and bool(settings.trello_in_list))
    with app.lock:
        pending = bool(app.queued_sources or app.archive_pending
                       or getattr(app, "_admission_reservations", ())) or not app.q.empty()
    return not (automatic or trello_active or pending or getattr(settings, "mobile_enabled", False))


def serve(port=8765, open_browser=True, status_callback=None):
    global APP, HTTP_SERVER, SERVER_STOP_EVENT, LAST_CLIENT_SEEN
    def report(message):
        if status_callback:
            try:
                status_callback(message)
            except Exception:
                pass

    home_lock = ProcessLock(os.path.join(home_dir(), ".autorip.instance.lock"))
    watch_locks = []
    output_locks = []
    try:
        report("Carregando configuração local…")
        home_lock.acquire()
        home = home_dir()
        initial, notice = load_settings(os.path.join(home, "autorip.json"), base=home)
        hot_folders = [os.path.normcase(os.path.realpath(initial.hot_folder))]
        try:
            with open(os.path.join(home, "hot_folders.json"), encoding="utf-8") as source:
                history = json.load(source)
            if isinstance(history, list):
                hot_folders.extend(os.path.normcase(os.path.realpath(path)) for path in history
                                   if isinstance(path, str) and os.path.isabs(path) and os.path.isdir(path))
        except (OSError, ValueError):
            pass
        missing = set()                    # pasta fora do ar não impede abrir: a trava entra quando ela voltar
        for folder in dict.fromkeys(hot_folders):
            try:
                watch_locks.append(ProcessLock(os.path.join(folder, ".autorip.watch.lock")).acquire())
            except OSError:
                if folder == hot_folders[0]:
                    missing.add("hot_folder")
        try:
            output_locks.append(ProcessLock(os.path.join(initial.output_folder, ".autorip.output.lock")).acquire())
        except OSError:
            missing.add("output_folder")
        redo = [] if missing else release_unpublished(_journal_folders(initial, home), initial.printed_folder)
        leftovers = (0, 0) if missing else remove_leftovers(initial)
        APP = App()
        for name in redo:
            APP.log(f"A energia caiu antes de salvar o PRT de {name}: o RIP será refeito.")
        if leftovers[0]:
            APP.log(f"Limpeza: {leftovers[0]} arquivo(s) pela metade de quando o programa foi interrompido "
                    f"({leftovers[1] / 1048576:.0f} MB liberados).")
        if notice:
            APP.config_notice = notice
            APP.log("ERRO: " + notice)
        APP._locks_missing |= missing
        APP._instance_lock = home_lock
        APP._watch_locks.extend(watch_locks)
        APP._output_locks.extend(output_locks)
        report("Worker local iniciado; preparando monitoramento…")
    except RuntimeError as exc:
        for lock in watch_locks:
            lock.release()
        for lock in output_locks:
            lock.release()
        home_lock.release()
        print(f"AutoRIP não iniciado: {exc}", flush=True)
        report(f"Não foi possível iniciar: {exc}")
        return False
    except BaseException:
        for lock in watch_locks:
            lock.release()
        for lock in output_locks:
            lock.release()
        home_lock.release()
        raise
    bind_host = _bind_host()
    srv = None
    for p in range(port, port + 20):
        try: srv = AutoRIPHTTPServer((bind_host, p), H); break
        except OSError: continue
    if srv is None:
        for lock in APP._watch_locks: lock.release()
        for lock in APP._output_locks: lock.release()
        APP._instance_lock.release()
        raise OSError("nenhuma porta local disponível para o painel AutoRIP")
    panel_file = os.path.join(home_dir(), PANEL_FILE)
    try:
        # Uma segunda abertura do .exe usa este arquivo para abrir o painel já ativo.
        # Gravado antes de publicar HTTP_SERVER: quem espera o servidor já o encontra.
        write_json_atomic(panel_file, {"port": int(srv.server_address[1]), "pid": os.getpid(),
                                       "instance": INSTANCE_ID,
                                       "version": __version__})
    except OSError:
        panel_file = None
    HTTP_SERVER = srv
    server_stop_event = threading.Event()
    SERVER_STOP_EVENT = server_stop_event
    APP.mobile_access = MobileAccess(srv, H, server_factory=AutoRIPHTTPServer)
    if APP.s.mobile_enabled and APP.s.mobile_host:
        try:
            APP.mobile_access.enable(APP.s.mobile_host)
        except ValueError as exc:
            if not APP.follow_mobile_address():
                APP.log(str(exc))
    LAST_CLIENT_SEEN = time.monotonic()
    display_host = os.environ.get("AUTORIP_PUBLIC_HOST", bind_host)
    url = f"http://{display_host}:{srv.server_address[1]}/"
    print("AutoRIP em", url, flush=True)
    report("AutoRIP ativo — monitorando a pasta de entrada")
    if open_browser: threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    if open_browser:
        def browser_monitor():
            while HTTP_SERVER is srv:
                # O encerramento explícito deve acordar o monitor sem esperar
                # o intervalo completo de verificação de inatividade.
                if server_stop_event.wait(2):
                    return
                if (time.monotonic() - LAST_CLIENT_SEEN > 15
                        and _can_close_idle_browser(APP)):
                    srv.shutdown()
                    return
        threading.Thread(target=browser_monitor, daemon=True).start()
    try:
        if not DIRECT_CLOSING:
            srv.serve_forever()
    finally:
        APP._request_integration_shutdown()
        server_stop_event.set()
        if SERVER_STOP_EVENT is server_stop_event:
            SERVER_STOP_EVENT = None
        HTTP_SERVER = None
        if panel_file:
            try:
                os.remove(panel_file)
            except OSError:
                pass
        if APP.mobile_access is not None:
            APP.mobile_access.close()
        srv.server_close()
        for lock in APP._watch_locks: lock.release()
        for lock in APP._output_locks: lock.release()
        APP._instance_lock.release()
        report("AutoRIP encerrado")


PANEL_FILE = "panel.json"
# Identifica esta execução: panel.json só vale se /api/state devolver o mesmo id
# (arquivo antigo e outro AutoRIP na mesma porta, de outro usuário, são ignorados).
INSTANCE_ID = secrets.token_hex(16)
# Corpo não lido até este tamanho é descartado antes da resposta; acima, a
# conexão é fechada sem ler o resto.
MAX_DRAIN_BYTES = 1024 * 1024


class _RequestBody:
    """Leitor do corpo que nunca passa do Content-Length e sabe quanto falta.

    Fechar um socket com dados recebidos e não lidos faz o sistema enviar RST:
    no Windows o cliente perde a resposta (WinError 10053) em 401/429/400.
    Um prazo total proporcional ao tamanho impede que bytes enviados em
    pequenos intervalos renovem para sempre o timeout de inatividade do socket.
    O buffer pendente também protege o enquadramento caso um leitor subjacente
    devolva mais bytes que o tamanho solicitado.
    """

    def __init__(self, raw, length, connection=None):
        self._raw = raw
        self.remaining = length
        self._connection = connection
        self._pending = bytearray()
        self._incomplete = False
        self._premature_eof = False
        self._timed_out = False
        self._deadline = time.monotonic() + REQUEST_BODY_GRACE_SECONDS + (
            length / REQUEST_BODY_MIN_RATE_BYTES_PER_SECOND)

    def read(self, size=-1):
        if self.remaining <= 0:
            return b""
        wanted = self.remaining if size is None or size < 0 else min(size, self.remaining)
        # read(0) é uma consulta sem consumo; um retorno vazio só significa
        # EOF quando o chamador pediu bytes. Não altere remaining nem marque
        # o corpo como concluído, pois isso quebraria o enquadramento HTTP.
        if wanted == 0:
            return b""
        # read1 retorna o que já chegou em uma operação; read() poderia esperar
        # até preencher wanted, reiniciando o timeout a cada pequeno fragmento.
        read_once = getattr(self._raw, "read1", self._raw.read)
        chunks = []
        received = 0
        while received < wanted:
            if self._pending:
                take = min(wanted - received, len(self._pending))
                chunks.append(bytes(self._pending[:take]))
                del self._pending[:take]
                received += take
                self.remaining -= take
                continue
            remaining_time = self._deadline - time.monotonic()
            if remaining_time <= 0:
                self._timed_out = True
                raise socket.timeout("Prazo total para leitura do corpo HTTP excedido.")
            previous_timeout = None
            if self._connection is not None:
                previous_timeout = self._connection.gettimeout()
                self._connection.settimeout(
                    remaining_time if previous_timeout is None else min(previous_timeout, remaining_time))
            try:
                try:
                    chunk = read_once(wanted - received)
                except socket.timeout:
                    self._timed_out = True
                    raise
            finally:
                if self._connection is not None:
                    self._connection.settimeout(previous_timeout)
            if not chunk:
                self._incomplete = True
                self._premature_eof = True
                break
            chunk = bytes(chunk)
            take = min(wanted - received, len(chunk))
            chunks.append(chunk[:take])
            if take < len(chunk):
                self._pending.extend(chunk[take:])
            received += take
            self.remaining -= take
        data = b"".join(chunks)
        return data

    @property
    def incomplete(self):
        """Indica que o corpo não terminou por EOF ou pelo prazo total."""
        return self._incomplete or self._timed_out

    @property
    def premature_eof(self):
        """Indica EOF antes de entregar o corpo declarado."""
        return self._premature_eof

    @property
    def timed_out(self):
        """Indica que o prazo total expirou durante a leitura do corpo."""
        return self._timed_out

    def drain(self, limit):
        if self.remaining > limit:
            return False
        while self.remaining > 0:
            if not self.read(min(64 * 1024, self.remaining)):
                break
        # EOF antes do Content-Length deixa o enquadramento ambíguo: não
        # reutilize a conexão mesmo quando todo o restante caberia no limite
        # de drenagem. O chamador precisa fechá-la antes de aceitar outra
        # requisição no mesmo socket.
        return self.remaining == 0 and not self.incomplete
# Só pastas configuradas, nunca um caminho vindo do cliente.
# O que "Voltar ao padrão" repõe: só cor, branco e resolução, nunca pastas, contas ou preços.
FACTORY_KEYS = ("dpi_x", "dpi_y", "auto_rotate", "experimental_fast_rip", "margin_top_in", "margin_bottom_in",
                "small_drop_ratio", "ink_curve", "ink_limit", "generic_black", "white_enabled", "white_density",
                "white_drop_size", "white_choke_mm", "white_fill_holes_mm", "white_alpha_threshold")
FACTORY_SETTINGS = Settings()
BACKUP_LEFT_OUT = ("ai_accounts", "webhook_url")
BACKUP_CHECK_SECONDS = 3600.0
INTEGRATION_FIELDS = ("webhook_url", "trello_key", "trello_token", "trello_in_list", "trello_out_list", "notion_token",
                      "notion_db", "jira_url", "jira_email", "jira_token", "jira_project")
OPENABLE_FOLDERS = ("hot_folder", "output_folder", "printed_folder", "done_folder", "error_folder", "temp_folder")


def open_in_file_manager(path):
    """Abre a pasta no Explorer (Windows) ou no gerenciador de arquivos do sistema."""
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606 - caminho vem da configuração, não do cliente
    else:
        import subprocess
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def running_panel_url(timeout=2.0):
    """URL do painel de outra instância ativa neste usuário, ou None.

    Confirma pela API que quem responde na porta é o AutoRIP; um arquivo
    antigo (após falha) ou outra aplicação na porta são ignorados.
    """
    try:
        with open(os.path.join(home_dir(), PANEL_FILE), encoding="utf-8") as source:
            info = json.load(source)
        port = info.get("port") if isinstance(info, dict) else None
        if type(port) is not int or not 1 <= port <= 65535:
            return None
        url = f"http://127.0.0.1:{port}/"
        from urllib.request import urlopen
        with urlopen(url + "api/state", timeout=timeout) as response:
            state = json.loads(response.read(64 * 1024))
        expected = info.get("instance")
        if (isinstance(state, dict) and isinstance(state.get("version"), str)
                and isinstance(expected, str) and state.get("instance") == expected):
            return url
    except (OSError, ValueError):
        pass
    return None


def _close_for_update():
    """Fecha o painel e garante a saída do processo para o instalador trocar os arquivos."""
    shutdown_server()
    threading.Timer(5.0, os._exit, args=(0,)).start()


def shutdown_server():
    """Solicita o encerramento fora da thread HTTP, como exige BaseServer.shutdown."""
    request_integration_shutdown = getattr(APP, "_request_integration_shutdown", None)
    if request_integration_shutdown is not None:
        request_integration_shutdown()
    else:
        integration_stop = getattr(APP, "_integration_stop_event", None)
        if integration_stop is not None:
            integration_stop.set()
    stop_event = SERVER_STOP_EVENT
    if stop_event is not None:
        stop_event.set()
    srv = HTTP_SERVER
    if srv is not None:
        srv.shutdown()


def run_direct():
    """Executa o AutoRIP em janela nativa, sem abrir navegador.

    O servidor reaproveita worker, integrações e recuperação. Escuta em
    127.0.0.1 por padrão; o painel pode ativar uma interface LAN para o celular.
    """
    global DIRECT_CLOSING
    DIRECT_CLOSING = False
    stop_event = threading.Event()
    try:
        import tkinter as tk
    except Exception:
        serve(open_browser=False)
        return

    try:
        root = tk.Tk()
    except tk.TclError:
        serve(open_browser=False)
        return
    root.title("AutoRIP — modo direto")
    root.geometry("600x240")
    root.minsize(460, 220)
    root.configure(bg="#0d071a")
    try:
        root._autorip_icon = tk.PhotoImage(file=res_path("ui", "brand-mark.png"))
        root.iconphoto(True, root._autorip_icon)
    except (tk.TclError, OSError):
        pass
    messages = queue.Queue()
    status = tk.StringVar(value="Iniciando AutoRIP local…")
    tk.Label(root, text="AutoRIP", fg="#00f5d4", bg="#0d071a",
             font=("Segoe UI", 24, "bold")).pack(pady=(18, 4))
    tk.Label(root, textvariable=status, fg="#fffdf7", bg="#0d071a",
             font=("Segoe UI", 10), wraplength=520).pack(pady=4)
    def close_direct():
        global DIRECT_CLOSING
        DIRECT_CLOSING = True
        stop_event.set()
        shutdown_server()
        root.destroy()
    def open_panel():
        srv = HTTP_SERVER
        if srv is not None:
            webbrowser.open(f"http://127.0.0.1:{srv.server_address[1]}/")

    tk.Button(root, text="Abrir painel e configurações", command=open_panel,
              bg="#00f5d4", fg="#05020a", relief="flat", padx=18, pady=7).pack(pady=4)
    tk.Button(root, text="Encerrar", command=close_direct,
              bg="#ff2a85", fg="#05020a", relief="flat", padx=18, pady=7).pack(pady=12)

    def start_local():
        try:
            started = serve(open_browser=False, status_callback=messages.put)
            if started is False and not DIRECT_CLOSING:
                messages.put("Não iniciado. Verifique se já existe outra instância aberta.")
        except Exception as exc:
            messages.put(f"Falha ao iniciar: {exc}")

    def refresh_status():
        if stop_event.is_set():
            return
        while True:
            try: status.set(messages.get_nowait())
            except queue.Empty: break
        if HTTP_SERVER is not None:
            with APP.lock:
                active = sum(job["status"] == "processando" for job in APP.jobs)
            with APP.settings_lock:
                automatic, offline = APP.auto, APP.s.offline_mode
            status.set(f"Pronto — Automático {'ligado' if automatic else 'desligado'} | "
                       f"RIP: {active} | Na fila: {APP.q.qsize()} | {'Offline' if offline else 'Rede habilitada'}")
        root.after(500, refresh_status)

    root.after(100, refresh_status)
    threading.Thread(target=start_local, daemon=True).start()
    root.protocol("WM_DELETE_WINDOW", close_direct)
    root.mainloop()


def open_log(path):
    """Registro do .exe sem console: qualquer nome de arquivo cabe nele e o tamanho é limitado.

    Sem codificação definida, o Windows usa a do sistema e um emoji no nome da arte
    fazia o próprio registro do erro falhar."""
    try:
        if os.path.getsize(path) > MAX_LOG_BYTES:
            patiently(os.replace, path, path + ".1")
    except OSError:
        pass                                                  # ainda não existe ou está aberto em outro programa
    return open(path, "a", buffering=1, encoding="utf-8", errors="backslashreplace")


def main():
    if sys.stdout is None:                                    # .exe sem console
        sys.stdout = sys.stderr = open_log(os.path.join(home_dir(), "autorip.log"))
    headless = "--headless" in sys.argv or "--no-browser" in sys.argv
    if "--native-smoke" in sys.argv:
        from .native_window import run_native
        index = sys.argv.index("--native-smoke")
        report = sys.argv[index + 1] if index + 1 < len(sys.argv) else os.path.join(home_dir(), "native-smoke.json")
        if not run_native(smoke_report=report):
            raise SystemExit(1)
        return
    if headless or "--direct" in sys.argv:
        run_direct()
    elif "--native" in sys.argv or (getattr(sys, "frozen", False) and "--web" not in sys.argv):
        # Padrão do .exe: painel completo em janela nativa (WebView2), sem navegador.
        from .native_window import run_native
        if not run_native():
            run_direct()
    else:
        serve(open_browser=os.environ.get("AUTORIP_NOBROWSER") != "1")
