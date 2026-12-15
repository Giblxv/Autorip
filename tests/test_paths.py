import os
import pytest
import errno

from autorip import paths
from autorip.paths import ProcessLock, move_unique, reserve_unique_path, safe_filename


def test_safe_filename_remove_traversal_e_caracteres_de_controle():
    assert safe_filename("../../segredo.png") == "segredo.png"
    assert safe_filename("..\\..\\NUL.png") == "_NUL.png"
    assert "\x00" not in safe_filename("arte\x00.png")
    assert len(safe_filename("a" * 300 + ".png")) <= 180
    assert len(safe_filename("a." + "x" * 10000)) <= 180


@pytest.mark.parametrize("value, expected", [
    ("CON .txt", "_CON.txt"),
    ("COM1...PRT", "_COM1.PRT"),
    ("LPT9 .png", "_LPT9.png"),
    ("NUL .dat", "_NUL.dat"),
    ("COM¹.txt", "_COM¹.txt"),
    ("LPT³.PRT", "_LPT³.PRT"),
])
def test_safe_filename_rejeita_variantes_de_dispositivo_do_windows(value, expected):
    assert safe_filename(value) == expected


@pytest.mark.skipif(os.name != "posix" or not hasattr(os, "O_DIRECTORY"),
                    reason="fsync de diretório não está disponível")
def test_sync_directory_sincroniza_entrada_persistida(tmp_path):
    assert paths.sync_directory(tmp_path) is True


@pytest.mark.skipif(os.name != "posix" or not hasattr(os, "O_DIRECTORY"),
                    reason="fsync de diretório não está disponível")
def test_sync_directory_tolera_filesystem_sem_suporte(tmp_path, monkeypatch):
    def unsupported(_descriptor):
        raise OSError(errno.EINVAL, "fsync de diretório indisponível")

    monkeypatch.setattr(paths.os, "fsync", unsupported)
    assert paths.sync_directory(tmp_path) is False


@pytest.mark.skipif(os.name != "posix" or not hasattr(os, "O_DIRECTORY"),
                    reason="fsync de diretório não está disponível")
def test_sync_directory_propaga_falha_de_io(tmp_path, monkeypatch):
    def failed(_descriptor):
        raise OSError(errno.EIO, "falha de armazenamento")

    monkeypatch.setattr(paths.os, "fsync", failed)
    with pytest.raises(OSError) as error:
        paths.sync_directory(tmp_path)
    assert error.value.errno == errno.EIO


def test_reserva_e_move_geram_destinos_unicos(tmp_path):
    first = reserve_unique_path(tmp_path, "mesma.PRT")
    second = reserve_unique_path(tmp_path, "mesma.PRT")
    assert first != second
    assert first.endswith("mesma.PRT")
    assert second.endswith("mesma_001.PRT")
    (tmp_path / "origem.png").write_bytes(b"conteudo")
    moved = move_unique(tmp_path / "origem.png", tmp_path, "mesma.PRT")
    assert moved.endswith("mesma_002.PRT")
    assert open(moved, "rb").read() == b"conteudo"


def test_process_lock_impede_duas_instancias_simultaneas(tmp_path):
    path = tmp_path / ".autorip.lock"
    first = ProcessLock(path).acquire()
    try:
        with pytest.raises(RuntimeError, match="outro processo"):
            ProcessLock(path).acquire()
    finally:
        first.release()
    with ProcessLock(path):
        pass


def test_move_entre_volumes_copia_para_temporario_antes_de_publicar(tmp_path, monkeypatch):
    source = tmp_path / "origem.bin"
    folder = tmp_path / "destino"
    folder.mkdir()
    source.write_bytes(b"x" * 10000)
    original_rename = paths._rename_unique

    def cross_device_once(src, preferred):
        if os.path.abspath(src) == os.path.abspath(source):
            raise OSError(errno.EXDEV, "cross-device")
        return original_rename(src, preferred)

    monkeypatch.setattr(paths, "_rename_unique", cross_device_once)
    target = move_unique(source, folder)
    assert not source.exists()
    assert open(target, "rb").read() == b"x" * 10000
    assert not list(folder.glob("*.part"))


