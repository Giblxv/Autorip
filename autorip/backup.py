"""Cópia de segurança do que não dá para refazer: configurações, relatórios, rolo, perfil ICC e marca.

Nunca leva senhas, tokens nem contas. Restaurar soma: uma linha de relatório que já existe não se repete."""
from collections import Counter
import csv
from datetime import date
import io
import json
import os
import re
import struct
import tempfile
import time
import zipfile
import zlib

from . import icc_profiles, report
from .paths import patiently, write_json_atomic

MANIFEST = "autorip-copia.json"
SETTINGS = "autorip-configuracoes.json"
ROLL = "rolo.json"
BRAND = {"marca/logo.png": "brand_logo", "marca/marca-dagua.png": "watermark_path"}
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
MAX_UNPACKED_BYTES = 600 * 1024 * 1024
MAX_ENTRY_BYTES = report.CSV_MAX_READ_BYTES
EVERY_DAYS, KEEP_COPIES = 7, 8
_REPORT = re.compile(r"relatorios/(\d{4}-(?:0[1-9]|1[0-2]))\.csv")
_COPY = re.compile(r"AutoRIP-copia-(\d{4}-\d{2}-\d{2})\.zip")
_BAD = "Este arquivo não é uma cópia de segurança do AutoRIP, ou está danificado."


class TooBig(ValueError):
    pass


def file_name(day=None):
    return f"AutoRIP-copia-{day or time.strftime('%Y-%m-%d')}.zip"


def write(target, home, settings, version):
    """Grava o zip em ``target`` (arquivo aberto). ``settings`` já vem sem segredos."""
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as package:
        package.writestr(MANIFEST, json.dumps({"autorip_backup": 1, "version": version,
                                               "created": time.strftime("%Y-%m-%d %H:%M:%S")}))
        package.writestr(SETTINGS, json.dumps(settings, ensure_ascii=False, indent=2))
        report.settle(home)
        folder = os.path.join(home, "relatorios")
        for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else ():
            if _REPORT.fullmatch("relatorios/" + name) and not os.path.islink(os.path.join(folder, name)):
                package.write(os.path.join(folder, name), "relatorios/" + name)
        extras = {ROLL: os.path.join(home, ROLL), **{entry: settings.get(key) for entry, key in BRAND.items()}}
        if settings.get("icc_path"):
            extras["icc/" + os.path.basename(settings["icc_path"].replace("\\", "/"))] = settings["icc_path"]
        for entry, path in extras.items():
            if path and os.path.isfile(path) and os.path.getsize(path) <= MAX_ENTRY_BYTES:
                package.write(path, entry)


def _entries(source):
    """{nome: bytes} das partes conhecidas; o resto do zip é ignorado e nenhum caminho dele é usado."""
    found, total = {}, 0
    try:
        with zipfile.ZipFile(source) as package:
            for info in package.infolist():
                name = info.filename
                if not (name in (MANIFEST, SETTINGS, ROLL) or name in BRAND or _REPORT.fullmatch(name)
                        or re.fullmatch(r"icc/[^/\\]+", name)):
                    continue
                with package.open(info) as entry:
                    data = entry.read(MAX_ENTRY_BYTES + 1)
                total += len(data)
                if len(data) > MAX_ENTRY_BYTES or total > MAX_UNPACKED_BYTES:
                    raise TooBig("A cópia de segurança é grande demais.")
                found[name] = data
        manifest = json.loads(found[MANIFEST])
        settings = json.loads(found[SETTINGS])
    except TooBig:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, KeyError, EOFError, OSError, RuntimeError, ValueError,
            struct.error, OverflowError) as exc:             # zip estragado falha de muitos jeitos (NotImplementedError inclusive)
        raise ValueError(_BAD) from exc
    if not isinstance(manifest, dict) or manifest.get("autorip_backup") != 1 or not isinstance(settings, dict):
        raise ValueError(_BAD)
    return found, settings


