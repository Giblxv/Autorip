import errno
import hashlib
import os
import struct
import tempfile

import numpy as np
import pytest

from autorip.prt import (HEADER_SIZE, PrtWriter, make_header, pack2, plane_bytes_for,
                         read_header, read_rows, unpack2)


def test_pack_roundtrip():
    a = np.random.default_rng(7).integers(0, 4, (7, 5669), dtype=np.uint8)
    pb = plane_bytes_for(5669)
    assert pb == 1424
    assert np.array_equal(unpack2(pack2(a, pb), 5669), a)


@pytest.mark.parametrize("value", [-1, 256, 65535])
def test_unpack_rejeita_valores_fora_do_intervalo_de_byte(value):
    with pytest.raises(ValueError, match="entre 0 e 255"):
        unpack2(np.array([[value]], dtype=np.int64), 1)


@pytest.mark.parametrize("out", [
    np.empty((6, 2), dtype=np.uint8),
    np.empty((7, 2), dtype=np.uint16),
    np.empty((7, 3), dtype=np.uint8),
    np.empty((4, 2), dtype=np.uint8),
])
def test_pack_rejeita_destino_incompativel_antes_de_escrever(out):
    a = np.zeros((7, 8), dtype=np.uint8)
    with pytest.raises(ValueError, match="out"):
        pack2(a, 2, out=out)


def test_pack_rejeita_destino_somente_leitura(tmp_path):
    a = np.zeros((2, 8), dtype=np.uint8)
    out = np.memmap(tmp_path / "packed.bin", dtype=np.uint8, mode="w+", shape=(2, 2))
    out.flags.writeable = False
    try:
        with pytest.raises(ValueError, match="gravavel"):
            pack2(a, 2, out=out)
    finally:
        out._mmap.close()


def test_writer_header_e_tamanho():
    path = os.path.join(tempfile.mkdtemp(), "t.PRT")
    writer = PrtWriter(path, 720, 2400, 10, 100)
    writer.write_block([np.full((10, 100), 3, np.uint8)] * 12)
    writer.close()
    header = read_header(path)
    assert (header["dpi_x"], header["dpi_y"], header["n_channels"], header["bits"]) == (720, 2400, 12, 2)
    assert os.path.getsize(path) == HEADER_SIZE + 10 * 12 * header["plane_bytes"]
    assert np.all(read_rows(path, 0, 10)[4] == 3)


def test_rejeita_niveis_ou_dimensoes_invalidos():
    with pytest.raises(ValueError, match="0 e 3"):
        pack2(np.full((2, 4), 4, dtype=np.uint8), 1)
    with pytest.raises(ValueError, match="inteiro positivo"):
        plane_bytes_for(0)
    with pytest.raises(ValueError, match="inteiros positivos"):
        make_header(0, 300, 8, 10, 32)


def test_writer_exige_exatamente_12_planos_e_geometria_consistente(tmp_path):
    writer = PrtWriter(tmp_path / "incompleto.PRT", 300, 300, 2, 8)
    with pytest.raises(ValueError, match="exatamente 12"):
        writer.write_block([np.zeros((2, 8), dtype=np.uint8)] * 11)
    with pytest.raises(ValueError, match="mesma forma"):
        writer.write_block([np.zeros((2, 8), dtype=np.uint8)] * 11 + [np.zeros((2, 7), dtype=np.uint8)])
    writer.f.close()


def test_close_detecta_arquivo_incompleto(tmp_path):
    writer = PrtWriter(tmp_path / "curto.PRT", 300, 300, 3, 8)
    writer.write_block([np.zeros((2, 8), dtype=np.uint8)] * 12)
    with pytest.raises(RuntimeError, match="incompleto"):
        writer.close()


def test_close_repropaga_falha_incompleta_em_chamadas_repetidas(tmp_path):
    writer = PrtWriter(tmp_path / "curto-repetido.PRT", 300, 300, 3, 8)
    writer.write_block([np.zeros((2, 8), dtype=np.uint8)] * 12)

    with pytest.raises(RuntimeError, match="incompleto"):
        writer.close()
    with pytest.raises(RuntimeError, match="incompleto"):
        writer.close()


