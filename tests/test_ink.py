"""Estimativa de tinta e filme: contagem de gotas confere com o PRT decodificado."""
import json
import os

import numpy as np
import pytest

from autorip import ink
from autorip.config import Settings
from autorip.prt import make_header, read_header, read_rows
from test_server import panel, request  # noqa: F401 - fixture


def _ripped(app, sample_png):
    from conftest import wait_for_job
    job = app.enqueue(sample_png, move_to_done=False)
    wait_for_job(job)
    assert job["status"] == "pronto"
    return job["out"]


def test_contagem_confere_com_decodificacao(app, sample_png, monkeypatch):
    path = _ripped(app, sample_png)
    header = read_header(path)
    planes = read_rows(path, 0, header["n_rows"])
    expected = [[int(np.count_nonzero(plane == level)) for level in (1, 2, 3)] for plane in planes]
    monkeypatch.setattr(ink, "CHUNK_BYTES", 4096)          # força vários blocos
    counts = ink.count_drops(path)
    assert counts["levels"] == expected
    assert sum(map(sum, expected)) > 0


def test_estimativa_em_ml_e_filme():
    counts = dict(n_rows=1200, n_dots=720, n_channels=3, dpi_x=720, dpi_y=1200,
                  levels=[[1000, 0, 0], [0, 0, 0], [0, 500, 1000]])
    names = ["K", "C", "Branco"]
    plain = ink.estimate(counts, names)
    assert [c["name"] for c in plain["channels"]] == ["K", "Branco"]
    assert "ml" not in plain["channels"][0] and "total_ml" not in plain
    assert plain["film_width_cm"] == pytest.approx(2.54) and plain["film_length_cm"] == pytest.approx(2.54)
    assert plain["channels"][0]["coverage"] == pytest.approx(round(100 * 1000 / (1200 * 720), 2))
    volume = ink.estimate(counts, names, (2.0, 4.0, 6.0))
    assert volume["channels"][1]["ml"] == pytest.approx((500 * 4 + 1000 * 6) / 1e9, abs=1e-3)
    assert volume["total_ml"] == pytest.approx((1000 * 2 + 500 * 4 + 1000 * 6) / 1e9, abs=1e-3)


@pytest.mark.parametrize("counts,names", [
    ({"levels": []}, []),
    ({"levels": [[1, 0]]}, ["K"]),
    ({"levels": [[1, -1, 0]]}, ["K"]),
    ({"levels": [[1, 0, 0]]}, ["K", "C"]),
])
def test_estimativa_rejeita_histograma_inconsistente(counts, names):
    with pytest.raises(ValueError, match="contagem de gotas invalida"):
        ink.estimate(counts, names)


def test_nomes_dos_canais():
    settings = Settings(channel_order=["C", "M", "Y", "K"], white_planes=[4])
    assert ink.channel_names(settings, 6) == ["C", "M", "Y", "K", "Branco", "Canal 6"]
    uv = Settings(print_mode="dtf_uv", white_planes=[4], varnish_plane=5)
    assert ink.channel_names(uv, 6)[4:] == ["Branco", "Verniz"]


def test_cache_e_endpoint(panel, app, sample_png, monkeypatch):  # noqa: F811
    path = _ripped(app, sample_png)
    calls = []
    original = ink.count_drops
    monkeypatch.setattr(ink, "count_drops", lambda p: calls.append(p) or original(p))
    app.tokens.add("i")
    headers = {"X-Token": "i"}
    name = os.path.basename(path)
    assert request(panel, "/api/prints/ink?name=" + name)[0] == 401
    app.apply_settings({"ink_drop_small_pl": 3.0, "ink_drop_medium_pl": 6.0, "ink_drop_large_pl": 9.0})
    for _ in range(2):
        status, body, _ = request(panel, "/api/prints/ink?name=" + name, headers=headers)
        assert status == 200
    data = json.loads(body)
    assert data["name"] == name and data["total_ml"] >= 0 and data["channels"]
    assert len(calls) == 1                                    # segunda vez veio do cache
    assert request(panel, "/api/prints/ink?name=nada.PRT", headers=headers)[0] == 404


def test_cache_coalesce_contagens_concorrentes(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import time

    path = tmp_path / "concorrente.PRT"
    path.write_bytes(b"placeholder")
    calls = []

    def count(_path):
        calls.append(_path)
        time.sleep(0.05)  # mantém as demais threads esperando pelo lock
        return {"n_rows": 1, "n_dots": 1, "levels": [[0, 0, 0]]}

    monkeypatch.setattr(ink, "count_drops", count)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: ink.cached_count(str(path)), range(8)))

    assert len(calls) == 1
    assert all(result == results[0] for result in results)


