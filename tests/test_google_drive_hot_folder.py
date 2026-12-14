"""Hot folder no Google Drive (app "Google Drive para computador")."""
import os
import sys
import types

from autorip import cloud_drive, server
from tests.test_job_queue import idle_app  # noqa: F401


def test_detecta_meu_drive_no_espelhamento_e_no_macos(tmp_path):
    (tmp_path / "Meu Drive").mkdir()
    (tmp_path / "Library" / "CloudStorage" / "GoogleDrive-conta" / "My Drive").mkdir(parents=True)
    roots = cloud_drive.find_roots(platform="darwin", home=str(tmp_path))
    assert roots == [str(tmp_path / "Library" / "CloudStorage" / "GoogleDrive-conta" / "My Drive"),
                     str(tmp_path / "Meu Drive")]
    assert cloud_drive.find_roots(platform="linux", home=str(tmp_path)) == [str(tmp_path / "Meu Drive")]


def test_sem_drive_nao_sugere_nada(tmp_path):
    assert cloud_drive.find_roots(platform="win32", home=str(tmp_path), letters=[]) == []
    assert cloud_drive.suggestions(roots=[]) == []


def test_falha_em_uma_unidade_windows_nao_interrompe_as_demais(monkeypatch):
    class Kernel32:
        def GetLogicalDrives(self):
            return (1 << 2) | (1 << 3) | (1 << 4)

        def GetDriveTypeW(self, path):
            if path == "D:\\":
                raise OSError("unidade indisponível")
            return 3

    monkeypatch.setitem(sys.modules, "ctypes", types.SimpleNamespace(
        windll=types.SimpleNamespace(kernel32=Kernel32())))
    assert cloud_drive._windows_drive_letters() == ["C", "E"]


def test_falha_na_consulta_de_unidades_windows_desativa_a_descoberta(monkeypatch):
    class Kernel32:
        def GetLogicalDrives(self):
            raise OSError("API indisponível")

    monkeypatch.setitem(sys.modules, "ctypes", types.SimpleNamespace(
        windll=types.SimpleNamespace(kernel32=Kernel32())))
    assert cloud_drive._windows_drive_letters() == []