def test_close_concluido_continua_idempotente(tmp_path):
    writer = PrtWriter(tmp_path / "completo-repetido.PRT", 300, 300, 1, 8)
    writer.write_block([np.zeros((1, 8), dtype=np.uint8)] * 12)

    writer.close()
    writer.close()
    assert writer.f.closed
    assert read_header(tmp_path / "completo-repetido.PRT")["n_rows"] == 1


def test_leitor_rejeita_cabecalho_e_corpo_truncados(tmp_path):
    path = tmp_path / "truncado.PRT"
    path.write_bytes(b"abc")
    with pytest.raises(ValueError, match="cabeçalho"):
        read_header(path)
    path.write_bytes(make_header(300, 300, 2, 3, 8, 12) + b"\x00")
    with pytest.raises(ValueError, match="corpo"):
        read_header(path)


def test_leitor_rejeita_bytes_apos_o_corpo_declarado(tmp_path):
    path = tmp_path / "bytes-excedentes.PRT"
    path.write_bytes(make_header(300, 300, 2, 1, 8, 12) + bytes(24) + b"\x00")
    with pytest.raises(ValueError, match="excedentes"):
        read_header(path)


@pytest.mark.parametrize("index,value", [(6, 1), (9, 1), (10, 0), (11, 1)])
def test_leitor_rejeita_campos_de_controle_invalidos_no_cabecalho(tmp_path, index, value):
    path = tmp_path / f"controle-{index}.PRT"
    header = bytearray(make_header(300, 300, 2, 1, 8, 12))
    struct.pack_into("<I", header, index * 4, value)
    path.write_bytes(header + bytes(24))
    with pytest.raises(ValueError, match="campos de controle"):
        read_header(path)


def test_read_rows_rejeita_intervalo_fora_do_arquivo(tmp_path):
    path = tmp_path / "valido.PRT"
    writer = PrtWriter(path, 300, 300, 2, 8)
    writer.write_block([np.zeros((2, 8), dtype=np.uint8)] * 12)
    writer.close()
    with pytest.raises(ValueError, match="intervalo"):
        read_rows(path, 0, 3)


def test_read_rows_mapeia_somente_o_intervalo_solicitado(tmp_path, monkeypatch):
    path = tmp_path / "fatia.PRT"
    writer = PrtWriter(path, 300, 300, 4, 8)
    writer.write_block([np.full((4, 8), 2, dtype=np.uint8)] * 12)
    writer.close()
    chamadas = []
    original_memmap = np.memmap

    def spy_memmap(*args, **kwargs):
        chamadas.append((kwargs["offset"], kwargs["shape"]))
        return original_memmap(*args, **kwargs)

    monkeypatch.setattr(np, "memmap", spy_memmap)
    rows = read_rows(path, 2, 3)

    header = read_header(path)
    assert chamadas == [(HEADER_SIZE + 2 * header["n_channels"] * header["plane_bytes"],
                         (1, header["n_channels"], header["plane_bytes"]))]
    assert np.all(rows[0] == 2)


def test_read_rows_nao_mistura_cabecalho_e_corpo_de_arquivos_trocados(tmp_path, monkeypatch):
    path = tmp_path / "substituivel.PRT"
    replacement = tmp_path / "novo.PRT"
    for destination, level in ((path, 1), (replacement, 3)):
        writer = PrtWriter(destination, 300, 300, 1, 8)
        writer.write_block([np.full((1, 8), level, dtype=np.uint8)] * 12)
        writer.close()

    original_memmap = np.memmap
    swapped = False

    refused = False

    def replace_path_before_mapping(fileobj, *args, **kwargs):
        nonlocal swapped, refused
        if not swapped and not refused:
            try:
                os.replace(replacement, path)
                swapped = True
            except PermissionError:
                # Windows não deixa substituir um arquivo aberto: a troca no
                # meio da leitura é impossível lá, e a leitura segue íntegra.
                assert os.name == "nt"
                refused = True
        return original_memmap(fileobj, *args, **kwargs)

    monkeypatch.setattr(np, "memmap", replace_path_before_mapping)
    rows = read_rows(path, 0, 1)

    assert swapped or refused
    assert np.all(rows[0] == 1)


