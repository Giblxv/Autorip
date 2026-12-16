"""Ativos do painel: memória, revalidação por ETag e a arte de fundo."""
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from autorip import server
from tests.test_server import panel, request  # noqa: F401  (fixture)


def test_ativos_revalidam_com_304_sem_reenviar_corpo(panel):
    for path in ("/", "/looney.css", "/planner.js", "/brand-mark.png", "/backdrop.webp"):
        status, body, headers = request(panel, path)
        assert status == 200 and body
        assert headers["Cache-Control"] == "no-cache"
        assert headers["X-Content-Type-Options"] == "nosniff"
        etag = headers["ETag"]
        status, body, headers = request(panel, path, headers={"If-None-Match": etag})
        assert status == 304 and body == b""
        assert headers["ETag"] == etag


def test_painel_tem_atalho_de_navegacao_por_teclado(panel):
    status, body, headers = request(panel, "/")
    assert status == 200
    html = body.decode("utf-8")
    assert '<a class="skip-link" href="#dashboard">Ir para o painel</a>' in html
    assert '<main id="dashboard" tabindex="-1" aria-label="Painel do AutoRIP">' in html

    status, css, headers = request(panel, "/looney.css")
    assert status == 200
    styles = css.decode("utf-8")
    assert ".skip-link:focus" in styles
    assert "prefers-reduced-motion:reduce" in styles


def test_arte_de_fundo_e_webp_e_cabe_no_limite(panel):
    status, body, headers = request(panel, "/backdrop.webp")
    assert status == 200
    assert headers.get_content_type() == "image/webp"
    assert body[:4] == b"RIFF" and body[8:12] == b"WEBP"
    assert len(body) <= server.UI_ASSETS["/backdrop.webp"][2]


def test_ativo_acima_do_limite_nao_e_servido(monkeypatch, tmp_path):
    (tmp_path / "autorip" / "ui").mkdir(parents=True)
    (tmp_path / "autorip" / "ui" / "brand-mark.png").write_bytes(b"x" * (256 * 1024 + 1))
    monkeypatch.setattr(server, "res_path", lambda *p: str(tmp_path.joinpath("autorip", *p)))
    monkeypatch.setattr(server, "_ui_asset_cache", {})
    assert server._ui_asset("/brand-mark.png") is False
    assert server._ui_asset("/server.py") is None


def test_ativo_e_lido_do_disco_uma_unica_vez(monkeypatch):
    monkeypatch.setattr(server, "_ui_asset_cache", {})
    opened = []
    real_open = open

    def counting_open(path, *args, **kwargs):
        opened.append(path)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", counting_open)
    first = server._ui_asset("/looney.css")
    second = server._ui_asset("/looney.css")
    assert first == second and first[1].startswith("text/css")
    assert len([p for p in opened if str(p).endswith("looney.css")]) == 1


def test_primeiro_carregamento_concorrente_do_mesmo_asset_e_deduplicado(monkeypatch, tmp_path):
    ui = tmp_path / "autorip" / "ui"
    ui.mkdir(parents=True)
    (ui / "planner.js").write_bytes(b"const ready = true;")
    monkeypatch.setattr(server, "res_path", lambda *p: str(tmp_path.joinpath("autorip", *p)))
    monkeypatch.setattr(server, "_ui_asset_cache", {})
    monkeypatch.setattr(server, "_ui_asset_inflight", {})
    monkeypatch.setattr(server, "SERVER_METRICS", server.ServerMetrics())
    opened = []
    first_read_started = threading.Event()
    release_read = threading.Event()
    real_open = open

    def blocking_open(path, *args, **kwargs):
        if str(path).endswith("planner.js"):
            opened.append(path)
            first_read_started.set()
            assert release_read.wait(timeout=2)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", blocking_open)
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(server._ui_asset, "/planner.js") for _ in range(6)]
        assert first_read_started.wait(timeout=2)
        release_read.set()
        results = [future.result(timeout=2) for future in futures]

    assert all(result == results[0] for result in results)
    assert len(opened) == 1
    assert server._ui_asset_inflight == {}
    assert server.SERVER_METRICS.snapshot()["assets"]["coalesced"] == 5


def test_falha_inesperada_do_loader_e_repassada_a_todos_os_waiters(monkeypatch, tmp_path):
    ui = tmp_path / "autorip" / "ui"
    ui.mkdir(parents=True)
    (ui / "planner.js").write_bytes(b"const ready = true;")
    monkeypatch.setattr(server, "res_path", lambda *p: str(tmp_path.joinpath("autorip", *p)))
    monkeypatch.setattr(server, "_ui_asset_cache", {})
    monkeypatch.setattr(server, "_ui_asset_inflight", {})
    first_read_started = threading.Event()
    release_read = threading.Event()
    failure = RuntimeError("falha inesperada ao ler asset")
    real_open = open

    def failing_open(path, *args, **kwargs):
        if str(path).endswith("planner.js"):
            first_read_started.set()
            assert release_read.wait(timeout=2)
            raise failure
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", failing_open)
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(server._ui_asset, "/planner.js") for _ in range(6)]
        assert first_read_started.wait(timeout=2)
        release_read.set()
        errors = []
        for future in futures:
            try:
                future.result(timeout=2)
            except RuntimeError as exc:
                errors.append(exc)

    assert len(errors) == len(futures)
    assert all(str(error) == str(failure) for error in errors)
    assert server._ui_asset_inflight == {}
    assert server._ui_asset_cache == {}


