"""Helpers puros para dimensionar a janela do agente PrintExp."""
from datetime import datetime, timezone


def initial_window_size(screen_width, screen_height):
    """Tamanho e mínimos da janela limitados à tela em resoluções compactas."""
    width = max(1, min(1180, int(screen_width) - 100))
    height = max(1, min(790, int(screen_height) - 100))
    return width, height, min(860, width), min(600, height)


def display_time(value):
    """Formata ISO para o horário local, preservando texto fora do intervalo civil."""
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone().strftime("%d/%m %H:%M:%S")
    except (ValueError, TypeError, OverflowError, OSError):
        return str(value or "")
