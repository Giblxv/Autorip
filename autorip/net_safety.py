"""Regras de rede comuns às integrações, ao agente de IA e ao atualizador."""
import ipaddress
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Não segue redirecionamentos: a credencial só vai para o host configurado."""

    def redirect_request(self, request, response, code, message, headers, newurl):
        return None


def is_loopback_host(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
