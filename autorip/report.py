"""Relatório de produção: um CSV por mês com cada RIP, impressão e reimpressão.

Fica em ``<home>/relatorios/AAAA-MM.csv`` (separador ``;`` e vírgula decimal,
como o Excel em português espera). Só acrescenta linhas; falhas de disco viram
aviso no log e nunca interrompem a produção.
"""
from __future__ import annotations

import csv
import io
import os
import re
import threading
import time

FIELDS = ("data_hora", "evento", "arquivo", "prt", "largura_cm", "altura_cm", "duracao_s")
HEADER = ("Data e hora", "Evento", "Arquivo", "PRT", "Largura (cm)", "Altura (cm)", "Duração (s)", "Observação", "Conta")
_lock = threading.Lock()


def _folder(home):
    return os.path.join(home, "relatorios")


def _number(value):
    if value is None or value == "":
        return ""
    return f"{float(value):.2f}".replace(".", ",")


def _text(value):
    """Nome de arquivo como texto puro: o Excel executaria ``=``, ``+``, ``-``, ``@`` como fórmula."""
    value = str(value).replace("\r", " ").replace("\n", " ")
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t") else value


def record(home, event, name, prt="", width_cm=None, height_cm=None, seconds=None, now=None, note="", operator=""):
    stamp = time.localtime(now if now is not None else time.time())
    row = (time.strftime("%Y-%m-%d %H:%M:%S", stamp), _text(event), _text(name), _text(prt),
           _number(width_cm), _number(height_cm), _number(seconds), _text(note), _text(operator))
    folder = _folder(home)
    path = os.path.join(folder, time.strftime("%Y-%m", stamp) + ".csv")
    with _lock:
        os.makedirs(folder, exist_ok=True)
        new = not os.path.exists(path)
        with open(path, "a", encoding="utf-8-sig" if new else "utf-8", newline="") as target:
            writer = csv.writer(target, delimiter=";")
            if new:
                writer.writerow(HEADER)
            writer.writerow(row)


def day_csv(home, day):
    """CSV (texto) só com as linhas do dia ``AAAA-MM-DD``; vazio além do cabeçalho se nada houve."""
    if not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise ValueError("Informe o dia como AAAA-MM-DD.")
    path = os.path.join(_folder(home), day[:7] + ".csv")
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    writer.writerow(HEADER)
    try:
        with _lock, open(path, encoding="utf-8-sig", newline="") as source:
            reader = csv.reader(source, delimiter=";")
            next(reader, None)
            for row in reader:
                if row and row[0].startswith(day):
                    writer.writerow(row)
    except FileNotFoundError:
        pass
    return "﻿" + out.getvalue()


def _parse_number(text):
    try:
        return float(text.replace(",", ".")) if text else None
    except ValueError:
        return None


def day_summary(home, day):
    """Totais do dia: RIPs, impressos (painel + agente), reimpressões e m² de filme impresso.

    ``by_account`` separa RIPs e impressos pela coluna Conta (linhas sem conta,
    inclusive as de versões antigas, não entram nessa divisão)."""
    rows = list(csv.reader(io.StringIO(day_csv(home, day).lstrip("\ufeff")), delimiter=";"))[1:]
    summary = dict(day=day, rips=0, printed=0, reprints=0, errors=0, cancelled=0, film_m2=0.0)
    by_account = {}
    for row in rows:
        if len(row) < 6:
            continue
        event = row[1]
        account = row[8].strip() if len(row) > 8 else ""
        if account.startswith("'"):
            account = account[1:]            # _text neutralizou um nome com cara de fórmula
        counts = by_account.setdefault(account, {"rips": 0, "printed": 0}) if account else None
        if event == "RIP":
            summary["rips"] += 1
            if counts is not None:
                counts["rips"] += 1
        elif event.startswith("Impresso"):
            summary["printed"] += 1
            if counts is not None:
                counts["printed"] += 1
            width, height = _parse_number(row[4]), _parse_number(row[5])
            if width and height and width > 0 and height > 0:
                summary["film_m2"] += width * height / 10_000
        elif event == "Reimpressão":
            summary["reprints"] += 1
        elif event == "Erro":
            summary["errors"] += 1
        elif event == "Cancelado":
            summary["cancelled"] += 1
    summary["film_m2"] = round(summary["film_m2"], 3)
    summary["by_account"] = {name: counts for name, counts in sorted(by_account.items(), key=lambda item: item[0].casefold())
                             if counts["rips"] or counts["printed"]}
    return summary
