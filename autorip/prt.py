"""Leitor/gravador do formato .PRT inferido de arquivo de referencia do usuario.

O layout deve ser tratado como especifico do equipamento e ainda precisa de prova
em uma impressora real; esta rotina valida a estrutura interna, nao a compatibilidade
com todo RIP/controlador.
"""
import os
import struct
import threading
import hashlib
import numpy as np

from .paths import patiently

HEADER_SIZE = 48
MAGIC = 0x5555
MAX_CHANNELS = 12


def plane_bytes_for(n_dots: int, align: int = 32) -> int:
    if type(n_dots) is not int or n_dots <= 0:
        raise ValueError("n_dots precisa ser um inteiro positivo.")
    if type(align) is not int or align <= 0 or align % 4:
        raise ValueError("align precisa ser um inteiro positivo, multiplo de 4.")
    dots = ((n_dots + align - 1) // align) * align
    return dots // 4


def _validate_pack_output(out, rows: int, plane_bytes: int) -> np.ndarray:
    """Confere o destino opcional antes de escrever qualquer byte nele."""
    if not isinstance(out, np.ndarray) or out.ndim != 2:
        raise ValueError("out precisa ser uma matriz NumPy 2-D.")
    if out.shape != (rows, plane_bytes) or out.dtype != np.uint8:
        raise ValueError("out precisa ter forma (linhas, plane_bytes) e tipo uint8.")
    if not out.flags.writeable:
        raise ValueError("out precisa ser gravavel.")
    return out


def pack2(a: np.ndarray, plane_bytes: int, out=None) -> np.ndarray:
    """Codifica uma matriz 2-D com niveis inteiros 0..3 em quatro pontos por byte.

    Com ``out`` (uint8, linhas × plane_bytes, pode ser uma vista com passo),
    escreve nele e o devolve: o bloco do PRT recebe o plano sem cópia extra.
    """
    a = np.asarray(a)
    if a.ndim != 2 or a.shape[0] <= 0 or a.shape[1] <= 0:
        raise ValueError("cada plano precisa ser uma matriz 2-D não vazia.")
    if type(plane_bytes) is not int or plane_bytes <= 0 or a.shape[1] > plane_bytes * 4:
        raise ValueError("plane_bytes não comporta a largura do plano.")
    output = (_validate_pack_output(out, a.shape[0], plane_bytes)
              if out is not None else None)
    if a.dtype == np.uint8:
        maximum = a.max()
        if maximum > 3:
            raise ValueError("níveis do plano precisam ser inteiros entre 0 e 3.")
        rows, dots = a.shape
        if maximum == 0:
            # A validacao ja provou que o plano esta vazio, sem outra varredura.
            if output is not None:
                output[...] = 0      # atribuição NumPy: sem o calloc de np.zeros
                return output
            return np.zeros((rows, plane_bytes), dtype=np.uint8)
        full = plane_bytes * 4
        # A multiplicacao modifica somente esta copia privada, nunca os planos
        # compartilhados pelo renderizador. O padding fica limitado a este buffer.
        if dots < full:
            data = np.empty((rows, full), dtype=np.uint8)
            data[:, :dots] = a
            data[:, dots:] = 0
        else:
            data = np.array(a, dtype=np.uint8, order="C", copy=True)
        words = data.view("<u4")
        # Para niveis 0..3, o byte alto do produto modulo 2**32 e
        # 64*a0 + 16*a1 + 4*a2 + a3, sem carries entre os termos.
        np.multiply(words, np.uint32(0x40100401), out=words)
        if output is not None:
            output[...] = data[:, 3::4]
            return output
        return data[:, 3::4].copy()
    if not np.issubdtype(a.dtype, np.integer) or np.any(a < 0) or np.any(a > 3):
        raise ValueError("níveis do plano precisam ser inteiros entre 0 e 3.")
    rows, dots = a.shape
    full = plane_bytes * 4
    if dots < full:
        a = np.pad(a, ((0, 0), (0, full - dots)))
    a = a.astype(np.uint8, copy=False).reshape(rows, plane_bytes, 4)
    packed = (a[..., 0] << 6) | (a[..., 1] << 4) | (a[..., 2] << 2) | a[..., 3]
    if output is not None:
        output[...] = packed
        return output
    return packed


def unpack2(b: np.ndarray, n_dots: int) -> np.ndarray:
    b = np.asarray(b)
    if b.ndim != 2 or not np.issubdtype(b.dtype, np.integer):
        raise ValueError("dados compactados precisam ser uma matriz 2-D de inteiros.")
    if np.any(b < 0) or np.any(b > 255):
        raise ValueError("cada byte compactado precisa estar entre 0 e 255.")
    if type(n_dots) is not int or n_dots <= 0 or n_dots > b.shape[1] * 4:
        raise ValueError("n_dots não cabe nos bytes fornecidos.")
    d = np.stack([(b >> 6) & 3, (b >> 4) & 3, (b >> 2) & 3, b & 3], axis=-1)
    return d.reshape(b.shape[0], -1)[:, :n_dots]


def _validate_plane_padding(block: np.ndarray, n_dots: int) -> None:
    """Rejeita níveis não-zero fora dos pontos declarados no bloco lido."""
    used_bytes, remainder = divmod(n_dots, 4)
    if remainder:
        unused_mask = (1 << (2 * (4 - remainder))) - 1
        if np.any(block[..., used_bytes] & unused_mask):
            raise ValueError("padding PRT contém pontos diferentes de zero fora de n_dots.")
        used_bytes += 1
    if used_bytes < block.shape[-1] and np.any(block[..., used_bytes:]):
        raise ValueError("padding PRT contém pontos diferentes de zero fora de n_dots.")


def make_header(dpi_x, dpi_y, plane_bytes, n_rows, n_dots, n_channels=12, bits=2):
    values = (dpi_x, dpi_y, plane_bytes, n_rows, n_dots, n_channels, bits)
    if any(type(value) is not int or value <= 0 or value >= 2**32 for value in values):
        raise ValueError("campos do cabeçalho PRT precisam ser inteiros positivos de 32 bits.")
    if n_channels > MAX_CHANNELS or bits != 2 or plane_bytes * 4 < n_dots:
        raise ValueError("dimensões, canais ou profundidade de pontos inválidos para PRT.")
    return struct.pack("<12I", MAGIC, dpi_x, dpi_y, plane_bytes, n_rows, n_dots, 0,
                       n_channels, bits, 0, 1, 0)


def _read_header_file(f):
    f.seek(0)
    raw = f.read(HEADER_SIZE)
    file_size = os.fstat(f.fileno()).st_size
    if len(raw) != HEADER_SIZE:
        raise ValueError("cabeçalho PRT truncado.")
    h = struct.unpack("<12I", raw)
    result = dict(magic=h[0], dpi_x=h[1], dpi_y=h[2], plane_bytes=h[3], n_rows=h[4],
                  n_dots=h[5], n_channels=h[7], bits=h[8])
    if result["magic"] != MAGIC:
        raise ValueError("assinatura PRT inválida.")
    if (h[6], h[9], h[10], h[11]) != (0, 0, 1, 0):
        raise ValueError("campos de controle do cabeçalho PRT inválidos.")
    if any(result[k] <= 0 for k in ("dpi_x", "dpi_y", "plane_bytes", "n_rows", "n_dots", "n_channels")):
        raise ValueError("dimensões PRT precisam ser positivas.")
    if result["n_channels"] > MAX_CHANNELS or result["bits"] != 2:
        raise ValueError("quantidade de canais ou profundidade PRT não suportada.")
    if result["n_dots"] > result["plane_bytes"] * 4:
        raise ValueError("plane_bytes não comporta n_dots no cabeçalho PRT.")
    expected_size = HEADER_SIZE + result["n_rows"] * result["n_channels"] * result["plane_bytes"]
    if file_size < expected_size:
        raise ValueError("corpo PRT truncado.")
    if file_size > expected_size:
        raise ValueError("corpo PRT contem bytes excedentes.")
    return result


def read_header(path):
    with open(path, "rb") as f:
        return _read_header_file(f)


class PrtWriter:
    """Grava .PRT em blocos e rejeita planos incompletos ou fora da geometria."""

    # A cada SYNC_STEP_BYTES gravados, sincroniza em segundo plano o que já está
    # no arquivo: o fsync final (obrigatório antes de publicar) fica curto e o
    # disco trabalha enquanto as tiras seguintes são renderizadas.
    SYNC_STEP_BYTES = 64 * 1024 * 1024

    def __init__(self, path, dpi_x, dpi_y, n_rows, n_dots, n_channels=12, *, hash_output=False):
        self.pb = plane_bytes_for(n_dots)
        self.n_channels = n_channels
        self.n_rows, self.n_dots = n_rows, n_dots
        header = make_header(dpi_x, dpi_y, self.pb, n_rows, n_dots, n_channels)
        self.written = 0
        self._unsynced = 0
        self._sync_thread = None
        self._sync_error = None
        self._close_error = None
        self._digest = hashlib.sha256() if hash_output else None
        self.output_sha256 = None
        self.f = patiently(open, path, "wb")
        try:
            self._write_all(header)
            if self._digest is not None:
                self._digest.update(header)
        except BaseException:
            self.f.close()
            raise

    def _write_all(self, data):
        """Escreve o buffer completo, mesmo que o stream aceite só uma parte."""
        view = memoryview(data).cast("B")
        offset = 0
        while offset < len(view):
            written = self.f.write(view[offset:])
            if written is None or written <= 0 or written > len(view) - offset:
                raise OSError("gravação do PRT interrompida antes do fim do buffer.")
            offset += written

    def write_block(self, planes):
        if self.f.closed:
            raise ValueError("o arquivo PRT já foi fechado.")
        # Um fsync parcial que terminou com erro torna inseguro continuar
        # renderizando: pare no próximo bloco, em vez de descobrir só no close.
        self._check_completed_sync()
        if not isinstance(planes, (list, tuple)) or len(planes) != self.n_channels:
            raise ValueError(f"o bloco precisa conter exatamente {self.n_channels} planos.")
        arrays = [np.asarray(plane) for plane in planes]
        if any(plane.ndim != 2 for plane in arrays):
            raise ValueError("todos os planos precisam ser matrizes 2-D.")
        rows = arrays[0].shape[0]
        if rows <= 0 or rows > self.n_rows - self.written:
            raise ValueError("quantidade de linhas excede o restante declarado no PRT.")
        if any(plane.shape != (rows, self.n_dots) for plane in arrays):
            raise ValueError("todos os planos precisam ter a mesma forma (linhas, n_dots).")
        out = np.empty((rows, self.n_channels, self.pb), dtype=np.uint8)
        packed = {}
        for index, plane in enumerate(arrays):
            key = (plane.__array_interface__["data"][0], plane.strides, plane.dtype.str)
            previous = packed.get(key)
            if previous is None:
                pack2(plane, self.pb, out=out[:, index, :])
                packed[key] = index
            else:
                out[:, index, :] = out[:, previous, :]
        # BufferedWriter aceita o buffer contíguo diretamente; não duplique o bloco.
        buffer = memoryview(out)
        self._write_all(buffer)
        if self._digest is not None:
            self._digest.update(buffer)
        self.written += rows
        self._unsynced += out.nbytes
        if self._unsynced >= self.SYNC_STEP_BYTES:
            self._background_sync()

    def _background_sync(self):
        thread = self._sync_thread
        if thread is not None and thread.is_alive():
            return  # um fsync por vez; o próximo bloco tenta de novo
        self.f.flush()
        self._unsynced = 0
        fd = self.f.fileno()

        def sync():
            try:
                os.fsync(fd)
            except OSError as exc:
                self._sync_error = exc

        self._sync_thread = threading.Thread(target=sync, name="autorip-prt-sync", daemon=True)
        self._sync_thread.start()

    def _wait_sync(self):
        thread, self._sync_thread = self._sync_thread, None
        if thread is not None:
            thread.join()
        if self._sync_error is not None:
            error, self._sync_error = self._sync_error, None
            raise error

    def _check_completed_sync(self):
        """Propaga uma falha de sync já terminada sem bloquear o renderizador."""
        thread = self._sync_thread
        if thread is not None and not thread.is_alive():
            self._wait_sync()

    def discard(self):
        """Fecha sem validar (falha/cancelamento), depois de esperar o fsync em curso."""
        try:
            self._wait_sync()
        except OSError:
            pass
        if not self.f.closed:
            self.f.close()

    def close(self):
        if self._close_error is not None:
            raise self._close_error
        if self.f.closed:
            return
        expected_size = HEADER_SIZE + self.n_rows * self.n_channels * self.pb
        failure = None
        try:
            actual_size = self.f.tell()
            self._wait_sync()
            self.f.flush()
            if self.written != self.n_rows or actual_size != expected_size:
                raise RuntimeError(f"arquivo PRT incompleto: {self.written}/{self.n_rows} linhas, {actual_size}/{expected_size} bytes.")
            # Publicar o arquivo somente apos sincronizar seus bytes com o disco.
            os.fsync(self.f.fileno())
        except BaseException as exc:
            failure = exc
        try:
            self.f.close()
        except BaseException as exc:
            if failure is None:
                failure = exc
        if failure is not None:
            self._close_error = failure
            raise failure
        if self._digest is not None:
            self.output_sha256 = self._digest.hexdigest()
            self._digest = None


def read_rows(path, y0, y1):
    with open(path, "rb") as f:
        h = _read_header_file(f)
        if type(y0) is not int or type(y1) is not int or y0 < 0 or y1 < y0 or y1 > h["n_rows"]:
            raise ValueError("intervalo de linhas fora dos limites do PRT.")
        if y0 == y1:
            return [np.empty((0, h["n_dots"]), dtype=np.uint8) for _ in range(h["n_channels"])]
        # Map only requested rows. Keep the validated descriptor open so a path
        # replacement cannot make the mapped bytes come from another PRT.
        row_bytes = h["n_channels"] * h["plane_bytes"]
        mapped = np.memmap(f, dtype=np.uint8, mode="r",
                           offset=HEADER_SIZE + y0 * row_bytes,
                           shape=(y1 - y0, h["n_channels"], h["plane_bytes"]))
        try:
            block = np.array(mapped)
        finally:
            # NumPy não expõe close() em memmap. Fechar o mmap subjacente depois
            # da cópia evita handles pendurados entre consultas, sobretudo no Windows.
            mmap_obj = getattr(mapped, "_mmap", None)
            if mmap_obj is not None:
                mmap_obj.close()
            del mapped
    _validate_plane_padding(block, h["n_dots"])
    return [unpack2(block[:, channel, :], h["n_dots"]) for channel in range(h["n_channels"])]
