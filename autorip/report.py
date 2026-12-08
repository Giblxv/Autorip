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
HEADER = ("Data e hora", "Evento", "Arquivo", "PRT", "Largura (cm)", "Altura (cm)", "Duração (s)")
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


def record(home, event, name, prt="", width_cm=None, height_cm=None, seconds=None, now=None):
    stamp = time.localtime(now if now is not None else time.time())
    row = (time.strftime("%Y-%m-%d %H:%M:%S", stamp), _text(event), _text(name), _text(prt),
           _number(width_cm), _number(height_cm), _number(seconds))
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