def test_cache_invalida_edicao_in_place_com_mesmo_tamanho_e_mtime(tmp_path, monkeypatch):
    path = tmp_path / "mesmo-inode.PRT"
    path.write_bytes(b"primeiro")
    calls = []

    def count(current):
        calls.append(current)
        return {"n_rows": 1, "n_dots": 1, "levels": [[len(path.read_bytes()), 0, 0]]}

    monkeypatch.setattr(ink, "count_drops", count)
    ink.cached_count(str(path))
    mtime_ns = path.stat().st_mtime_ns
    path.write_bytes(b"segundo")
    os.utime(path, ns=(mtime_ns, mtime_ns))

    ink.cached_count(str(path))
    assert len(calls) == 2


def test_cache_invalida_alvo_de_symlink_alterado(tmp_path, monkeypatch):
    target = tmp_path / "alvo.PRT"
    link = tmp_path / "atalho.PRT"
    target.write_bytes(b"primeiro")
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlink não está disponível")
    calls = []

    def count(current):
        calls.append(current)
        return {"n_rows": 1, "n_dots": 1, "levels": [[len(target.read_bytes()), 0, 0]]}

    monkeypatch.setattr(ink, "count_drops", count)
    ink.cached_count(str(link))
    target.write_bytes(b"segundo")
    ink.cached_count(str(link))
    assert len(calls) == 2


def test_volumes_validados():
    with pytest.raises(ValueError):
        Settings(ink_drop_small_pl=-1.0).validate()
    with pytest.raises(ValueError):
        Settings(ink_drop_large_pl=500.0).validate()


def test_estimativa_nao_prende_o_arquivo(app, sample_png):
    path = _ripped(app, sample_png)
    app.ink_estimate(os.path.basename(path))
    app.mark_printed(os.path.basename(path))              # move logo depois (Windows: sem mapeamento)
    assert not os.path.exists(path)


def test_prt_truncado_depois_do_cabecalho(tmp_path, app, sample_png):
    path = _ripped(app, sample_png)
    data = open(path, "rb").read()
    cut = tmp_path / "cortado.PRT"
    cut.write_bytes(data)
    import autorip.prt as prt_module
    header = read_header(str(cut))
    original = prt_module.read_header
    ink.read_header = lambda p: header                     # cabeçalho ok, corpo some depois
    try:
        cut.write_bytes(data[:len(data) // 2])
        with pytest.raises(ValueError, match="truncado"):
            ink.count_drops(str(cut))
    finally:
        ink.read_header = original


def test_contagem_rejeita_linha_prt_grande_antes_de_alocar_buffer(tmp_path):
    """Um cabeçalho adulterado não pode transformar a estimativa em OOM."""
    plane = ink.MAX_COUNT_ROW_BYTES + 1
    path = tmp_path / "linha-grande.PRT"
    path.write_bytes(make_header(300, 300, plane, 1, plane * 4, 1))
    with path.open("ab") as target:
        target.truncate(48 + plane)

    with pytest.raises(ValueError, match="linha PRT grande demais"):
        ink.count_drops(path)


def test_custo_estimado():
    counts = dict(n_rows=1200, n_dots=720, n_channels=1, dpi_x=72, dpi_y=120, levels=[[0, 0, 10**9]])
    result = ink.estimate(counts, ["K"], (0, 0, 10.0), ink_price_per_liter=500.0, film_price_per_m2=20.0)
    # 1e9 gotas × 10 pL = 10 mL → R$ 5,00; filme 25,4 × 25,4 cm = 0,0645 m² → R$ 1,29
    assert result["ink_cost"] == pytest.approx(5.0) and result["film_cost"] == pytest.approx(1.29)
    assert result["total_cost"] == pytest.approx(6.29)
    film_only = ink.estimate(counts, ["K"], film_price_per_m2=20.0)
    assert "ink_cost" not in film_only and film_only["total_cost"] == pytest.approx(1.29)
    assert "total_cost" not in ink.estimate(counts, ["K"], (0, 0, 10.0))


def test_ml_exige_volume_de_todo_tamanho_usado():
    counts = dict(n_rows=10, n_dots=10, n_channels=2, dpi_x=720, dpi_y=1200,
                  levels=[[100, 0, 0], [0, 0, 50]])
    partial = ink.estimate(counts, ["K", "C"], (2.0, 0.0, 0.0), ink_price_per_liter=100.0)
    assert "total_ml" not in partial and "ink_cost" not in partial
    assert all("ml" not in c for c in partial["channels"])
    assert partial["missing_drop_sizes"] == ["grande"]
    # o tamanho médio não aparece no PRT: não precisa de volume
    full = ink.estimate(counts, ["K", "C"], (2.0, 0.0, 6.0))
    assert full["total_ml"] == pytest.approx((100 * 2 + 50 * 6) / 1e9, abs=1e-3)
    assert "missing_drop_sizes" not in full