def test_cache_de_assets_remove_os_mais_antigos_quando_excede_orcamento(monkeypatch, tmp_path):
    ui = tmp_path / "autorip" / "ui"
    ui.mkdir(parents=True)
    (ui / "planner.js").write_bytes(b"a" * 7)
    (ui / "uploads.js").write_bytes(b"b" * 7)
    monkeypatch.setattr(server, "res_path", lambda *p: str(tmp_path.joinpath("autorip", *p)))
    monkeypatch.setattr(server, "MAX_UI_ASSET_CACHE_BYTES", 10)
    monkeypatch.setattr(server, "_ui_asset_cache", {})

    first = server._ui_asset("/planner.js")
    second = server._ui_asset("/uploads.js")

    assert first[0] == b"a" * 7 and second[0] == b"b" * 7
    assert list(server._ui_asset_cache) == ["uploads.js"]


def test_cache_de_assets_promove_hit(monkeypatch, tmp_path):
    ui = tmp_path / "autorip" / "ui"
    ui.mkdir(parents=True)
    (ui / "planner.js").write_bytes(b"a" * 6)
    (ui / "uploads.js").write_bytes(b"b" * 6)
    monkeypatch.setattr(server, "res_path", lambda *p: str(tmp_path.joinpath("autorip", *p)))
    monkeypatch.setattr(server, "MAX_UI_ASSET_CACHE_BYTES", 10)
    monkeypatch.setattr(server, "_ui_asset_cache", {})

    server._ui_asset("/planner.js")
    server._ui_asset("/uploads.js")
    server._ui_asset("/planner.js")

    assert list(server._ui_asset_cache) == ["planner.js"]


def test_asset_individual_maior_que_orcamento_e_servido_sem_cache(monkeypatch, tmp_path):
    ui = tmp_path / "autorip" / "ui"
    ui.mkdir(parents=True)
    (ui / "planner.js").write_bytes(b"a" * 11)
    monkeypatch.setattr(server, "res_path", lambda *p: str(tmp_path.joinpath("autorip", *p)))
    monkeypatch.setattr(server, "MAX_UI_ASSET_CACHE_BYTES", 10)
    monkeypatch.setattr(server, "_ui_asset_cache", {})

    result = server._ui_asset("/planner.js")

    assert result[0] == b"a" * 11
    assert server._ui_asset_cache == {}


def test_configuracoes_exportam_sem_segredos_e_importam_validando(panel):  # noqa: F811
    status, body, _ = request(panel, "/")
    html = body.decode("utf-8")
    assert 'onclick="exportCfg()"' in html and 'id="cfgImport"' in html
    assert 'k.startsWith("_")||CFG_EXPORT_SKIP.has(k))continue' in html
    # segredos ficam de fora pelo nome; vazios comuns (ex.: icc_path) viajam para limpar o destino
    skip = re.search(r"const CFG_EXPORT_SKIP=new Set\((\[[^\]]*\])\)", html).group(1)
    assert set(json.loads(skip)) == {"ai_accounts", *server.SECRET_FIELDS}
    assert "parsed.autorip_settings===1" in html


def test_historico_tem_busca_e_resumo(panel):  # noqa: F811
    html = request(panel, "/")[1].decode("utf-8")
    css = server._ui_asset("/looney.css")[0].decode("utf-8")
    assert 'id="printedFilter"' in html and 'oninput="filterPrinted()"' in html
    assert 'id="daySummary"' in html and "/api/report/summary" in html
    assert ".printed-row[hidden]{display:none}" in css               # flex não pode vencer o hidden
    assert "<h3>Avisos e limpeza</h3>" in html


def test_atalhos_de_teclado_ignoram_campos_e_dialogos(panel):  # noqa: F811
    html = request(panel, "/")[1].decode("utf-8")
    assert 'e.key==="?"' in html and 'e.key==="/"' in html and '$("file").click()' in html
    assert '/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName)' in html and 'document.querySelector("dialog[open]")' in html
    assert "<kbd>?</kbd> ajuda" in html


def test_painel_indica_corpos_http_incompletos_por_causa(panel):
    html = request(panel, "/")[1].decode("utf-8")
    assert 'id="httpIncomplete"' in html
    assert 'renderHTTPIncomplete(d.server)' in html
    assert 'incomplete_bodies' in html
    assert 'premature_eof_bodies' in html
    assert 'body_timeouts' in html
    assert 'role="status" aria-live="polite"' in html


def test_painel_legivel_e_tocavel_no_celular():
    """Texto do painel nunca abaixo de 12 px; no toque, alvos de pelo menos 44 px."""
    from pathlib import Path
    ui = Path(server.__file__).resolve().parent / "ui"
    css = (ui / "looney.css").read_text(encoding="utf-8")
    sizes = [float(m) for m in re.findall(r"font(?:-size)?:\s*(?:\d+\s+)?(\d+(?:\.\d+)?)px", css)]
    assert sizes and min(sizes) >= 12
    coarse = re.search(r"@media\(pointer:coarse\)\{(.*)\}\s*$", css, re.S)
    assert coarse, "falta o bloco de alvos de toque"
    rules = coarse.group(1)
    assert "button,select" in rules and "min-height:44px" in rules and ".sw{height:44px" in rules
    html = (ui / "index.html").read_text(encoding="utf-8")
    assert 'del.setAttribute("aria-label","Remover "+p.name+" da fila")' in html
