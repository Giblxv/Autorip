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


def test_movimento_segue_o_mouse_so_com_mouse_e_sem_reduzir_movimento():
    js = (UI / "motion.js").read_text(encoding="utf-8")
    css = (UI / "looney.css").read_text(encoding="utf-8")
    assert '<script src="/motion.js" defer></script>' in _html()
    assert "/motion.js" in server.UI_ASSETS
    # Só com ponteiro fino e sem "reduzir movimento"; o laço para quando assenta e com a aba oculta.
    assert "(hover:hover) and (pointer:fine)" in js and "prefers-reduced-motion:reduce" in js
    assert "if(moving)schedule()" in js and "document.hidden" in js
    assert "passive:true" in js and "tap-ring" in js
    # Tudo que segue o mouse fica atrás de .motion-on e some com "reduzir movimento".
    assert ".motion-on .card.lit::before" in css and ".motion-on .job.lit::before" in css
    assert re.search(r"prefers-reduced-motion:reduce\)\{#glow,\.card::before,\.card::after\{display:none\}", css)
