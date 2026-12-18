"""Arte ilegível: o operador lê o que fazer, em português, sem caminhos internos."""
import json
import os
import re
from pathlib import Path

import pytest

from autorip import server
from autorip.imaging import Image
from conftest import wait_for_job
from tests.test_server import panel, request  # noqa: F401  (fixture)

UI = Path(server.__file__).resolve().parent / "ui"


@pytest.mark.parametrize("exc, expected", [
    (Image.UnidentifiedImageError("cannot identify image file '/tmp/x/.upload.part'"), "Não é uma imagem válida"),
    (OSError("image file is truncated (12 bytes not processed)"), "incompleta ou corrompida"),
    (OSError("Truncated File Read"), "incompleta ou corrompida"),
    (SyntaxError("broken PNG file"), "incompleta ou corrompida"),
    (OSError("decoder error -2"), "incompleta ou corrompida"),
    (OSError("decoding error when reading image file"), "incompleta ou corrompida"),
])
def test_erros_de_imagem_viram_instrucao_para_o_operador(exc, expected):
    message = server.operator_image_error(exc)
    assert expected in message and "envie outra vez" in message
    assert "/tmp" not in message


@pytest.mark.parametrize("exc", [
    OSError(28, "No space left on device"),      # falha do sistema: não é culpa da arte
    PermissionError(13, "Permission denied"),
    ValueError("largura invalida"),
    RuntimeError("truncated"),
    OSError("decoder libtiff not available"),                 # Pillow sem o codec: problema da instalação
    Image.UnidentifiedImageError("cannot identify image file 'a.webp' because WEBP support not installed"),
])
def test_outros_erros_mantem_a_mensagem_original(exc):
    assert server.operator_image_error(exc) is None


def test_upload_de_arquivo_que_nao_e_imagem_explica_e_nao_vaza_caminho(panel, app):
    app.tokens.add("sessao-erro")
    headers = {"X-Token": "sessao-erro", "Content-Type": "application/octet-stream"}
    status, body, _ = request(panel, "/api/upload?name=cliente.png", "POST", b"nao e imagem", headers)
    error = json.loads(body)["error"]
    assert status == 400
    assert error.startswith("Não é uma imagem válida")
    assert ".upload.part" not in error and app.home not in error
    assert not app.jobs
    assert not [name for _, _, names in os.walk(app.inbox) for name in names]


def test_upload_de_imagem_cortada_pede_para_copiar_de_novo(panel, app, sample_png):
    app.tokens.add("sessao-cortada")
    headers = {"X-Token": "sessao-cortada", "Content-Type": "application/octet-stream"}
    cut = sample_png.read_bytes()[:60]
    status, body, _ = request(panel, "/api/upload?name=cortada.png", "POST", cut, headers)
    assert status == 400
    assert "incompleta ou corrompida" in json.loads(body)["error"]


def test_arte_quebrada_na_fila_mostra_erro_em_portugues(app):
    path = os.path.join(app.s.hot_folder, "cliente-lixo.png")
    with open(path, "wb") as output:
        output.write(b"lixo")
    job = wait_for_job(app.enqueue(path))
    assert job["status"] == "erro"
    assert job["error"].startswith("Não é uma imagem válida")
    assert app.s.hot_folder not in job["error"]
    assert any("UnidentifiedImageError" in line for line in app.log_lines), "o detalhe técnico continua no registro"


def test_painel_aceita_webp_como_anuncia():
    uploads = (UI / "uploads.js").read_text(encoding="utf-8")
    html = (UI / "index.html").read_text(encoding="utf-8")
    pattern = re.search(r"!/\^\.\+\\\.\(([^)]*)\)\$/i\.test\(file\.name\)", uploads).group(1)
    assert pattern.split("|") == ["png", "jpe?g", "tiff?", "webp"]
    assert "WebP" in html.split('id="drop"')[1][:200]
    assert "Formatos: PNG, JPEG, TIFF e WebP." in html


def test_primeiro_acesso_diz_criar_conta_e_impresso_aponta_o_historico():
    html = (UI / "index.html").read_text(encoding="utf-8")
    assert '<h2 id="dlgTitle"' in html and 'id="loginBtn"' in html
    assert '$("dlgTitle").textContent=hasAccounts?"👤 Entrar":"👤 Criar conta"' in html
    assert '$("loginBtn").textContent=hasAccounts?"Entrar":"Criar conta"' in html
    assert '$("dlgTitle").textContent="⚙ Configurações"' in html
    # /api/state pode chegar depois do login aberto: o login é redesenhado com as contas reais.
    assert "function renderLogin()" in html and "loginShape!==" in html
    assert "foi para o Histórico de impressos" in html