def test_move_entre_volumes_detecta_alteracao_de_ctime_mesmo_com_tamanho_e_mtime_iguais(
        tmp_path, monkeypatch):
    source = tmp_path / "origem.bin"
    folder = tmp_path / "destino"
    folder.mkdir()
    source.write_bytes(b"conteudo original")
    real_stat = paths.os.stat
    calls = {"source": 0}

    def cross_device_once(_src, _preferred):
        raise OSError(errno.EXDEV, "cross-device")

    def changed_stat(path, *, follow_symlinks=True):
        info = real_stat(path, follow_symlinks=follow_symlinks)
        if os.path.abspath(path) == os.path.abspath(source):
            calls["source"] += 1
            if calls["source"] == 2:
                class ChangedStat:
                    st_dev = info.st_dev
                    st_ino = info.st_ino
                    st_size = info.st_size
                    st_mtime_ns = info.st_mtime_ns
                    st_ctime_ns = info.st_ctime_ns + 1

                return ChangedStat()
        return info

    monkeypatch.setattr(paths, "_rename_unique", cross_device_once)
    monkeypatch.setattr(paths.os, "stat", changed_stat)
    with pytest.raises(RuntimeError, match="alterada"):
        move_unique(source, folder)
    assert source.read_bytes() == b"conteudo original"
    assert not list(folder.glob("*.part"))


def test_move_cross_volume_preserva_origem_alterada_apos_publicacao(tmp_path, monkeypatch):
    source = tmp_path / "origem.bin"
    folder = tmp_path / "destino"
    folder.mkdir()
    source.write_bytes(b"conteudo original")
    original_rename = paths._rename_unique
    forced_cross_device = False

    def publish_then_mutate(src, preferred):
        nonlocal forced_cross_device
        if os.path.abspath(src) == os.path.abspath(source):
            forced_cross_device = True
            raise OSError(errno.EXDEV, "cross-device")
        destination = original_rename(src, preferred)
        if forced_cross_device:
            stamp = source.stat()
            source.write_bytes(b"conteudo alterado")
            # Edição real posterior: no Windows o relógio do mtime anda em
            # passos de até 15 ms e a escrita imediata pode manter o mesmo valor.
            os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000_000))
        return destination

    monkeypatch.setattr(paths, "_rename_unique", publish_then_mutate)
    with pytest.raises(RuntimeError, match="alterada durante o arquivamento"):
        move_unique(source, folder)

    assert source.read_bytes() == b"conteudo alterado"
    assert not list(folder.glob("*.bin"))
    assert not list(folder.glob("*.part"))


def test_move_nao_substitui_arquivo_criado_durante_publicacao(monkeypatch, tmp_path):
    source = tmp_path / "origem.png"
    folder = tmp_path / "destino"
    folder.mkdir()
    source.write_bytes(b"minha arte")
    competitor = folder / "origem.png"
    original_rename = paths._rename_noreplace
    created = {"value": False}

    def create_competitor(src, dst):
        if dst == str(competitor) and not created["value"]:
            competitor.write_bytes(b"arquivo concorrente")
            created["value"] = True
        return original_rename(src, dst)

    monkeypatch.setattr(paths, "_rename_noreplace", create_competitor)
    moved = move_unique(source, folder)
    assert competitor.read_bytes() == b"arquivo concorrente"
    assert moved == str(folder / "origem_001.png")
    assert open(moved, "rb").read() == b"minha arte"
    assert not source.exists()



def test_fallback_sem_hardlink_publica_somente_apos_copia_completa(tmp_path, monkeypatch):
    source = tmp_path / "origem.PRT"
    data = b"PRT-TESTE" * 100_000
    source.write_bytes(data)
    destination = tmp_path / "destino.PRT"
    original_rename = paths._rename_noreplace
    seen = []

    def forbid_hardlink(*args):
        raise OSError(errno.EPERM, "hardlink indisponivel")

    def observed_rename(part, final):
        assert str(part).endswith(".part")
        assert open(part, "rb").read() == data
        assert not destination.exists()  # nenhum arquivo final durante a copia
        seen.append((part, final))
        return original_rename(part, final)

    monkeypatch.setattr(paths.os, "link", forbid_hardlink)
    monkeypatch.setattr(paths, "_rename_noreplace", observed_rename)
    moved = paths.publish_unique_file(source, destination)
    assert moved == str(destination)
    assert destination.read_bytes() == data
    assert source.read_bytes() == data
    assert len(seen) == 1
    assert not list(tmp_path.glob(".publish.*.part"))


def test_fallback_sem_rename_atomico_falha_sem_publicar(tmp_path, monkeypatch):
    source = tmp_path / "origem.PRT"
    source.write_bytes(b"conteudo do prt")
    destination = tmp_path / "destino.PRT"

    def forbid_hardlink(*args):
        raise OSError(errno.EPERM, "hardlink indisponivel")

    def forbid_rename(*args):
        raise NotImplementedError("rename sem sobrescrita nao disponivel")

    monkeypatch.setattr(paths.os, "link", forbid_hardlink)
    monkeypatch.setattr(paths, "_rename_noreplace", forbid_rename)
    with pytest.raises(OSError, match="Publicacao atomica"):
        paths.publish_unique_file(source, destination)
    assert source.read_bytes() == b"conteudo do prt"
    assert not destination.exists()
    assert not list(tmp_path.glob(".publish.*.part"))
