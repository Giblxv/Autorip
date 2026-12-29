"""Serviço fora do ar ou anexo ruim não é martelado a cada volta."""
from types import SimpleNamespace
import urllib.error

import pytest

from autorip import integrations, updater
from autorip.config import Settings


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(value=1000.0)
    monkeypatch.setattr(integrations, "_SERVICE_BACKOFF", integrations.Backoff(300, clock=lambda: now.value))
    monkeypatch.setattr(integrations, "_ITEM_BACKOFF", integrations.Backoff(3600, clock=lambda: now.value))
    return now


def test_espera_dobra_ate_o_limite_e_zera_no_sucesso(clock):
    backoff = integrations.Backoff(300, clock=lambda: clock.value)
    assert [backoff.failed("x") for _ in range(7)] == [0, 30, 60, 120, 240, 300, 300]
    assert not backoff.ready("x") and backoff.ready("y")
    clock.value += 300
    assert backoff.ready("x")
    backoff.succeeded("x")
    assert backoff.failed("x") == 0


def fill(home, count, services=("webhook",)):
    for index in range(count):
        integrations.outbox_add(str(home), {"id": f"j{index}", "name": f"{index}.png"}, {}, services=set(services))


def test_servico_fora_do_ar_recebe_uma_tentativa_por_volta(tmp_path, monkeypatch, clock):
    settings, calls = Settings(offline_mode=False, webhook_url="https://example.invalid/h"), []
    fill(tmp_path, 5)
    down = [True]

    def req(url, *args, **kwargs):
        calls.append(url)
        if down[0]:
            raise urllib.error.URLError("fora do ar")

    monkeypatch.setattr(integrations, "_req", req)
    integrations.outbox_flush(settings, str(tmp_path), lambda *_: None)
    assert len(calls) == 1                              # e não 5 tempos limite em fila
    integrations.outbox_flush(settings, str(tmp_path), lambda *_: None)
    integrations.outbox_flush(settings, str(tmp_path), lambda *_: None)
    assert len(calls) == 2                              # a partir daí espera 30 s
    down[0] = False
    settings.webhook_url = "https://example.invalid/novo"      # endereço corrigido: tenta na hora
    assert integrations.outbox_flush(settings, str(tmp_path), lambda *_: None) == 5
    assert integrations.outbox_load(str(tmp_path)) == []


def test_aviso_recusado_nao_segura_os_outros(tmp_path, monkeypatch, clock):
    settings = Settings(offline_mode=False, webhook_url="https://example.invalid/h")
    fill(tmp_path, 3)

    def req(url, payload, *args, **kwargs):
        if payload["name"] == "0.png":
            raise urllib.error.HTTPError(url, 400, "Bad Request", {}, None)

    monkeypatch.setattr(integrations, "_req", req)
    assert integrations.outbox_flush(settings, str(tmp_path), lambda *_: None) == 2
    assert [item["job"]["name"] for item in integrations.outbox_load(str(tmp_path))] == ["0.png"]


def test_fila_cheia_de_um_servico_retirado_aceita_avisos_novos(tmp_path, monkeypatch):
    monkeypatch.setattr(integrations, "MAX_OUTBOX_ITEMS", 3)
    fill(tmp_path, 3, ("Jira",))
    assert integrations.outbox_add(str(tmp_path), {"id": "novo", "name": "novo.png"}, {}, services={"webhook"})
    assert [item["job"]["name"] for item in integrations.outbox_load(str(tmp_path))] == ["1.png", "2.png", "novo.png"]
    with pytest.raises(ValueError, match="limite"):      # os que ainda podem ser entregues nunca saem
        integrations.outbox_add(str(tmp_path), {"id": "outro"}, {}, services={"Jira", "webhook"})


def test_anexo_ruim_do_trello_nao_e_baixado_a_cada_volta(tmp_path, monkeypatch, clock):
    settings = Settings(offline_mode=False, trello_key="K", trello_token="T", trello_in_list="IN",
                        hot_folder=str(tmp_path / "in"))
    cards = [{"name": "c", "attachments": [{"id": "ruim", "name": "ruim.png", "url": "https://trello.com/a.png"}]}]
    downloads, lines = [], []
    monkeypatch.setattr(integrations, "_req", lambda *a, **k: cards)

    def download(url, *args, **kwargs):
        downloads.append(url)
        raise ValueError("Anexo Trello excede 200 MiB.")

    monkeypatch.setattr(integrations, "_download_attachment", download)
    for _ in range(20):
        integrations.pull_trello(settings, set(), lines.append, seen_home=str(tmp_path))
        clock.value += 10
    assert len(downloads) == 4                          # em 0, 10, 40 e 100 s, em vez de 20 vezes
    assert all("ruim.png" in line for line in lines)


def test_instalador_antigo_e_apagado_quando_chega_o_novo(tmp_path):
    folder = tmp_path / "updates"
    folder.mkdir()
    for name in ("AutoRIP_Setup-v0.8.100.exe", "AutoRIP_Setup-0.8.101.exe", "AutoRIP_Setup-v0.8.102.exe", "meu-arquivo.exe"):
        (folder / name).write_bytes(b"x")
    updater._remove_old_installers(str(tmp_path), keep=str(folder / "AutoRIP_Setup-v0.8.102.exe"))
    assert sorted(item.name for item in folder.iterdir()) == ["AutoRIP_Setup-v0.8.102.exe", "meu-arquivo.exe"]
