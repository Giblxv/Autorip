"""Todo script do painel precisa compilar: um erro de sintaxe trava a tela inteira (v0.8.116)."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parents[1] / "autorip" / "ui"
NODE = shutil.which("node")
INLINE = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S)


def _scripts():
    html = (UI / "index.html").read_text(encoding="utf-8")
    inline = [(f"index.html, script {i}", code) for i, code in enumerate(INLINE.findall(html), 1)]
    assert inline, "o script principal do painel não foi encontrado em index.html"
    return inline + [(path.name, path.read_text(encoding="utf-8")) for path in sorted(UI.glob("*.js"))]


def _check(code, folder):
    path = folder / "script.js"
    path.write_text(code, encoding="utf-8")
    return subprocess.run([NODE, "--check", str(path)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=60)


def test_node_existe_na_integracao_continua():
    """Sem Node a conferência seria pulada em silêncio; nos testes do GitHub isso é erro."""
    if not os.environ.get("CI"):
        pytest.skip("só vale nos testes do GitHub")
    assert NODE


@pytest.mark.skipif(NODE is None, reason="precisa do Node.js")
@pytest.mark.parametrize("name, code", _scripts(), ids=lambda value: value if len(value) < 60 else "")
def test_script_do_painel_compila(name, code, tmp_path):
    result = _check(code, tmp_path)
    assert result.returncode == 0, f"{name}: {result.stderr}"


@pytest.mark.skipif(NODE is None, reason="precisa do Node.js")
def test_a_conferencia_pega_uma_chave_sobrando(tmp_path):
    assert _check("function a(){return 1}}\n", tmp_path).returncode != 0