def _rows(data):
    text = data.decode("utf-8-sig")
    return [tuple(row) for row in list(csv.reader(io.StringIO(text), delimiter=";"))[1:] if row]


def _merge_report(home, month, data):
    """Acrescenta ao mês as linhas que faltam, na ordem do relógio. Devolve quantas entraram."""
    try:
        incoming = _rows(data)
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ValueError(_BAD) from exc
    # Só linhas de relatório de verdade: data e hora na primeira coluna.
    incoming = [row for row in incoming if re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", row[0]) and row[0][:7] == month
                and len(row) >= len(report.FIELDS)]
    with report.locked(home, month) as path:
        current = []
        if os.path.exists(path):
            with open(path, "rb") as source:
                current = _rows(source.read())
        missing = Counter(incoming) - Counter(current)
        if not missing:
            return 0
        rows = sorted(current + list(missing.elements()), key=lambda row: row[0])
        descriptor, temporary = tempfile.mkstemp(prefix=".relatorio.", suffix=".tmp", dir=os.path.dirname(path))
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8-sig", newline="") as target:
                writer = csv.writer(target, delimiter=";")
                writer.writerow(report.HEADER)
                writer.writerows(rows)
                target.flush()
                os.fsync(target.fileno())
            patiently(os.replace, temporary, path)
        except BaseException:
            if os.path.exists(temporary):
                os.remove(temporary)
            raise
        return sum(missing.values())


def restore(home, source):
    """Põe de volta relatórios, rolo e perfil. Devolve (resumo, configurações, {campo: imagem da marca})."""
    entries, settings = _entries(source)                    # tudo é conferido antes de gravar a primeira parte
    summary = {"months": 0, "rows": 0, "icc": "", "roll": False}
    for name in sorted(entries):
        month = _REPORT.fullmatch(name)
        if month:
            added = _merge_report(home, month[1], entries[name])
            summary["rows"] += added
            summary["months"] += bool(added)
    settings.pop("icc_path", None)
    for name, data in entries.items():
        if name.startswith("icc/"):
            try:
                settings["icc_path"], _ = icc_profiles.store(home, name[4:], data)
                summary["icc"] = os.path.basename(settings["icc_path"])
            except ValueError:
                pass                                        # perfil estragado não impede o resto
    if ROLL in entries and not os.path.exists(os.path.join(home, ROLL)):
        try:
            write_json_atomic(os.path.join(home, ROLL), json.loads(entries[ROLL]))
            summary["roll"] = True
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass
    return summary, settings, {key: entries[entry] for entry, key in BRAND.items() if entry in entries}


def copies(folder):
    """[(dia, caminho)] das cópias automáticas, da mais nova para a mais velha."""
    found = []
    for name in os.listdir(folder):
        match = _COPY.fullmatch(name)
        if match and os.path.isfile(os.path.join(folder, name)):
            try:
                found.append((date.fromisoformat(match[1]), os.path.join(folder, name)))
            except ValueError:
                continue
    return sorted(found, reverse=True)


def weekly(folder, home, settings, version, today=None):
    """Uma cópia por semana em ``folder``; guarda as últimas e só apaga as que ela mesma nomeou."""
    today = today or date.today()
    if not os.path.isdir(folder):
        raise FileNotFoundError("a pasta da cópia de segurança não está disponível")
    existing = copies(folder)
    if any(0 <= (today - day).days < EVERY_DAYS for day, _ in existing):
        return None
    descriptor, temporary = tempfile.mkstemp(prefix=".AutoRIP-copia.", suffix=".tmp", dir=folder)
    target = os.path.join(folder, file_name(today.isoformat()))
    try:
        with os.fdopen(descriptor, "w+b") as output:
            write(output, home, settings, version)
            output.flush()
            os.fsync(output.fileno())
        patiently(os.replace, temporary, target)
    except BaseException:
        if os.path.exists(temporary):
            os.remove(temporary)
        raise
    for _, path in copies(folder)[KEEP_COPIES:]:
        try:
            os.remove(path)
        except OSError:
            pass
    return target