def test_link_simbolico_nao_e_aceito_como_drive(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    os.symlink(real, tmp_path / "Meu Drive")
    assert cloud_drive.find_roots(platform="linux", home=str(tmp_path)) == []


def test_sugestao_e_identificacao_de_pasta_do_drive(tmp_path):
    root = str(tmp_path / "Meu Drive")
    os.mkdir(root)
    [item] = cloud_drive.suggestions(roots=[root])
    assert item == {"root": root, "hot_folder": os.path.join(root, "AutoRIP", "Entrada")}
    assert cloud_drive.is_drive_path(item["hot_folder"], roots=[root])
    assert not cloud_drive.is_drive_path(str(tmp_path / "Meu Drive 2"), roots=[root])
    assert not cloud_drive.is_drive_path("", roots=[root])
    assert cloud_drive.stable_wait(item["hot_folder"], roots=[root]) == cloud_drive.STABLE_WAIT_SECONDS
    assert cloud_drive.stable_wait(str(tmp_path), roots=[root]) == cloud_drive.LOCAL_STABLE_WAIT_SECONDS


def test_cache_de_raizes(monkeypatch):
    calls = []
    monkeypatch.setattr(cloud_drive, "find_roots", lambda: calls.append(1) or ["X"])
    cloud_drive.clear_cache()
    try:
        assert cloud_drive.cached_roots() == ["X"] and cloud_drive.cached_roots() == ["X"]
        assert len(calls) == 1
    finally:
        cloud_drive.clear_cache()


def test_varredura_espera_mais_numa_hot_folder_do_drive(idle_app, sample_png, monkeypatch):  # noqa: F811
    waits = []
    original = server._stable_files

    def spy(paths, wait=1.0):
        waits.append(wait)
        return original(paths, wait=0)

    monkeypatch.setattr(server, "_stable_files", spy)
    idle_app.auto = True
    root = os.path.dirname(idle_app.s.hot_folder)
    monkeypatch.setattr(cloud_drive, "cached_roots", lambda: [root])
    idle_app._scan_inputs()
    assert cloud_drive.STABLE_WAIT_SECONDS in waits
    monkeypatch.setattr(cloud_drive, "cached_roots", lambda: [])
    waits.clear()
    idle_app._scan_inputs()
    assert cloud_drive.STABLE_WAIT_SECONDS not in waits


def test_painel_oferece_o_botao_do_google_drive():
    with open(os.path.join(os.path.dirname(server.__file__), "ui", "index.html"), encoding="utf-8") as page:
        html = page.read()
    assert "renderDriveHotFolders(g,d._google_drive,input)" in html
    assert "hot_folder_drive" in html


def test_pasta_do_drive_ainda_inexistente_e_criada_na_varredura(idle_app, tmp_path):  # noqa: F811
    target = tmp_path / "Meu Drive" / "AutoRIP" / "Entrada"
    idle_app.apply_settings({"hot_folder": str(target)})
    idle_app._scan_inputs()
    assert target.is_dir()


def test_ttl_do_cache_comeca_depois_da_varredura(monkeypatch):
    calls = []
    clock = iter((10.0, 80.0, 81.0))
    monkeypatch.setattr(cloud_drive.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(cloud_drive, "find_roots", lambda: calls.append(1) or ["drive"])
    cloud_drive.clear_cache()
    try:
        assert cloud_drive.cached_roots() == ["drive"]
        assert cloud_drive.cached_roots() == ["drive"]
        assert len(calls) == 1
        assert cloud_drive._cache[0] == 80.0
    finally:
        cloud_drive.clear_cache()


def test_scan_concorrente_nao_substitui_cache_mais_novo(monkeypatch):
    import threading

    first_started = threading.Event()
    release_first = threading.Event()
    call_lock = threading.Lock()
    calls = []

    def find_roots():
        with call_lock:
            calls.append(len(calls) + 1)
            number = calls[-1]
        if number == 1:
            first_started.set()
            assert release_first.wait(timeout=5)
            return ["stale"]
        return ["fresh"]

    monkeypatch.setattr(cloud_drive.time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(cloud_drive, "find_roots", find_roots)
    cloud_drive.clear_cache()
    results = []
    thread = threading.Thread(target=lambda: results.append(cloud_drive.cached_roots()))
    try:
        thread.start()
        assert first_started.wait(timeout=5)
        assert cloud_drive.cached_roots() == ["fresh"]
        release_first.set()
        thread.join(timeout=5)
        assert not thread.is_alive()
        assert results == [["fresh"]]
        assert cloud_drive._cache[1] == ("fresh",)
        assert len(calls) == 2
    finally:
        release_first.set()
        thread.join(timeout=5)
        cloud_drive.clear_cache()


def test_falha_transitoria_na_descoberta_preserva_cache_anterior(monkeypatch):
    cloud_drive.clear_cache()
    try:
        monkeypatch.setattr(cloud_drive, "find_roots", lambda: ["drive-conhecido"])
        assert cloud_drive.cached_roots() == ["drive-conhecido"]
        monkeypatch.setattr(
            cloud_drive,
            "find_roots",
            lambda: (_ for _ in ()).throw(OSError("volume indisponivel")),
        )
        monkeypatch.setattr(
            cloud_drive.time,
            "monotonic",
            lambda: cloud_drive._cache[0] + cloud_drive.CACHE_SECONDS,
        )
        assert cloud_drive.cached_roots() == ["drive-conhecido"]
    finally:
        cloud_drive.clear_cache()


def test_falha_inicial_na_descoberta_retorna_lista_vazia(monkeypatch):
    cloud_drive.clear_cache()
    monkeypatch.setattr(
        cloud_drive,
        "find_roots",
        lambda: (_ for _ in ()).throw(ValueError("caminho invalido")),
    )
    try:
        assert cloud_drive.cached_roots() == []
    finally:
        cloud_drive.clear_cache()
