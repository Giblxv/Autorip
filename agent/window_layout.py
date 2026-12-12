"""Helpers puros para dimensionar a janela do agente PrintExp."""


def initial_window_size(screen_width, screen_height):
    """Tamanho e mínimos da janela limitados à tela em resoluções compactas."""
    width = max(1, min(1180, int(screen_width) - 100))
    height = max(1, min(790, int(screen_height) - 100))
    return width, height, min(860, width), min(600, height)
