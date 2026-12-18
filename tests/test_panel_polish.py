"""Série de ajustes do painel (identidade CMYK, legibilidade, teclado, celular)."""
import re
from pathlib import Path

from autorip import server

UI = Path(server.__file__).resolve().parent / "ui"
CSS = (UI / "looney.css").read_text(encoding="utf-8")
HTML = (UI / "index.html").read_text(encoding="utf-8")


def _rule(selector):
    match = re.search(re.escape(selector) + r"\{([^}]*)\}", CSS)
    assert match, f"regra {selector} ausente"
    return match.group(1)


def _luminance(hex_color):
    value = hex_color.lstrip("#")
    channels = [int(value[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= .03928 else ((c + .055) / 1.055) ** 2.4 for c in channels]
    return .2126 * lin[0] + .7152 * lin[1] + .0722 * lin[2]


def _contrast(a, b):
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + .05) / (lb + .05)


def _var(name):
    return re.search(r"--" + name + r":(#[0-9a-fA-F]{6})", CSS).group(1)


def test_observacao_do_pedido_e_etiqueta_legivel():
    """Antes: texto quase preto (--k) direto no cartão roxo, 1,2:1."""
    note = _rule(".job-note")
    assert "color:var(--k)" in note and "background:var(--y)" in note and "border:2px solid var(--k)" in note
    assert _contrast(_var("k"), _var("y")) >= 7
    assert "font-size:12px" in _rule(".job small")


def test_secoes_recolhiveis_parecem_clicaveis_e_tem_alvo_minimo():
    """Antes: texto cinza de 21px de altura, sem cara de controle."""
    for box in ("doneBox", "errorBox", "printedBox"):
        assert f'<details id="{box}" class="fold"' in HTML
    summary = _rule(".fold>summary")
    assert "min-height:36px" in summary and "display:flex" in summary and "color:var(--text)" in summary
    assert "transform:rotate(90deg)" in _rule(".fold[open]>summary::before")
    assert "#printedBox summary{" not in CSS and "#doneBox summary{" not in CSS


def test_botoes_repetidos_tem_nome_acessivel_unico():
    # Leitor de tela/Tab: "Abrir", "Abrir" e "✔ Impresso" sem contexto não dizem o que vão fazer.
    assert 'data-folder="hot_folder" aria-label="Abrir pasta de entrada"' in HTML
    assert 'data-folder="output_folder" aria-label="Abrir pasta de saída"' in HTML
    assert 'done.setAttribute("aria-label","Marcar "+p.name+" como impresso")' in HTML


def test_selo_offline_diz_que_e_o_modo_e_nao_queda_do_servidor():
    # "OFFLINE" ao lado de "Servidor local conectado" parecia contradição.
    assert '"📴 OFFLINE"' not in HTML
    assert 'o.textContent="📴 Modo offline"' in HTML
    tag = HTML.split('<span id="off"', 1)[1].split(">", 1)[0]
    assert "integrações externas" in tag and "RIP e a impressão seguem" in tag


def test_miniatura_carregando_mostra_reticula_e_nao_imagem_quebrada():
    rule = _rule(".pq img:not([src]),#jobs img:not([src])")
    assert "content:url(" in rule and "color:transparent" in rule
    assert "var(--c)" in rule and "var(--m)" in rule  # retícula ciano/magenta


def test_apagar_prt_fica_afastado_e_avisa_que_e_definitivo():
    assert "margin-left:16px" in _rule(".pq .bt [data-action=delete]")
    assert "pede senha" not in HTML  # a dica antiga prometia uma senha que não existe
    assert "Não dá para desfazer" in HTML and "use ✔ Impresso" in HTML


def test_contadores_das_filas_dizem_o_que_contam():
    assert '<span class="cnt" id="pqn" data-unit="a imprimir">' in HTML
    assert '<span class="cnt" id="ripCount" data-unit="na fila"' in HTML
    rule = _rule(".cnt[data-unit]::after")
    assert 'attr(data-unit)' in rule and "var(--muted)" in rule
    assert _contrast(_var("muted"), _var("raised")) >= 4.5


def test_aviso_dura_conforme_o_texto_pausa_e_fecha():
    assert "Math.min(15000,Math.max(6000,String(message).length*70))" in HTML
    assert "n.onclick=hideNotice" in HTML and "n.onpointerenter=()=>clearTimeout(noticeTimer)" in HTML
    assert "cursor:pointer" in _rule("#notice:not(:empty)")


def test_busca_do_historico_ignora_acentos():
    assert 'normalize("NFD").replace(/[\\u0300-\\u036f]/g,"")' in HTML
    assert "foldText(row.dataset.name).includes(q)" in HTML
    assert 'Nada com "${raw}" no histórico.' in HTML  # mostra o que a pessoa digitou


def test_registro_rola_pelo_teclado_e_copiar_tem_contexto():
    assert '<div class="logbox" id="log" tabindex="0" role="region" aria-label="Registro de eventos' in HTML
    assert 'onclick="copyLog()" aria-label="Copiar registro"' in HTML


def test_soltar_arquivo_fora_da_area_nao_abre_a_imagem_por_cima_do_painel():
    assert 'window.addEventListener("dragover",e=>{if(hasFiles(e)&&!dz.contains(e.target)){e.preventDefault();e.dataTransfer.dropEffect="none"}})' in HTML
    assert 'window.addEventListener("drop",e=>{done();if(hasFiles(e)&&!dz.contains(e.target)){e.preventDefault();' in HTML
    rule = _rule("body.dragging-files #drop")
    assert "var(--m)" in rule and "var(--y)" in rule


def test_opcoes_das_configuracoes_tem_alvo_de_toque():
    assert "width:18px" in _rule("input[type=checkbox]")
    assert "min-height:28px" in _rule("#dlg label:has(>input[type=checkbox])")
    coarse = CSS.split("@media(pointer:coarse){", 1)[1]
    assert "#dlg label:has(>input[type=checkbox]){min-height:44px}" in coarse


def test_fechar_configuracoes_com_alteracao_pede_confirmacao():
    assert 'onclick="closeCfgDialog()">Fechar</button>' in HTML
    assert ';cfgBaseline=cfgSnapshot()}' in HTML  # retrato tirado ao terminar de montar (e após salvar)
    assert '$("dlg").addEventListener("cancel"' in HTML  # Esc também pergunta
    assert "Descartar as alterações não salvas das Configurações?" in HTML


def test_rotulos_do_envio_ficam_junto_do_proprio_campo():
    rule = _rule("#uploadDlg label")
    assert "display:block" in rule and "margin:16px 0 6px" in rule  # 16px acima > 6px até o campo


def test_convite_para_arrastar_some_no_toque():
    assert '<span class="drag-hint"> ou arraste a arte aqui</span>' in HTML
    assert "@media(pointer:coarse) and (hover:none){.drag-hint{display:none}}" in CSS
