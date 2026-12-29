"""Relatório de produção: um CSV por mês com cada RIP, impressão e reimpressão.

Fica em ``<home>/relatorios/AAAA-MM.csv`` (separador ``;`` e vírgula decimal,
como o Excel em português espera). Só acrescenta linhas; falhas de disco viram
aviso no log e nunca interrompem a produção.
"""
from __future__ import annotations

import csv
from contextlib import contextmanager, suppress
from datetime import date
import io
import itertools
import math
import os
import re
import threading
import time

from .paths import patiently

FIELDS = ("data_hora", "evento", "arquivo", "prt", "largura_cm", "altura_cm", "duracao_s")
HEADER = ("Data e hora", "Evento", "Arquivo", "PRT", "Largura (cm)", "Altura (cm)", "Duração (s)", "Observação", "Conta")
# csv.field_size_limit is process-wide; cap report fields while reading, then restore it.
CSV_MAX_FIELD_SIZE = 64 * 1024
# A monthly file can grow indefinitely; bound each daily export's disk and memory work.
CSV_MAX_READ_BYTES = 64 * 1024 * 1024
_lock = threading.Lock()


@contextmanager
def _process_lock(path):
    """Serializa acesso ao relatório entre processos do servidor e do agente."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    handle = patiently(open, path, "a+b")
    try:
        handle.seek(0)
        if os.path.getsize(path) == 0:
            handle.write(b"0")
            handle.flush()
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def _folder(home):
    return os.path.join(home, "relatorios")


def _number(value):
    if value is None or value == "":
        return ""
    number = float(value)
    if not math.isfinite(number):
        return ""
    return f"{number:.2f}".replace(".", ",")


def _text(value):
    """Texto seguro para planilhas, inclusive quando há espaços antes da fórmula."""
    value = str(value).replace("\r", " ").replace("\n", " ")
    dangerous = value[:1] == "\t" or value.lstrip()[:1] in ("=", "+", "-", "@")
    return "'" + value if dangerous else value


@contextmanager
def locked(home, month):
    """O arquivo do mês, parado para quem precisa reescrevê-lo inteiro."""
    folder = _folder(home)
    path = os.path.join(folder, month + ".csv")
    with _lock, _process_lock(path + ".lock"):
        os.makedirs(folder, exist_ok=True)
        yield path


def _add_waiting(path):
    """Junta ao relatório as linhas guardadas enquanto ele estava preso em outro programa.

    Devolve as que ainda não puderam entrar. Quem chama já tem a trava do mês."""
    waiting = path + ".espera"
    try:
        with patiently(open, waiting, "rb") as source:
            rows = source.read()
    except FileNotFoundError:
        return b""
    if rows:
        try:
            with open(path, "a+b") as target:
                size = target.seek(0, os.SEEK_END)
                target.seek(max(0, size - len(rows)))
                if target.read() != rows:            # uma queda entre juntar e apagar não repete as linhas
                    target.write(_joint(target, size) + rows)
        except PermissionError:
            return rows
    try:
        patiently(os.remove, waiting)
    except OSError:
        with suppress(OSError):
            open(waiting, "wb").close()              # sem conseguir apagar, esvazia: nada pode entrar duas vezes
    return b""


def _joint(target, size):
    """O que vai antes da linha nova: o cabeçalho, ou a quebra que faltou se a energia caiu no meio da última."""
    if not size:
        return _header()
    target.seek(size - 1)
    return b"" if target.read(1) == b"\n" else b"\r\n"


def _header():
    text = io.StringIO()
    csv.writer(text, delimiter=";").writerow(HEADER)
    return text.getvalue().encode("utf-8-sig")


def settle(home):
    """Junta tudo o que estiver em espera, antes de copiar os relatórios."""
    with suppress(OSError):
        for name in os.listdir(_folder(home)):
            if re.fullmatch(r"\d{4}-\d{2}\.csv\.espera", name):
                with locked(home, name[:7]) as path:
                    _add_waiting(path)


def record(home, event, name, prt="", width_cm=None, height_cm=None, seconds=None, now=None, note="", operator=""):
    """Acrescenta uma linha ao mês. Falso quando ela ficou em espera: o arquivo está preso, por exemplo no Excel."""
    stamp = time.localtime(now if now is not None else time.time())
    row = (time.strftime("%Y-%m-%d %H:%M:%S", stamp), _text(event), _text(name), _text(prt),
           _number(width_cm), _number(height_cm), _number(seconds), _text(note), _text(operator))
    folder = _folder(home)
    path = os.path.join(folder, time.strftime("%Y-%m", stamp) + ".csv")
    with _lock, _process_lock(path + ".lock"):
        os.makedirs(folder, exist_ok=True)
        text = io.StringIO()
        csv.writer(text, delimiter=";").writerow(row)
        if not os.path.exists(path + ".espera"):
            with suppress(PermissionError):
                with open(path, "a+b") as target:
                    target.write(_joint(target, target.seek(0, os.SEEK_END)) + text.getvalue().encode("utf-8"))
                return True
        with patiently(open, path + ".espera", "a+b") as target:
            size = target.seek(0, os.SEEK_END)
            target.write((_joint(target, size) if size else b"") + text.getvalue().encode("utf-8"))
        return not _add_waiting(path)


def _decode_report(raw):
    """Decode o prefixo lido, inclusive quando a escrita parou no BOM UTF-8."""
    for bom in (b"\xef\xbb\xbf", b"\xef\xbb", b"\xef"):
        if raw.startswith(bom):
            raw = raw[len(bom):]
            break
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    # Uma queda de energia deixa uma linha cortada no meio de um caractere, ou com
    # lixo. Só ela se perde: as de antes e as de depois continuam no relatório.
    good = []
    for line in raw.splitlines(keepends=True):
        try:
            good.append(line.decode("utf-8"))
        except UnicodeDecodeError:
            continue
    return "".join(good)


def stored_rows(raw):
    """Linhas inteiras do arquivo de um mês, com data e hora de verdade; cabeçalho e linhas danificadas ficam de fora."""
    return [tuple(row) for row in _report_rows(_decode_report(raw))
            if len(row) >= len(FIELDS) and re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", row[0])]


def _report_rows(text, *, allow_unterminated=True):
    """Lê registros independentes e ignora só a linha CSV danificada.

    Quando a leitura foi limitada por ``CSV_MAX_READ_BYTES``, a última linha
    pode ser apenas o prefixo de um registro. Um prefixo que já contenha todos
    os separadores ainda pareceria um registro válido ao ``csv.reader``; por
    isso ele só é aceito quando sabemos que o arquivo não foi truncado.
    """
    lines = text.splitlines()
    if (not allow_unterminated and lines
            and text and not text.endswith(("\n", "\r"))):
        lines.pop()
    for line in lines:
        try:
            row = next(csv.reader([line], delimiter=";", strict=True), None)
        except csv.Error:
            continue
        if row is not None:
            yield row


def month_csv(home, month):
    """CSV (texto) com o mês ``AAAA-MM`` inteiro."""
    if not isinstance(month, str) or not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", month):
        raise ValueError("Informe o mês como AAAA-MM.")
    return _period_csv(home, month)


def day_csv(home, day):
    """CSV (texto) só com as linhas do dia ``AAAA-MM-DD``; vazio além do cabeçalho se nada houve."""
    if not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise ValueError("Informe o dia como AAAA-MM-DD.")
    try:
        date.fromisoformat(day)
    except ValueError as exc:
        raise ValueError("Informe uma data real no formato AAAA-MM-DD.") from exc
    return _period_csv(home, day)


def _period_csv(home, period):
    path = os.path.join(_folder(home), period[:7] + ".csv")
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    writer.writerow(HEADER)
    try:
        with _lock, _process_lock(path + ".lock"):
            waiting = _add_waiting(path)
            # Read one bounded prefix. If decoding fails, keep the valid prefix so
            # complete earlier records remain available to the daily export.
            try:
                with open(path, "rb") as source:
                    raw = source.read(CSV_MAX_READ_BYTES)
                    truncated = bool(len(raw) == CSV_MAX_READ_BYTES and source.read(1))
            except FileNotFoundError:
                raw, truncated = _header() if waiting else b"", False
            if not truncated:
                raw += waiting
            text = _decode_report(raw)
            previous_limit = csv.field_size_limit()
            csv.field_size_limit(CSV_MAX_FIELD_SIZE)
            try:
                reader = iter(_report_rows(text, allow_unterminated=not truncated))
                first = next(reader, None)
                # Só o cabeçalho gerado pelo AutoRIP é metadado. Se um arquivo
                # legado ou parcialmente corrompido não o tiver, preserve a
                # primeira linha válida em vez de descartá-la silenciosamente.
                if first != list(HEADER):
                    reader = itertools.chain(() if first is None else (first,), reader)
                for row in reader:
                    # Relatórios anteriores às colunas Observação (7 campos) e
                    # Conta (8 campos) ganham as colunas vazias. Outras larguras
                    # indicam registros truncados ou inesperados.
                    if len(HEADER) - 2 <= len(row) < len(HEADER):
                        row += [""] * (len(HEADER) - len(row))
                    if len(row) != len(HEADER):
                        continue
                    if row[0].startswith(period) and len(row[0]) >= 19:
                        writer.writerow(row)
            finally:
                csv.field_size_limit(previous_limit)
    except FileNotFoundError:
        pass
    return "﻿" + out.getvalue()


def _parse_number(text):
    try:
        return float(text.replace(",", ".")) if text else None
    except ValueError:
        return None


def _film(row):
    """Largura e comprimento impressos na linha, em cm; (0, 0) sem medidas que se possam somar."""
    width, height = _parse_number(row[4]), _parse_number(row[5])
    if (width is None or height is None or not math.isfinite(width) or not math.isfinite(height)
            or width <= 0 or height <= 0):
        return 0.0, 0.0
    return width, height


ARTS_HEADER = ("Arte", "Observação", "Impressões", "Metros de filme", "Filme (m²)", "Custo do filme (R$)", "Valor a cobrar (R$)")


def _printed_arts(home, period):
    """{(arte, observação): [impressões, metros, m²]} do mês ou do dia, sem arredondar."""
    text = month_csv(home, period) if isinstance(period, str) and len(period) == 7 else day_csv(home, period)
    arts = {}
    for row in list(csv.reader(io.StringIO(text.lstrip("\ufeff")), delimiter=";"))[1:]:
        if not row[1].startswith("Impresso"):
            continue
        entry = arts.setdefault((re.sub(r"(?i)\.prt$", "", row[2]), row[7]), [0, 0.0, 0.0])
        width, height = _film(row)
        entry[0] += 1
        entry[1] += height / 100
        entry[2] += width * height / 10_000
    return arts


def arts_csv(home, period, price_per_m2=0.0, sale_per_m=0.0):
    """Quanto filme cada arte gastou no mês ``AAAA-MM`` ou no dia, para cobrar o cliente.

    Conta só o que foi impresso; reimpressões entram porque também gastam filme."""
    arts = _printed_arts(home, period)
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    writer.writerow(ARTS_HEADER)
    for (name, note), (count, meters, area) in sorted(arts.items(), key=lambda item: (-item[1][2], item[0])):
        writer.writerow((name, note, count, _number(meters), _number(area),
                         _number(area * price_per_m2) if price_per_m2 > 0 else "",
                         _number(meters * sale_per_m) if sale_per_m > 0 else ""))
    return "\ufeff" + out.getvalue()


CUSTOMERS_HEADER = ("Cliente ou observação", "Artes", *ARTS_HEADER[2:])


def customers(home, period):
    """Quem teve arte impressa no período, em ordem alfabética, com as artes de cada um; sem observação vem no fim."""
    found = {}
    for (name, note), (count, meters, area) in _printed_arts(home, period).items():
        note = re.sub(r"(?: · |^)Folha com \d+ peça\(s\) de \d+ arte\(s\)$", "", note)
        entry = found.setdefault(note.casefold(), {"name": note, "arts": [], "prints": 0, "meters": 0.0, "area": 0.0})
        entry["arts"].append({"name": name, "prints": count})
        entry["prints"] += count
        entry["meters"] += meters
        entry["area"] += area
    return sorted(found.values(), key=lambda item: (not item["name"], item["name"].casefold()))


def customers_csv(home, period, price_per_m2=0.0, sale_per_m=0.0):
    """O mesmo de ``arts_csv``, somado por cliente (a observação do trabalho): uma linha para cada cobrança."""
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    writer.writerow(CUSTOMERS_HEADER)
    for entry in customers(home, period):
        meters, area = entry["meters"], entry["area"]
        writer.writerow((entry["name"] or "(sem observação)", len(entry["arts"]), entry["prints"], _number(meters), _number(area),
                         _number(area * price_per_m2) if price_per_m2 > 0 else "",
                         _number(meters * sale_per_m) if sale_per_m > 0 else ""))
    return "\ufeff" + out.getvalue()


def seen(home):
    """(já houve RIP, já houve impressão) em qualquer mês do relatório."""
    try:
        names = sorted((name for name in os.listdir(_folder(home)) if re.fullmatch(r"\d{4}-\d{2}\.csv", name)), reverse=True)
    except OSError:
        return False, False
    rip = printed = False
    for name in names:
        try:
            with open(os.path.join(_folder(home), name), "rb") as source:
                raw = source.read(CSV_MAX_READ_BYTES)
        except OSError:
            continue
        printed = printed or b";Impresso" in raw
        rip = rip or printed or b";RIP;" in raw
        if printed:
            break
    return rip, printed


def month_summary(home, month):
    """Os mesmos totais de ``day_summary`` para o mês ``AAAA-MM``."""
    summary = _summary(month_csv(home, month))
    return dict(month=month, **summary)


def day_summary(home, day):
    """Totais do dia: RIPs, impressos (painel + agente), reimpressões e m² de filme impresso.

    ``by_account`` separa RIPs e impressos pela coluna Conta (linhas sem conta,
    inclusive as de versões antigas, não entram nessa divisão)."""
    return dict(day=day, **_summary(day_csv(home, day)))


def _summary(text):
    rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff")), delimiter=";"))[1:]
    summary = dict(rips=0, printed=0, reprints=0, errors=0, cancelled=0, film_m2=0.0, film_m=0.0)
    by_account = {}
    for row in rows:
        if len(row) < 6:
            continue
        event = row[1]
        account = row[8].strip() if len(row) > 8 else ""
        if account.startswith("'"):
            account = account[1:]            # _text neutralizou um nome com cara de fórmula
        counts = by_account.setdefault(account, {"rips": 0, "printed": 0, "film_m": 0.0}) if account else None
        if event == "RIP":
            summary["rips"] += 1
            if counts is not None:
                counts["rips"] += 1
        elif event.startswith("Impresso"):
            summary["printed"] += 1
            if counts is not None:
                counts["printed"] += 1
            width, height = _film(row)
            total = summary["film_m2"] + width * height / 10_000
            if math.isfinite(total):
                summary["film_m2"] = total
                summary["film_m"] += height / 100
                if counts is not None:
                    counts["film_m"] += height / 100
        elif event == "Reimpressão":
            summary["reprints"] += 1
        elif event == "Erro":
            summary["errors"] += 1
        elif event == "Cancelado":
            summary["cancelled"] += 1
    summary["film_m2"] = round(summary["film_m2"], 3)
    summary["film_m"] = round(summary["film_m"], 2)
    for counts in by_account.values():
        counts["film_m"] = round(counts["film_m"], 2)
    summary["by_account"] = {name: counts for name, counts in sorted(by_account.items(), key=lambda item: item[0].casefold())
                             if counts["rips"] or counts["printed"]}
    return summary
