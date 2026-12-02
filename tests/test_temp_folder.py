"""Pasta temporária configurável para o PRT em produção (.part)."""
from tests.test_server import panel  # noqa: F401  (fixture)
import os

import numpy as np
import pytest
from PIL import Image

from autorip import engine
from autorip.config import Settings
from autorip.prt import read_header


@pytest.fixture
def art(tmp_path):
    pixels = np.zeros((40, 60, 4), np.uint8)
    pixels[5:35, 5:55] = (200, 30, 90, 255)
    path = tmp_path / "arte.png"
    Image.fromarray(pixels, "RGBA").save(path, dpi=(300, 300))
    return path


def _rip(tmp_path, art, temp_folder, **kwargs):
    seen = []

    def before_publish(part_path, _preview):
        seen.append(part_path)

    settings = Settings(label_enabled=False, temp_folder=str(temp_folder) if temp_folder else "")
    info = engine.Rip(settings).process(str(art), str(tmp_path / "saida" / "arte.PRT"), 2.54,
                                       before_publish=before_publish, **kwargs)
    return info, seen


def test_sem_configuracao_usa_a_pasta_de_saida(tmp_path, art):
    info, seen = _rip(tmp_path, art, None)
    assert os.path.dirname(seen[0]) == os.path.realpath(tmp_path / "saida")
    assert read_header(info["output_path"])["n_dots"] > 0
    assert not list((tmp_path / "saida").glob("*.part"))


def test_pasta_temporaria_recebe_o_part_e_saida_recebe_o_prt(tmp_path, art):
    temp = tmp_path / "ssd" / "temp"
    info, seen = _rip(tmp_path, art, temp)
    assert os.path.dirname(seen[0]) == os.path.realpath(temp)
    assert os.path.dirname(info["output_path"]) == os.path.realpath(tmp_path / "saida")
    assert not list(temp.glob("*.part")) and not list((tmp_path / "saida").glob("*.part"))


def test_outro_disco_copia_e_publica_com_bytes_identicos(tmp_path, art, monkeypatch):
    reference, _ = _rip(tmp_path, art, None)
    expected = open(reference["output_path"], "rb").read()
    monkeypatch.setattr(engine, "_same_volume", lambda *_: False)
    calls = []
    real_move = engine.move_unique
    monkeypatch.setattr(engine, "move_unique", lambda *a, **k: calls.append(a) or real_move(*a, **k))
    temp = tmp_path / "outro-disco"
    info, seen = _rip(tmp_path, art, temp)
    assert calls and os.path.dirname(seen[0]) == os.path.realpath(temp)
    assert info["output_path"] != reference["output_path"]  # sem sobrescrever o PRT anterior
    assert open(info["output_path"], "rb").read() == expected
    assert not list(temp.iterdir())


def test_outro_disco_confere_espaco_nas_duas_pastas(tmp_path, art, monkeypatch):
    monkeypatch.setattr(engine, "_same_volume", lambda *_: False)
    temp = os.path.realpath(tmp_path / "temp")
    real_usage = engine.shutil.disk_usage

    def usage(path):
        result = real_usage(path)
        if os.path.realpath(path) == temp:
            return result._replace(free=0)
        return result

    monkeypatch.setattr(engine.shutil, "disk_usage", usage)
    with pytest.raises(ValueError, match="pasta temporaria"):
        _rip(tmp_path, art, temp)
    assert not list((tmp_path / "saida").glob("*"))


def test_falha_no_render_remove_o_part_da_pasta_temporaria(tmp_path, art, monkeypatch):
    monkeypatch.setattr(engine.Rip, "_render", lambda *a, **k: (_ for _ in ()).throw(OSError("falhou")))
    temp = tmp_path / "temp"
    with pytest.raises(OSError, match="falhou"):
        _rip(tmp_path, art, temp)
    assert not list(temp.glob("*.part"))


def _folders(tmp_path, **extra):
    names = dict(hot_folder="entrada", output_folder="saida", printed_folder="impressos",
                 done_folder="feito", error_folder="erro")
    values = {key: str(tmp_path / value) for key, value in names.items()}
    values.update(extra)
    return Settings(**values)


def test_validacao_aceita_saida_ou_outro_lugar_e_recusa_pastas_monitoradas(tmp_path):
    _folders(tmp_path, temp_folder="").validate()
    _folders(tmp_path, temp_folder=str(tmp_path / "saida")).validate()
    _folders(tmp_path, temp_folder=str(tmp_path / "rapido" / "tmp")).validate()
    for inside in ("entrada", "entrada/tmp", "feito", "erro", "impressos"):
        with pytest.raises(ValueError, match="temporaria"):
            _folders(tmp_path, temp_folder=str(tmp_path / inside)).validate()


def test_caminho_relativo_e_resolvido_na_pasta_do_autorip(tmp_path):
    settings = _folders(tmp_path, temp_folder="temporarios")
    settings.canonicalize_folders(str(tmp_path / "home"))
    assert settings.temp_folder == os.path.realpath(tmp_path / "home" / "temporarios")


def test_painel_salva_e_devolve_a_pasta_temporaria(panel, app, tmp_path):
    import json
    from tests.test_server import request
    app.tokens.add("sessao")
    auth = {"X-Token": "sessao"}
    target = tmp_path / "ssd-rapido" / "autorip-temp"
    status, body, _ = request(panel, "/api/settings", headers=auth)
    current = json.loads(body)
    assert current["temp_folder"] == ""
    status, body, _ = request(panel, "/api/settings", "POST",
                              json.dumps({"temp_folder": str(target)}).encode(), headers=auth)
    assert status == 200, body
    assert app.s.temp_folder == os.path.realpath(target) and target.is_dir()
    _, body, _ = request(panel, "/api/settings", headers=auth)
    assert json.loads(body)["temp_folder"] == os.path.realpath(target)
    status, body, _ = request(panel, "/api/settings", "POST",
                              json.dumps({"temp_folder": app.s.hot_folder}).encode(), headers=auth)
    assert status == 400 and "temporaria" in json.loads(body)["error"]