def test_read_rows_fecha_o_mmap_apos_copiar_a_fatia(tmp_path, monkeypatch):
    path = tmp_path / "fecha-mmap.PRT"
    writer = PrtWriter(path, 300, 300, 2, 8)
    writer.write_block([np.full((2, 8), 1, dtype=np.uint8)] * 12)
    writer.close()

    original_memmap = np.memmap
    fechamentos = []

    class MmapTracker:
        def close(self):
            fechamentos.append(True)

    class TrackedMemmap:
        def __init__(self, value):
            self.value = value
            self._mmap = MmapTracker()

        def __array__(self, dtype=None, copy=None):
            return np.asarray(self.value, dtype=dtype)

    def tracked_memmap(*args, **kwargs):
        return TrackedMemmap(original_memmap(*args, **kwargs))

    monkeypatch.setattr(np, "memmap", tracked_memmap)
    rows = read_rows(path, 0, 1)

    assert len(fechamentos) == 1
    assert np.all(rows[0] == 1)


def test_read_rows_fecha_o_mmap_se_a_copia_falhar(tmp_path, monkeypatch):
    path = tmp_path / "fecha-mmap-erro.PRT"
    writer = PrtWriter(path, 300, 300, 1, 8)
    writer.write_block([np.zeros((1, 8), dtype=np.uint8)] * 12)
    writer.close()

    fechamentos = []

    class MmapTracker:
        def close(self):
            fechamentos.append(True)

    class BrokenMemmap:
        _mmap = MmapTracker()

        def __array__(self, dtype=None, copy=None):
            raise RuntimeError("falha ao copiar mmap")

    monkeypatch.setattr(np, "memmap", lambda *args, **kwargs: BrokenMemmap())
    with pytest.raises(RuntimeError, match="falha ao copiar"):
        read_rows(path, 0, 1)

    assert len(fechamentos) == 1


@pytest.mark.parametrize("offset,value", [(1, 0b00000001), (2, 1)])
def test_read_rows_rejeita_bits_nao_zero_no_padding(tmp_path, offset, value):
    path = tmp_path / "padding-invalido.PRT"
    # Cinco pontos ocupam dois bits do segundo byte; os demais são padding.
    body = bytearray(8)
    body[offset] = value
    path.write_bytes(make_header(300, 300, 8, 1, 5, 1) + body)
    with pytest.raises(ValueError, match="padding PRT"):
        read_rows(path, 0, 1)


def test_read_rows_aceita_padding_zero(tmp_path):
    path = tmp_path / "padding-valido.PRT"
    path.write_bytes(make_header(300, 300, 8, 1, 5, 1) + bytes(8))
    assert np.array_equal(read_rows(path, 0, 1)[0], np.zeros((1, 5), dtype=np.uint8))



def test_writer_sincroniza_arquivo_completo_antes_de_fechar(tmp_path, monkeypatch):
    from autorip import prt

    original_fsync = prt.os.fsync
    synchronized = []

    def spy(fd):
        synchronized.append(fd)
        return original_fsync(fd)

    monkeypatch.setattr(prt.os, "fsync", spy)
    writer = PrtWriter(tmp_path / "duravel.PRT", 300, 300, 1, 8)
    writer.write_block([np.zeros((1, 8), dtype=np.uint8)] * 12)
    writer.close()
    assert writer.f.closed
    assert len(synchronized) == 1


