"""v0.8.109: polimento visual (unslop) e movimento discreto (motion-design)."""
import re
from pathlib import Path

from autorip import server

UI = Path(server.__file__).parent / "ui"


def _html():
    return (UI / "index.html").read_text(encoding="utf-8")


def _css():
    return (UI / "looney.css").read_text(encoding="utf-8")


def test_cabecalho_tem_uma_acao_principal_colorida():
    header = re.search(r"<header>(.*?)</header>", _html(), re.S).group(1)
    colored = re.findall(r'<button class="(c|m)"[^>]*>', header)
    visible = [tag for tag in re.findall(r'<button class="(?:c|m)"([^>]*)>', header) if " hidden" not in tag]
    assert 'id="openUpload"' in "".join(visible) and len(visible) == 1, colored


def test_sem_emoji_de_comemoracao_nem_exclamacao_nos_avisos():
    html = _html()
    assert "🎉" not in html and '"Salvo!' not in html and "enviada!" not in html


def test_trabalho_novo_entra_e_mudanca_pisca_uma_vez():
    html = _html()
    assert 'e.className="job"+(first?"":entry?" job-changed":" job-enter")' in html
    css = _css()
    for name in ("jobEnter", "jobChanged", "dialogIn", "noticeIn"):
        assert f"@keyframes {name}" in css


def test_movimento_respeita_reduzir_movimento():
    css = _css()
    rules = re.findall(r"@media\(prefers-reduced-motion:reduce\)\{(.*?)\}\}", css, re.S)
    joined = " ".join(rules)
    for selector in (".job-enter", ".job-changed", "dialog[open]", "#notice:not(:empty)"):
        assert selector in joined
    assert "transition:none!important" in joined          # regra geral anterior continua valendo


def test_animacoes_novas_so_usam_transform_opacidade_e_cor():
    css = _css()
    block = css[css.index("/* Polimento (unslop)"):]
    keyframes = re.findall(r"@keyframes \w+\{(.*?)\}\}", block, re.S)
    props = set(re.findall(r"([a-z-]+):", " ".join(keyframes)))
    assert props <= {"opacity", "transform", "background-color"}, props


def test_observacao_do_trabalho_legivel_no_cartao_escuro():
    # O cartão da fila usa fundo var(--raised); texto var(--k) (quase preto) sumia.
    rule = re.search(r"\.job-note\{([^}]*)\}", _css()).group(1)
    assert "color:var(--y)" in rule