def test_rip_nao_publica_arquivo_se_fsync_falhar(tmp_path, sample_png, monkeypatch):
    from autorip import prt
    from autorip.config import Settings
    from autorip.engine import Rip

    def unavailable(_fd):
        raise OSError("falha de sincronizacao")

    monkeypatch.setattr(prt.os, "fsync", unavailable)
    result = tmp_path / "sem-fsync.PRT"
    with pytest.raises(OSError, match="sincronizacao"):
        Rip(Settings(dpi_x=300, dpi_y=300, label_enabled=False)).process(
            str(sample_png), str(result), width_cm=2.54)
    assert not result.exists()
    assert not list(tmp_path.glob("*.part"))


def test_writer_completa_gravacoes_parciais_sem_alterar_digest(tmp_path):
    path = tmp_path / "curtas.PRT"
    writer = PrtWriter(path, 300, 300, 2, 37, hash_output=True)
    real_file = writer.f

    class PartialWriter:
        def __getattr__(self, name):
            return getattr(real_file, name)

        def write(self, data):
            return real_file.write(data[:max(1, len(data) // 3)])

    writer.f = PartialWriter()
    writer.write_block([np.full((2, 37), index % 4, dtype=np.uint8) for index in range(12)])
    writer.close()

    assert read_header(path)["n_dots"] == 37
    assert writer.output_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()


def test_rip_descarta_saida_quando_escrita_falha_com_disco_cheio(tmp_path, sample_png, monkeypatch):
    from autorip.config import Settings
    from autorip.engine import Rip

    write_all = PrtWriter._write_all
    calls = 0

    def disk_full(writer, data):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError(errno.ENOSPC, "disco cheio")
        return write_all(writer, data)

    monkeypatch.setattr(PrtWriter, "_write_all", disk_full)
    result = tmp_path / "sem-disco.PRT"
    with pytest.raises(OSError) as failure:
        Rip(Settings(dpi_x=300, dpi_y=300, label_enabled=False)).process(
            str(sample_png), str(result), width_cm=2.54)

    assert failure.value.errno == errno.ENOSPC
    assert not result.exists()
    assert not list(tmp_path.glob("*.part"))


def test_rip_descarta_temporario_quando_cabecalho_encontra_disco_cheio(
        tmp_path, sample_png, monkeypatch):
    write_all = PrtWriter._write_all

    def disk_full_on_header(writer, data):
        if writer.f.tell() == 0:
            raise OSError(errno.ENOSPC, "disco cheio no cabeçalho")
        return write_all(writer, data)

    monkeypatch.setattr(PrtWriter, "_write_all", disk_full_on_header)
    from autorip.config import Settings
    from autorip.engine import Rip

    result = tmp_path / "sem-cabecalho.PRT"
    with pytest.raises(OSError) as failure:
        Rip(Settings(dpi_x=300, dpi_y=300, label_enabled=False)).process(
            str(sample_png), str(result), width_cm=2.54)

    assert failure.value.errno == errno.ENOSPC
    assert not result.exists()
    assert not list(tmp_path.glob("*.part"))


def test_rip_descarta_temporario_quando_flush_final_encontra_disco_cheio(
        tmp_path, sample_png, monkeypatch):
    from autorip import prt
    from autorip.config import Settings
    from autorip.engine import Rip

    real_open = open

    class FlushFails:
        def __init__(self, stream):
            self._stream = stream

        def __getattr__(self, name):
            return getattr(self._stream, name)

        def flush(self):
            raise OSError(errno.ENOSPC, "disco cheio no flush final")

    def open_with_failing_flush(path, mode="r", *args, **kwargs):
        stream = real_open(path, mode, *args, **kwargs)
        if mode == "wb" and str(path).endswith(".part"):
            return FlushFails(stream)
        return stream

    monkeypatch.setattr(prt, "open", open_with_failing_flush, raising=False)
    result = tmp_path / "sem-flush-final.PRT"
    with pytest.raises(OSError) as failure:
        Rip(Settings(dpi_x=300, dpi_y=300, label_enabled=False)).process(
            str(sample_png), str(result), width_cm=2.54)

    assert failure.value.errno == errno.ENOSPC
    assert not result.exists()
    assert not list(tmp_path.glob("*.part"))
