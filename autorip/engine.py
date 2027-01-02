"""Motor do RIP: PNG -> (ICC) CMYK -> meio-tom estocástico 2 bits + branco automático -> .PRT"""
import math
import os
import io
import shutil
import tempfile
import threading
from collections import OrderedDict
from functools import lru_cache
import numpy as np
from PIL import ImageCms, ImageDraw, ImageFont, ImageOps
from . import ink_curves
from .imaging import Image
from scipy import ndimage as ndi
from .config import Settings, WHITE_DROP_LEVELS, LABEL_COLORS
from .prt import PrtWriter, plane_bytes_for, HEADER_SIZE
from .paths import move_unique, patiently, publish_unique_file
from . import morph
from . import resources

MIN_FREE_DISK_BYTES = 128 * 1024 * 1024  # reserva para logs, journal e sistema
RENDER_WORKERS_MAX = None  # automático; limites explícitos continuam úteis nos benchmarks
STRIP = 512  # reduz o pico de memoria em folhas largas
MAX_STRIP_MEMORY_BYTES = 2 * 1024 * 1024 * 1024
_BYTES_PER_RENDER_PIXEL = 96  # planos, alpha, CMYK float e buffers temporários
MAX_SOURCE_TRANSFORMS = 8
THRESHOLD_CACHE_ENTRIES = 4
# Deslocamento vertical da tela de meio-tom por tinta (linhas). Com a mesma tela
# em C, M, Y e K, as gotas das tintas caíam umas sobre as outras (ponto sobre
# ponto), o que granula cinzas, peles e laranjas. Telas deslocadas espalham as
# tintas como o FlexiPrint (sobreposição ~ independente).
# O preto usa a tela do ciano invertida: como no FlexiPrint, gotas de preto
# caem onde o ciano deixa espaço (sobreposição K+C abaixo da independente).
CHANNEL_SCREEN_ROWS = {"C": 0, "M": 64, "Y": 128, "K": 0}
CHANNEL_SCREEN_INVERTED = frozenset("K")
CHANNEL_SCREEN_SPAN = max(CHANNEL_SCREEN_ROWS.values())
THRESHOLD_CACHE_BYTES = 96 * 1024 * 1024
MAX_SOURCE_PROFILE_BYTES = 2 * 1024 * 1024
SOURCE_ICC_MIN_PIXELS = 4_000_000
SOURCE_ICC_ROWS = 256
DEFAULT_SOURCE_DPI = 300.0
SOURCE_DPI_ASSUMED = "autorip_source_dpi_assumed"
SHEET_KEY = "AutoRIP-Folha"          # folha já planejada para a largura do filme: não girar
def _host_cpu_count():
    reported = max(1, os.cpu_count() or 1)
    try:
        affinity = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        affinity = reported
    return max(1, min(reported, affinity))


def _available_cpu_count():
    """CPUs utilizáveis, respeitando afinidade e quota quando disponíveis."""
    host = _host_cpu_count()
    return min(host, resources.cpu_quota() or host)


# Fração da RAM livre que as tiras em paralelo podem reservar. A reserva por
# pixel (_BYTES_PER_RENDER_PIXEL) é ~1,8x o pico medido por worker, então o uso
# real fica perto de 28% da RAM livre. O teto antigo (2 GiB ou 1/8 da RAM)
# deixava uma folha de 58 cm com 1-4 workers mesmo em CPUs de 16+ threads.
RENDER_MEMORY_FRACTION = 0.5


def _memory_budget():
    available = resources.available_memory()
    if available is None:
        return 512 * 1024 * 1024
    return int(available * RENDER_MEMORY_FRACTION)


def _source_transform_workers(image):
    if image.width * image.height < SOURCE_ICC_MIN_PIXELS:
        return 1
    band_bytes = image.width * min(SOURCE_ICC_ROWS, image.height) * 4
    cpus = _available_cpu_count()
    if RENDER_WORKERS_MAX is not None:
        cpus = min(cpus, max(1, RENDER_WORKERS_MAX))
    return max(1, min(cpus,
                      (image.height + SOURCE_ICC_ROWS - 1) // SOURCE_ICC_ROWS,
                      _memory_budget() // max(1, band_bytes)))


GEOMETRY_BUDGET_BYTES = 512 * 1024 * 1024
FAST_GEOMETRY_BUDGET_BYTES = 1024 * 1024 * 1024   # modo rápido: tiras altas, menos halo


def _render_plan(n_dots, n_rows, halo, geometry_budget=None):
    cpus = _available_cpu_count()
    if RENDER_WORKERS_MAX is not None:
        cpus = min(cpus, max(1, RENDER_WORKERS_MAX))
    parallel = n_rows >= STRIP * 3 and n_dots * n_rows >= 1_000_000
    row_bytes = max(1, n_dots * _BYTES_PER_RENDER_PIXEL)
    # A altura da tira define a janela do Lanczos e, portanto, os bytes do PRT.
    # Ela depende só da largura e do halo, nunca da CPU ou da RAM: o mesmo
    # arquivo gera o mesmo PRT em qualquer computador. Tiras altas também
    # diluem o halo recalculado (antes, 24 linhas úteis para 140 de halo).
    geometry_budget = min(MAX_STRIP_MEMORY_BYTES, GEOMETRY_BUDGET_BYTES if geometry_budget is None else geometry_budget)
    available_rows = geometry_budget // row_bytes - 2 * halo
    if available_rows < 1:
        raise ValueError("A largura/DPI exigem mais memória do que o limite seguro de processamento por tira.")
    strip_rows = min(STRIP, available_rows)
    memory_workers = _memory_budget() // ((strip_rows + 2 * halo) * row_bytes)
    if memory_workers < 1:
        raise ValueError("RAM disponível insuficiente para uma tira com a geometria de impressão preservada.")
    workers = min(cpus if parallel else 1, memory_workers,
                  (n_rows + strip_rows - 1) // strip_rows)
    return workers, strip_rows
def _plane_with_zero_halo(height, width, start, stop):
    """Plano uint8 com as linhas fora de [start, stop) zeradas; o meio fica por escrever.

    np.zeros (calloc) zera o plano inteiro segurando o GIL; aqui só o halo é
    zerado (atribuição NumPy, sem GIL) e o chamador escreve todo o meio.
    """
    plane = np.empty((height, width), np.uint8)
    plane[:start] = 0
    plane[stop:] = 0
    return plane


# Cinza de 16/32 bits (PNG/TIFF "Grayscale 16 bits"): o Pillow converte para RGBA saturando
# tudo acima de 255 em branco, e a arte sumia. Reduz para 8 bits com arredondamento.
_HIGH_BIT_GRAY = frozenset({"I;16", "I;16L", "I;16B", "I;16N", "I", "F"})
_HIGH_BIT_ROWS = 1024
_GRAY16_TO_8 = ((np.arange(65536, dtype=np.uint32) * 255 + 32767) // 65535).astype(np.uint8)


def _high_bit_gray_to_8bit(image):
    """Cinza de alta profundidade -> "L" (ou "LA" com chave de transparência), em faixas."""
    width, height = image.size
    out = np.empty((height, width), dtype=np.uint8)
    key = image.info.get("transparency")
    alpha = (np.empty((height, width), dtype=np.uint8)
             if isinstance(key, (int, float)) and not isinstance(key, bool) else None)
    unit_float = False
    full_scale = 65535
    if image.mode == "F":
        low, high = image.getextrema()
        unit_float = high is not None and high <= 1.0 and (low is None or low >= 0.0)
    elif image.mode == "I":
        # "I" é inteiro de 32 bits: amostras acima de 16 bits usam a faixa inteira do tipo,
        # em vez de saturar tudo acima de 65535 em branco.
        low, high = image.getextrema()
        if high is not None and high > 65535:
            full_scale = 2 ** 31 - 1
    for top in range(0, height, _HIGH_BIT_ROWS):
        band = image.crop((0, top, width, min(height, top + _HIGH_BIT_ROWS)))
        try:
            values = np.asarray(band)
        finally:
            band.close()
        rows = slice(top, top + values.shape[0])
        if image.mode == "F":
            scaled = np.nan_to_num(values.astype(np.float64), nan=0.0) * (255.0 if unit_float else 255.0 / 65535.0)
            out[rows] = np.clip(np.rint(scaled), 0, 255).astype(np.uint8)
        elif (full_scale == 65535 and values.dtype.kind == "u"
              and values.dtype.itemsize == 2):
            # PNG/TIFF uint16 cobre todos os valores da faixa: uma LUT evita
            # promover cada amostra a int64 e alocar buffers aritméticos largos.
            out[rows] = _GRAY16_TO_8[values]
        else:
            wide = np.clip(values.astype(np.int64), 0, full_scale)
            out[rows] = ((wide * 255 + full_scale // 2) // full_scale).astype(np.uint8)
        if alpha is not None:
            alpha[rows] = np.where(values == key, 0, 255).astype(np.uint8)
    gray = Image.fromarray(out, "L")
    if alpha is not None:
        gray.putalpha(Image.fromarray(alpha, "L"))
    gray.info.update({k: v for k, v in image.info.items() if k != "transparency"})
    return gray


_ARRAY_MODES = {"L": (), "CMYK": (4,), "RGBA": (4,), "RGBX": (4,)}


def _image_array(image, mode=None, transform=None):
    """Raster do Pillow (convertido para ``mode`` ou pela transformação ICC) num array.

    ``np.asarray``/``tobytes`` copiam o raster duas vezes segurando o GIL (o
    codificador em pedaços e o join): com 4 workers, isso enfileirava as tiras.
    Com ``convert_into`` (Pillow 13), o Pillow converte direto na memória do
    array e o laço de conversão libera o GIL; o ICC escreve no mesmo lugar.
    Sem ele (Pillow antigo), cai na cópia de antes. Mesmos bytes.
    """
    mode = mode or image.mode
    width, height = image.size
    convert_into = getattr(image.im, "convert_into", None)
    direct = mode in _ARRAY_MODES and width > 0 and height > 0 and (
        convert_into is not None if transform is None
        else getattr(transform, "output_mode", None) == mode and hasattr(transform, "apply"))
    if direct:
        out = np.empty((height, width) + _ARRAY_MODES[mode], np.uint8)
        with Image.frombuffer(mode, (width, height), out, "raw", mode, 0, 1) as target:
            if transform is None:
                convert_into(target.im)
            else:
                try:
                    transform.apply(image, target)
                except (TypeError, ValueError) as error:   # como ImageCms.applyTransform
                    raise ImageCms.PyCMSError(error) from error
        out.setflags(write=False)       # como o array de antes (bytes imutáveis)
        return out
    converted = (ImageCms.applyTransform(image, transform) if transform is not None
                 else image if image.mode == mode else image.convert(mode))
    try:
        # O buffer bytes pertence ao array, independentemente do raster Pillow.
        return np.frombuffer(converted.tobytes(), dtype=np.uint8).reshape(
            (height, width) + _ARRAY_MODES.get(mode, (len(converted.getbands()),)))
    finally:
        if converted is not image:
            converted.close()


def _used_columns(image):
    """Colunas com algum byte diferente de zero (todas as bandas).

    A projeção do Pillow (C, sem cópia) diz por coluna se há pixel diferente de
    zero; sem ela, a leitura do raster inteiro, como antes.
    """
    projection = getattr(image.im, "getprojection", None)
    if projection is not None:
        columns = projection()[0]
        if len(columns) == image.width:
            return np.frombuffer(columns, np.uint8) != 0
    return np.asarray(image).any(axis=(0, 2))


def _column_runs(used, gap):
    """Trechos [x0, x1) de colunas usadas; buracos de até ``gap`` colunas são unidos."""
    index = np.flatnonzero(used)
    if not len(index):
        return []
    breaks = np.flatnonzero(np.diff(index) > gap + 1)
    starts = np.concatenate(([index[0]], index[breaks + 1]))
    ends = np.concatenate((index[breaks], [index[-1]])) + 1
    return list(zip(starts.tolist(), ends.tolist()))


class _SplitStrip:
    """Tira com a passada vertical feita; a horizontal só onde é usada.

    A horizontal do Pillow é independente por linha: a cor só a recebe no
    núcleo (``crop``). O alfa de todas as linhas é a banda "a" da passada
    vertical, ampliada só na horizontal (modo L, mesma conta canal a canal): a
    vertical não é refeita para o alfa, e a cor do halo não é tocada. Imita o
    que o render usa de PIL.Image (mode, width, transpose espelhado, crop do
    núcleo).
    """

    def __init__(self, vertical, width, core0, core1):
        self.vertical, self.width, self.height = vertical, width, vertical.height
        self.mode = vertical.mode
        self.core0, self.core1 = core0, core1
        self.mirror = False

    def transpose(self, method):
        if method != Image.FLIP_LEFT_RIGHT:
            raise ValueError("a tira em duas passadas só espelha na horizontal.")
        self.mirror = not self.mirror
        return self

    def _oriented(self, image):
        if not self.mirror:
            return image
        with image:
            return image.transpose(Image.FLIP_LEFT_RIGHT)

    def alpha(self):
        """Alfa uint8 de todas as linhas da tira (com halo)."""
        # Banda da vertical: largura da arte (não a do PRT), cópia pequena; a
        # horizontal sem box usa os mesmos coeficientes do resize único.
        with self.vertical.getchannel("a") as vertical_alpha, \
                vertical_alpha.resize((self.width, self.height), Image.LANCZOS) as band:
            alpha = _image_array(band)
        if not self.mirror:
            return alpha
        # Espelho no NumPy (cópia invertida, ~2× mais rápida que o transpose do
        # Pillow seguido da conversão para array): mesmos bytes.
        alpha = np.ascontiguousarray(alpha[:, ::-1])
        alpha.setflags(write=False)
        return alpha

    def crop(self, box):
        if tuple(box) != (0, self.core0, self.width, self.core1):
            raise ValueError("a tira em duas passadas só entrega as linhas do núcleo.")
        with self.vertical.crop((0, self.core0, self.vertical.width, self.core1)) as rows:
            return self._oriented(rows.resize((self.width, rows.height), Image.LANCZOS))

    def close(self):
        self.vertical.close()


class _CmykSource:
    """Arte já em CMYK (pré-multiplicado pelo alfa) e alfa separado.

    Imita o necessário de PIL.Image para a reamostragem por tiras: resize, crop,
    transpose e close aplicados aos dois rasters com a mesma geometria.
    """
    mode = "CMYK"

    def __init__(self, cmyk, alpha=None):
        self.cmyk, self.alpha = cmyk, alpha

    @property
    def size(self):
        return self.cmyk.size

    @property
    def width(self):
        return self.cmyk.width

    @property
    def height(self):
        return self.cmyk.height

    def _both(self, method, *args, **kwargs):
        return _CmykSource(getattr(self.cmyk, method)(*args, **kwargs),
                           None if self.alpha is None else getattr(self.alpha, method)(*args, **kwargs))

    def resize(self, *args, **kwargs):
        return self._both("resize", *args, **kwargs)

    def crop(self, *args, **kwargs):
        return self._both("crop", *args, **kwargs)

    def transpose(self, *args, **kwargs):
        return self._both("transpose", *args, **kwargs)

    def close(self):
        self.cmyk.close()
        if self.alpha is not None:
            self.alpha.close()


CMYK_SOURCE_ROWS = 256
# Conversão sem perfil: até o meio-tom só C+M+Y; daí ao preto a tinta preta assume, e o preto puro é só K.
_BLACK_START = 96
_BLACK_SHARE = np.array([0 if level <= _BLACK_START else
                         round(255 * ((level - _BLACK_START) / (255 - _BLACK_START)) ** 1.4)
                         for level in range(256)], dtype=np.uint8)


def _split_black(cmyk):
    """Troca a parte neutra e escura de C+M+Y por tinta preta; ``cmyk`` é uint8 (..., 4) sem preto."""
    out = np.array(cmyk, dtype=np.uint8)
    black = _BLACK_SHARE[out[..., :3].min(axis=-1)]
    out[..., :3] -= black[..., None]
    out[..., 3] = black
    return out




def _same_volume(first, second):
    """True quando duas pastas estão no mesmo volume (hard-link/rename possíveis)."""
    return os.stat(first).st_dev == os.stat(second).st_dev


def needs_rotation(width_cm, height_cm, max_width_cm):
    """Gira 90° para usar a maior largura da folha.

    Gira quando a arte é mais alta que larga e a altura cabe na largura máxima
    de impressão, ou quando a arte só cabe deitada (mais larga que o máximo,
    altura dentro dele). Medidas em cm; valores inválidos nunca giram.
    """
    try:
        width_cm, height_cm, max_width_cm = float(width_cm), float(height_cm), float(max_width_cm)
    except (TypeError, ValueError):
        return False
    if not all(math.isfinite(v) and v > 0 for v in (width_cm, height_cm, max_width_cm)):
        return False
    if height_cm > max_width_cm + 1e-6:
        return False
    return height_cm > width_cm + 1e-6 or width_cm > max_width_cm + 1e-6


class _Screens(list):
    """Telas C, M, Y, K do caminho por tabela; `rows` = (linha inicial, invertida) de cada uma.

    Uma tela None é montada só se precisar (a grade inversa dispensa a tela da tira).
    `out` (opcional): destino de cada tinta, já dentro do plano final da tira.
    """
    rows = None
    out = None


def _greater_tiled(values, band, y0):
    """values > band[(y0 + i) % ny], comparando blocos de linhas sem copiar a grade."""
    out = np.empty(values.shape, np.bool_)
    ny = band.shape[0]
    row, height = 0, values.shape[0]
    phase = y0 % ny
    while row < height:
        count = min(ny - phase, height - row)
        np.greater(values[row:row + count], band[phase:phase + count], out=out[row:row + count])
        row += count
        phase = 0
    return out


def _fully_opaque_rgba(image):
    """RGBA (já convertido, chave de cor aplicada ao alfa) com o alfa todo 255.

    As quatro bordas primeiro (recortes de 1 pixel): arte com fundo
    transparente sai aqui, em microssegundos. Só a arte de bordas opacas paga
    uma varredura completa da banda alfa.
    """
    if not isinstance(image, Image.Image) or image.mode != "RGBA" or image.width <= 0 or image.height <= 0:
        return False
    width, height = image.size
    for box in ((0, 0, width, 1), (0, height - 1, width, height), (0, 0, 1, height), (width - 1, 0, width, height)):
        with image.crop(box) as edge:
            if edge.getextrema()[3] != (255, 255):
                return False
    # Depois da rejeição rápida pelas bordas, examine só o alfa: getextrema()
    # na imagem RGBA também varre os três canais RGB, que não influem na decisão.
    alpha = image.getchannel("A")
    try:
        return alpha.getextrema() == (255, 255)
    finally:
        alpha.close()


def _safe_source_dpi(value, default=DEFAULT_SOURCE_DPI):
    """Retorna um DPI finito e positivo; metadado ausente ou corrompido usa o padrão."""
    try:
        dpi = float(value)
    except (OverflowError, TypeError, ValueError):
        return default
    return dpi if math.isfinite(dpi) and dpi > 0 else default


@lru_cache(maxsize=16)
def _blue_noise(h=256, w=256, sx=1.0, sy=None, seed=7):
    """Ruido azul aproximado (anisotropico para 720x2400): ruido branco passa-alta + ranking."""
    rng = np.random.default_rng(seed)
    sy = sy or sx * (2400 / 720)   # sigma em linhas ~3.33x o de colunas (grade anisotropica)
    n = rng.random((h, w))
    low = ndi.gaussian_filter(n, sigma=(sy, sx), mode="wrap")
    hp = n - low
    order = np.argsort(hp.ravel())
    r = np.empty(h * w)
    r[order] = (np.arange(h * w) + 0.5) / (h * w)
    noise = r.reshape(h, w)
    noise.setflags(write=False)
    return noise


class NotEnoughSpace(ValueError):
    """O PRT não cabe no disco agora; ``needed`` é o espaço livre que ele pede."""

    def __init__(self, message, needed):
        super().__init__(message)
        self.needed = needed


class Rip:
    def __init__(self, s: Settings):
        self.s = s.validate()
        self.noise = _blue_noise(256, 256, sx=1.0, sy=s.dpi_y / s.dpi_x)
        self._opaque_noise = self.noise
        self._opaque_ranks = None
        self._threshold_noise32 = None
        self._threshold_cache = {}
        self._threshold_lock = threading.Lock()
        self.transform = None
        self.icc_error = None
        self._source_transforms = threading.local()
        if s.icc_path:
            try:
                if not os.path.isfile(s.icc_path):
                    raise FileNotFoundError(s.icc_path)
                srgb = ImageCms.createProfile("sRGB")
                # Pelos bytes, não pelo caminho: aberto pelo caminho, o Windows não deixa trocar nem apagar
                # o arquivo, nem tirar o pen drive, enquanto o AutoRIP estiver aberto.
                with open(s.icc_path, "rb") as source:
                    prof = ImageCms.getOpenProfile(io.BytesIO(source.read()))
                flags = ImageCms.Flags.BLACKPOINTCOMPENSATION if s.black_point_comp else 0
                # LittleCMS: transforme compartilhada por threads exige desativar cache de pixel.
                flags |= ImageCms.Flags.NOCACHE
                self.transform = ImageCms.buildTransform(
                    srgb, prof, "RGB", "CMYK", renderingIntent=ImageCms.Intent(s.intent), flags=flags)
            except Exception as exc:
                self.icc_error = f"Perfil ICC indisponível ou inválido: {exc}"

    @staticmethod
    def _build_source_transform(embedded, mode, intent, flags, output_mode="RGBA"):
        profile = ImageCms.ImageCmsProfile(io.BytesIO(embedded))
        return ImageCms.buildTransform(profile, ImageCms.createProfile("sRGB"), mode,
                                       output_mode, renderingIntent=intent, flags=flags)

    def _source_transform(self, embedded, mode, output_mode="RGBA"):
        flags = ImageCms.Flags.BLACKPOINTCOMPENSATION if self.s.black_point_comp else 0
        intent = self.s.intent
        arguments = (mode, intent, flags)
        if output_mode != "RGBA":
            arguments += (output_mode,)
        if MAX_SOURCE_TRANSFORMS <= 0 or len(embedded) > MAX_SOURCE_PROFILE_BYTES:
            return self._build_source_transform(embedded, *arguments)
        # Cada thread possui suas transformações: mantém o cache de pixels do
        # LittleCMS sem compartilhar estado mutável entre trabalhos simultâneos.
        local = self._source_transforms
        if not hasattr(local, "cache"):
            local.cache = OrderedDict()
            local.profile_bytes = 0
        key = (bytes(embedded), *arguments)
        cached = local.cache.get(key)
        if cached is not None:
            local.cache.move_to_end(key)
            return cached
        transform = self._build_source_transform(*key)
        local.cache[key] = transform
        local.profile_bytes += len(key[0])
        while (len(local.cache) > MAX_SOURCE_TRANSFORMS
               or local.profile_bytes > MAX_SOURCE_PROFILE_BYTES):
            previous, _ = local.cache.popitem(last=False)
            local.profile_bytes -= len(previous[0])
        return transform

    def _source_rgba(self, source: Image.Image, *, in_place=False) -> Image.Image:
        # Somente o carregador pode ceder um raster RGBA que acabou de decodificar.
        # Imagens mapeadas/read-only continuam no caminho com buffer independente.
        reuse = in_place and source.mode == "RGBA" and not source.readonly
        embedded = source.info.get("icc_profile")
        if not embedded:
            return source if reuse else source.convert("RGBA")
        try:
            mode = "RGB" if source.mode in ("P", "PA") else "L" if source.mode == "LA" else source.mode
            transform = self._source_transform(embedded, mode)
            if source.mode == "RGBA":
                if _source_transform_workers(source) > 1:
                    target = source if reuse else source.copy()
                    try:
                        if self._parallel_source_transform(target, embedded, transform):
                            return target
                    except BaseException:
                        if target is not source:
                            target.close()
                        raise
                    if target is not source:
                        target.close()
                if reuse:
                    ImageCms.applyTransform(source, transform, inPlace=True)
                    return source
                # LittleCMS/Pillow preservam o alfa em RGBA -> RGBA. Não crie
                # dois rasters RGB e outro canal A para restaurá-lo depois.
                return ImageCms.applyTransform(source, transform)
            if source.mode in ("RGBA", "P", "PA"):
                color = source.convert("RGB")
            elif source.mode == "LA":
                color = source.getchannel("L")
            else:
                color = source
            try:
                rgba = ImageCms.applyTransform(color, transform)
            finally:
                if color is not source:
                    color.close()
            try:
                if source.mode in ("RGBA", "LA", "PA"):
                    # O alfa já existe: não copie o raster RGBA inteiro para lê-lo.
                    alpha = source.getchannel("A")
                    try:
                        rgba.putalpha(alpha)
                    finally:
                        alpha.close()
                elif "transparency" in source.info:
                    # Paleta/chave de cor ainda precisam da expansão do Pillow.
                    expanded = source.convert("RGBA")
                    try:
                        alpha = expanded.getchannel("A")
                        try:
                            rgba.putalpha(alpha)
                        finally:
                            alpha.close()
                    finally:
                        expanded.close()
                else:
                    # RGB/LAB podem ter padding no quarto byte; CMYK não tem
                    # alfa. Nunca interprete esses bytes como transparência.
                    rgba.putalpha(255)
            except Exception:
                rgba.close()
                raise
            return rgba
        except Exception as exc:
            raise ValueError(f"Perfil ICC de entrada indisponível ou inválido: {exc}") from exc

    # Referências estáveis preservam hooks de carregadores/conversores personalizados.
    _builtin_source_rgba = _source_rgba

    def _source_rgb(self, source, *, in_place=False):
        """RGB sem chave de cor: core privado e ICC sem expansão para RGBA."""
        if source.mode != "RGB" or "transparency" in source.info:
            raise ValueError("O caminho RGB exige uma origem opaca sem chave de cor.")
        embedded = source.info.get("icc_profile")
        try:
            transform = self._source_transform(embedded, "RGB", "RGB") if embedded else None
        except Exception as exc:
            raise ValueError(f"Perfil ICC de entrada indisponível ou inválido: {exc}") from exc
        reuse = in_place and not source.readonly
        rgb = source if reuse else source.copy()
        try:
            if transform is not None:
                try:
                    if not self._parallel_source_transform(rgb, embedded, transform):
                        ImageCms.applyTransform(rgb, transform, inPlace=True)
                except Exception as exc:
                    raise ValueError(f"Perfil ICC de entrada indisponível ou inválido: {exc}") from exc
            # O wrapper não mantém ImageFile/descritor vivo e compartilha só o core
            # privado. O carregador fecha a origem antes de entregar o raster.
            return rgb._new(rgb.im) if reuse else rgb
        except BaseException:
            if rgb is not source:
                rgb.close()
            raise

    def _parallel_source_transform(self, image, embedded, serial_transform):
        """ICC por faixas privadas; o thread principal recorta e publica cada faixa."""
        workers = _source_transform_workers(image)
        if workers < 2:
            return False
        from collections import deque
        from concurrent.futures import ThreadPoolExecutor
        pending = deque()
        starts = iter(range(0, image.height, SOURCE_ICC_ROWS))
        pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="autorip-source")
        # Um perfil maior que o cache persistente ainda pode ser reutilizado
        # pelas faixas deste trabalho. O contexto morre junto com o worker.
        worker_context = threading.local()

        def apply(band):
            transform = getattr(worker_context, "transform", None)
            if transform is None:
                transform = self._source_transform(embedded, image.mode, image.mode)
                worker_context.transform = transform
            ImageCms.applyTransform(band, transform, inPlace=True)

        def submit():
            start = next(starts, None)
            if start is None:
                return
            band = image.crop((0, start, image.width, min(image.height, start + SOURCE_ICC_ROWS)))
            try:
                future = pool.submit(apply, band)
            except BaseException:
                band.close()
                raise
            pending.append((start, band, future))

        try:
            for _ in range(workers):
                submit()
            while pending:
                start, band, future = pending.popleft()
                try:
                    future.result()
                    image.paste(band, (0, start))
                finally:
                    if future.done():
                        band.close()
                    else:
                        pending.appendleft((start, band, future))
                submit()
            image.info["icc_profile"] = serial_transform.output_profile.tobytes()
            return True
        finally:
            for _, _, future in pending:
                future.cancel()
            pool.shutdown(wait=True, cancel_futures=True)
            for _, band, _ in pending:
                band.close()

    def _load_source(self, path, source_ready=None, *, native_opaque=False):
        """Entrega RGBA ou, quando solicitado, RGB opaco privado com arquivo fechado."""
        im = None
        with Image.open(path) as opened:
            try:
                if opened.width <= 0 or opened.height <= 0:
                    raise ValueError("A imagem precisa ter largura e altura maiores que zero.")
                orientation = opened.getexif().get(274, 1)
                # Sem rotação/reflexão, use a imagem aberta até a conversão RGBA.
                source = ImageOps.exif_transpose(opened) if orientation in (2, 3, 4, 5, 6, 7, 8) else opened
                try:
                    if source is not opened:
                        # A rotação possui um raster próprio; não retenha mais
                        # uma imagem inteira durante a transformação de cor.
                        opened.close()
                    source.load()
                    if source.mode in _HIGH_BIT_GRAY:
                        wide = source
                        source = _high_bit_gray_to_8bit(wide)
                        if wide is not opened:
                            wide.close()
                    if source_ready is not None:
                        # A origem já está orientada, antes do ICC. O observador
                        # pode lê-la durante a chamada, sem reter ou alterar o raster.
                        source_ready(source)
                    has_alpha = source.mode in ("RGBA", "LA", "PA") or "transparency" in source.info
                    source_dpi = source.info.get("dpi", (DEFAULT_SOURCE_DPI, DEFAULT_SOURCE_DPI))
                    try:
                        raw_dpi_x, raw_dpi_y = source_dpi[0], source_dpi[1]
                    except (IndexError, TypeError):
                        raw_dpi_x = raw_dpi_y = None
                    source_dpi_x, source_dpi_y = _safe_source_dpi(raw_dpi_x), _safe_source_dpi(raw_dpi_y)
                    dpi_assumed = ("dpi" not in source.info
                                   or _safe_source_dpi(raw_dpi_x, None) is None
                                   or _safe_source_dpi(raw_dpi_y, None) is None)
                    if orientation in (5, 6, 7, 8):
                        source_dpi_x, source_dpi_y = source_dpi_y, source_dpi_x
                    builtin_converter = getattr(self._source_rgba, "__func__", None) is Rip._builtin_source_rgba
                    if native_opaque and source.mode == "RGB" and not has_alpha and builtin_converter:
                        im = self._source_rgb(source, in_place=True)
                    else:
                        im = self._source_rgba(source, in_place=True)
                        if native_opaque and builtin_converter and _fully_opaque_rgba(im):
                            # Alfa todo 255 depois da conversão nativa (RGBA exportado
                            # "com transparência" sem transparência, paleta, cinza, chave
                            # de cor sem uso): o caminho opaco dá os mesmos bytes (alfa
                            # 255 reamostrado continua 255, cor pré-multiplicada = cor,
                            # branco de alfa cheio = binário) sem o alfa, as bordas e a
                            # morfologia do branco por tira. ICC e paleta já aplicados.
                            rgba, im = im, None
                            try:
                                im = rgba.convert("RGB")
                            finally:
                                if rgba is not source:
                                    rgba.close()
                    if dpi_assumed:
                        # Sinaliza ao painel que o tamanho usou o DPI padrão.
                        im.info[SOURCE_DPI_ASSUMED] = True
                    if source.info.get(SHEET_KEY):
                        im.info[SHEET_KEY] = True
                finally:
                    if source is not opened and source is not im:
                        source.close()
            finally:
                # O context manager fecha o arquivo. Preserve apenas o raster
                # privado cuja propriedade foi transferida ao chamador.
                if opened is not im:
                    opened.close()
        return im, has_alpha, source_dpi_x, source_dpi_y

    _builtin_load_source = _load_source

    @property
    def _generic_black(self):
        return self.transform is None and getattr(self.s, "generic_black", False)

    def _builtin_color_path(self):
        """Só o caminho nativo pode trocar a ordem ICC/reamostragem (testes e extensões não)."""
        return (getattr(self._to_cmyk, "__func__", None) is Rip._builtin_to_cmyk
                and getattr(self._render, "__func__", None) is Rip._builtin_render
                and self._strip_alpha is Rip._strip_alpha and self._strip_rgb is Rip._strip_rgb
                and self._resample_strip is Rip._resample_strip)

    def _cmyk_source(self, im):
        """Converte a arte para CMYK uma vez, na resolução de origem (experimental).

        RGBA: o CMYK é pré-multiplicado pelo alfa, como a tinta final (CMYK·alfa)
        que o caminho padrão calcula depois da reamostragem. Faixas em paralelo:
        o LittleCMS libera o GIL.
        """
        alpha = im.getchannel("A") if im.mode == "RGBA" else None
        rgb = im if im.mode == "RGB" else im.convert("RGB")
        if rgb is not im:
            im.close()
        height = rgb.height
        out = np.empty((height, rgb.width, 4), np.uint8)
        alpha_arr = None if alpha is None else np.asarray(alpha)

        def band(start):
            end = min(height, start + CMYK_SOURCE_ROWS)
            with rgb.crop((0, start, rgb.width, end)) as piece:
                color = (ImageCms.applyTransform(piece, self.transform) if self.transform is not None
                         else piece.convert("CMYK"))
                with color:
                    values = np.asarray(color)
                    if self._generic_black:
                        values = _split_black(values)
            if alpha_arr is None:
                out[start:end] = values
            else:
                scaled = values.astype(np.uint16) * alpha_arr[start:end, :, None]
                scaled += 127
                out[start:end] = scaled // 255

        starts = range(0, height, CMYK_SOURCE_ROWS)
        workers = max(1, min(_available_cpu_count(), len(starts)))
        try:
            if workers > 1:
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="autorip-cmyk") as pool:
                    list(pool.map(band, starts))
            else:
                for start in starts:
                    band(start)
        finally:
            rgb.close()
        return _CmykSource(Image.fromarray(out, "CMYK"), alpha)

    def _cmyk_strip_levels(self, strip):
        """Tinta float32 0..1 de uma tira CMYK já convertida (limites de tinta aplicados)."""
        a = np.divide(np.asarray(strip.cmyk), np.float32(255), dtype=np.float32)
        lim = [self.s.ink_limit.get(k, 100) / 100.0 for k in "CMYK"]
        if any(value != 1.0 for value in lim):
            a *= np.asarray(lim, dtype=np.float32)
            np.clip(a, 0, 1, out=a)
        return a

    @staticmethod
    def _prepare_resampling(im, n_dots, art_rows):
        # Pillow repete esta conversão da imagem inteira em cada resize RGBA.
        # Mantenha o atalho 1:1: converter e voltar pode quantizar cores com alfa.
        if im.mode == "RGB" or (n_dots, art_rows) == im.size:
            return im
        prepared = im.convert("RGBa")
        im.close()
        return prepared

    @staticmethod
    def _resample_strip(im, n_dots, art_rows, row0, row1):
        if (im.mode == "RGBA" and im.size == (n_dots, art_rows)
                and max(im.size) <= 2**24):
            # O box do Pillow usa float32: preserve o resize acima da faixa de
            # inteiros exatos, sem impor um limite novo ao tamanho da imagem.
            region = im.crop((0, row0, n_dots, row1))
            if row0 != 0 or row1 != im.height:
                # resize RGBA parcial faz este round-trip mesmo em 1:1. Preserve
                # sua quantizacao, mas converta somente a regiao necessaria.
                try:
                    premultiplied = region.convert("RGBa")
                finally:
                    region.close()
                try:
                    return premultiplied.convert("RGBA")
                finally:
                    premultiplied.close()
            return region
        sy = im.height / art_rows
        box = (0, row0 * sy, im.width, row1 * sy)
        return im.resize((n_dots, row1 - row0), Image.LANCZOS, box=box)

    @staticmethod
    @lru_cache(maxsize=1)
    def _pillow_vertical_first():
        """Este Pillow faz a passada vertical antes da horizontal neste regime?

        O Pillow 13 reamostra primeiro na vertical quando a altura encolhe mais
        que o dobro do que a largura encolhe (caso das tiras: poucas linhas de uma
        imagem alta, largura ampliada). Aí a horizontal é linha a linha sobre o
        resultado da vertical e pode ser separada sem mudar um byte. Versões que
        façam outra ordem falham nesta prova (conteúdo aleatório) e ficam no
        resize único.
        """
        rng = np.random.default_rng(7)
        source = Image.fromarray(rng.integers(0, 256, (61, 23, 4), dtype=np.uint8), "RGBa")
        box, size = (0, 10.37, 23, 14.91), (57, 11)
        with source, source.resize(size, Image.LANCZOS, box=box) as whole, \
                source.resize((23, 11), Image.LANCZOS, box=box) as vertical, \
                vertical.resize(size, Image.LANCZOS) as split, \
                vertical.getchannel("a") as band, band.resize(size, Image.LANCZOS) as alpha, \
                whole.getchannel("a") as expected:
            return whole.tobytes() == split.tobytes() and alpha.tobytes() == expected.tobytes()

    def _split_strip(self, im, n_dots, art_rows, row0, row1, core0, core1):
        """Reamostragem da tira em duas passadas, a horizontal só onde é usada.

        Devolve None quando o resize único deve ser mantido. A cor só é gravada
        no núcleo [core0, core1); o halo serve só ao alfa do branco. Com a vertical
        primeiro (mesmo box, mesmos coeficientes), a horizontal RGBa fica no
        núcleo e o halo recebe só a do alfa: bytes idênticos ao resize único.
        """
        h = row1 - row0
        if (im.mode not in ("RGBa", "RGB") or n_dots == im.width
                or not row0 <= core0 < core1 <= row1 or (core0, core1) == (row0, row1)
                or self._resample_strip is not Rip._resample_strip
                or self._strip_alpha is not Rip._strip_alpha):
            return None
        # Regra de ordem do Pillow (Resample.c): vertical primeiro se a altura
        # encolhe mais que o dobro do que a largura encolhe.
        shrink_y, shrink_x = im.height - h, im.width - n_dots
        if not (shrink_y > 0 and shrink_y > shrink_x * 2) or not Rip._pillow_vertical_first():
            return None
        sy = im.height / art_rows
        box = (0, row0 * sy, im.width, row1 * sy)
        vertical = self._vertical_pass(im, h, box)
        return _SplitStrip(vertical, n_dots, core0 - row0, core1 - row0)

    # Abaixo desta fração de colunas com arte, a vertical vai só nos trechos.
    VERTICAL_RUNS_MAX_OCCUPANCY = 0.7
    VERTICAL_RUNS_GAP = 32          # buracos de até 32 colunas vazias não separam trechos

    @staticmethod
    def _vertical_pass(im, h, box):
        """Passada vertical da tira, só nas colunas com arte quando compensa.

        A vertical do Pillow é independente por coluna, e coluna toda zero
        (RGBa: cor e alfa) sai zero. Cada trecho é reamostrado com o mesmo box em
        y e x inteiro (a horizontal de escala 1 é identidade) e colado numa
        imagem zerada: bytes idênticos ao resize da largura inteira. Em folhas
        com muitos logos sobre fundo transparente, a maior parte das colunas
        de uma tira é vazia.
        """
        width = im.width
        if im.mode == "RGBa" and width >= 4 * Rip.VERTICAL_RUNS_GAP and Rip._pillow_column_runs():
            scale = (box[3] - box[1]) / h
            support = 3.0 * max(scale, 1.0)        # Lanczos: a = 3
            y0 = max(0, math.floor(box[1] - support) - 2)
            y1 = min(im.height, math.ceil(box[3] + support) + 2)
            if y1 > y0:
                with im.crop((0, y0, width, y1)) as rows:
                    used = _used_columns(rows)
                runs = _column_runs(used, Rip.VERTICAL_RUNS_GAP)
                if sum(x1 - x0 for x0, x1 in runs) <= Rip.VERTICAL_RUNS_MAX_OCCUPANCY * width:
                    vertical = Image.new("RGBa", (width, h))
                    for x0, x1 in runs:
                        with im.resize((x1 - x0, h), Image.LANCZOS, box=(x0, box[1], x1, box[3])) as part:
                            vertical.paste(part, (x0, 0))
                    return vertical
        return im.resize((width, h), Image.LANCZOS, box=box)

    @staticmethod
    @lru_cache(maxsize=1)
    def _pillow_column_runs():
        """A vertical por trechos de colunas reproduz a da largura inteira?

        Prova com conteúdo aleatório e colunas vazias (ampliação e redução na
        vertical): um Pillow cuja horizontal de escala 1 não seja identidade, ou
        cujo box mude a vertical, falha aqui e fica no resize inteiro.
        """
        rng = np.random.default_rng(5)
        pixels = rng.integers(0, 256, (97, 300, 4), dtype=np.uint8)
        pixels[:, :41] = 0
        pixels[:, 130:205] = 0
        with Image.fromarray(pixels, "RGBA") as rgba, rgba.convert("RGBa") as source:
            for box, h in (((0, 10.37, 300, 31.91), 77), ((0, 3.2, 300, 90.6), 23)):
                runs = [(41, 130), (205, 300)]
                with source.resize((300, h), Image.LANCZOS, box=box) as whole, \
                        Image.new("RGBa", (300, h)) as split:
                    for x0, x1 in runs:
                        with source.resize((x1 - x0, h), Image.LANCZOS, box=(x0, box[1], x1, box[3])) as part:
                            split.paste(part, (x0, 0))
                    if whole.tobytes() != split.tobytes():
                        return False
        return True

    # ---------- cor ----------
    @staticmethod
    def _strip_rgb(strip):
        rgb = strip.convert("RGB")
        # A extracao anterior via fromarray entregava RGB sem metadados.
        rgb.info.clear()
        return rgb

    _builtin_strip_rgb = _strip_rgb

    @staticmethod
    def _strip_alpha(strip):
        # Leia somente A; os canais RGB seguem diretamente para o Pillow.
        # Em RGBa (pré-multiplicado) o alfa é a banda "a": o mesmo alfa do RGBA.
        with strip.getchannel("a" if strip.mode == "RGBa" else "A") as alpha:
            return _image_array(alpha)

    def _to_cmyk(self, rgb: Image.Image) -> np.ndarray:
        if self.transform is not None:
            c = ImageCms.applyTransform(rgb, self.transform)
        else:
            c = rgb.convert("CMYK")
            if self._generic_black:
                c = Image.fromarray(_split_black(np.asarray(c)), "CMYK")
        if c.width * c.height >= 512 * 1024:
            # Converta os bytes e divida em uma unica saida float32 privada.
            a = np.divide(np.asarray(c), np.float32(255), dtype=np.float32)
        else:
            # Em regioes pequenas o custo fixo da conversao direta pode dominar.
            a = np.asarray(c, dtype=np.float32) / 255.0
        lim = [self.s.ink_limit.get(k, 100) / 100.0 for k in "CMYK"]
        if self.transform is None and all(value == 1.0 for value in lim):
            return a
        a *= np.asarray(lim, dtype=np.float32)
        return np.clip(a, 0, 1, out=a)

    _builtin_to_cmyk = _to_cmyk

    @staticmethod
    @lru_cache(maxsize=16)
    def _opaque_cutoffs(ratio, limits, curve=None):
        values = np.arange(256, dtype=np.float32)[:, None] / 255.0
        values = values * np.asarray(limits, dtype=np.float32)
        np.clip(values, 0, 1, out=values)
        if curve is not None:
            for channel, name in enumerate("CMYK"):
                values[:, channel] = ink_curves.apply_values(curve, values[:, channel], name)
        return Rip._cutoffs_from_volumes(values, ratio)

    @staticmethod
    def _cutoffs_from_volumes(values, ratio):
        """Volumes float32 (n, 4) -> contagens (4, n) de limiares abaixo de cada volume."""
        def cutoff(probability):
            count = np.ceil(probability.astype(np.float64) * 65536 - .5)
            return np.clip(count, 0, 65536).T.astype(np.uint32, order="C")
        small = cutoff(values / ratio)
        large = cutoff((values - ratio) / (1.0 - ratio))
        small.setflags(write=False)
        large.setflags(write=False)
        return small, large

    @staticmethod
    @lru_cache(maxsize=16)
    def _alpha_cutoffs(ratio, limits, curve=None):
        """Como _opaque_cutoffs, para arte com transparência: índice alfa·256 + CMYK.

        Repete exatamente as operações float32 do caminho direto: CMYK/255,
        limite de tinta, CMYK·(alfa/255) e então a curva (alfa antes da curva).
        """
        values = np.arange(256, dtype=np.float32)[:, None] / 255.0
        values = values * np.asarray(limits, dtype=np.float32)
        np.clip(values, 0, 1, out=values)
        alpha = np.arange(256, dtype=np.float32) / 255.0
        volumes = (values[None, :, :] * alpha[:, None, None]).reshape(65536, 4)
        if curve is not None:
            for channel, name in enumerate("CMYK"):
                volumes[:, channel] = ink_curves.apply_values(curve, volumes[:, channel], name)
        return Rip._cutoffs_from_volumes(volumes, ratio)

    def _threshold_ranks(self, height, width, y0):
        ranks = self._opaque_ranks
        if ranks is None:
            if (self.noise.dtype not in (np.float32, np.float64)
                    or not np.isfinite(self.noise).all()
                    or self.noise.min() < .5 / 65536
                    or self.noise.max() > 65535.5 / 65536):
                self._opaque_ranks = False
                return None
            encoded = np.rint(self.noise * 65536 - .5)
            if (not np.isfinite(encoded).all() or encoded.min() < 0 or encoded.max() > 65535
                    or not np.array_equal((encoded + .5) / 65536, self.noise)):
                self._opaque_ranks = False
                return None
            ranks = encoded.astype(np.uint16)
            ranks.setflags(write=False)
            self._opaque_ranks = ranks
        if ranks is False:
            return None
        ny, nx = ranks.shape
        phase = y0 % ny
        ry, rx = (height + phase + ny - 1) // ny, (width + nx - 1) // nx
        tiled = np.broadcast_to(ranks[None, :, None, :], (ry, ny, rx, nx)).reshape(ry * ny, rx * nx)
        return tiled[phase:phase + height, :width]

    # Abaixo desta fração da largura com arte, a cor vai só nos blocos com alfa.
    COLOR_RUNS_MAX_OCCUPANCY = 0.6

    def _sparse_color_levels(self, rgb, ranks, alpha):
        """_opaque_color_levels só nos blocos de colunas com alfa > 0.

        Cor, tabela e tela são por pixel, e alfa 0 dá nível 0. A tela é
        periódica na horizontal (período = largura da grade de limiares): blocos
        alinhados a esse período, colados lado a lado, caem na mesma fase.
        Assim a cor de um gang sheet (logos sobre fundo transparente) é
        calculada só onde há arte. As colunas vazias recebem zero. Mesmos níveis.
        """
        out = getattr(ranks, "out", None)
        base = self._opaque_ranks
        width = alpha.shape[1]
        if (out is None or not isinstance(base, np.ndarray) or alpha.dtype != np.uint8
                or self._drop_levels is not Rip._drop_levels):
            return self._opaque_color_levels(rgb, ranks, alpha)
        period = base.shape[1]
        blocks = (width + period - 1) // period
        if blocks < 3:
            return self._opaque_color_levels(rgb, ranks, alpha)
        used = np.zeros(blocks * period, np.bool_)
        np.any(alpha, axis=0, out=used[:width])
        runs = [(x0 * period, min(width, x1 * period))
                for x0, x1 in _column_runs(used.reshape(blocks, period).any(axis=1), 0)]
        compact = sum(x1 - x0 for x0, x1 in runs)
        if compact > self.COLOR_RUNS_MAX_OCCUPANCY * width:
            return self._opaque_color_levels(rgb, ranks, alpha)
        for plane in out:
            plane[...] = 0
        if not runs:
            return list(out)
        height = alpha.shape[0]
        compact_alpha = np.empty((height, compact), np.uint8)
        compact_out = [np.empty((height, compact), np.uint8) for _ in out]
        with Image.new(rgb.mode, (compact, height)) as compact_rgb:
            cx = 0
            for x0, x1 in runs:
                with rgb.crop((x0, 0, x1, height)) as part:
                    compact_rgb.paste(part, (cx, 0))
                compact_alpha[:, cx:cx + x1 - x0] = alpha[:, x0:x1]
                cx += x1 - x0
            compact_ranks = _Screens(ranks)
            compact_ranks.rows, compact_ranks.out = ranks.rows, compact_out
            levels = self._opaque_color_levels(compact_rgb, compact_ranks, compact_alpha)
        for plane, level in zip(out, levels):
            cx = 0
            for x0, x1 in runs:
                plane[:, x0:x1] = level[:, cx:cx + x1 - x0]
                cx += x1 - x0
        return list(out)

    # Arte opaca: a cor vai em blocos de linhas (CMYK e telas no cache).
    OPAQUE_COLOR_CHUNK_ROWS = 32

    def _opaque_color_levels(self, rgb, ranks, alpha=None):
        rows = getattr(ranks, "rows", None)
        out = getattr(ranks, "out", None)
        chunk = self.OPAQUE_COLOR_CHUNK_ROWS
        if alpha is None and rows is not None and out is not None and rgb.height >= 2 * chunk:
            # Cor, tabela e tela são por pixel (a tela pela linha absoluta): blocos
            # de linhas, com a fase de cada tela deslocada, dão os mesmos níveis.
            # O CMYK da tira inteira (4 bytes por ponto) não sai mais do cache.
            for r0 in range(0, rgb.height, chunk):
                r1 = min(rgb.height, r0 + chunk)
                part_ranks = _Screens(None if screen is None else screen[r0:r1] for screen in ranks)
                part_ranks.rows = [(start + r0, inverted) for start, inverted in rows]
                part_ranks.out = [plane[r0:r1] for plane in out]
                with rgb.crop((0, r0, rgb.width, r1)) as part:
                    self._opaque_color_rows(part, part_ranks, None)
            return list(out)
        return self._opaque_color_rows(rgb, ranks, alpha)

    def _opaque_color_rows(self, rgb, ranks, alpha=None):
        raw = _image_array(rgb, "CMYK", self.transform)
        if self._generic_black:
            raw = _split_black(raw)
        limits = tuple(self.s.ink_limit.get(key, 100) / 100.0 for key in "CMYK")
        curve = self.s.ink_curve if ink_curves.curve(self.s.ink_curve) is not None else None
        ratio = self.s.small_drop_ratio
        opaque_small, opaque_large = self._opaque_cutoffs(ratio, limits, curve)
        rows = screen_rows = getattr(ranks, "rows", None)
        out = getattr(ranks, "out", None)
        partial = None
        if alpha is not None:
            # Transparência: a tinta depende só do par (alfa, CMYK) de 8 bits.
            # Alfa 255 = tabela opaca e alfa 0 = sem tinta; só a borda (0 < alfa < 255)
            # precisa da tabela (alfa, CMYK).
            # 0 < alfa < 255  <=>  (alfa - 1) mod 256 < 254. Índices planos: o
            # np.nonzero 2-D custa vários ms por tira mesmo com poucas bordas.
            partial = (np.flatnonzero(np.subtract(alpha, 1, dtype=np.uint8) < 254)
                       if rows is not None else None)
            if partial is None or partial.size * 4 > alpha.size:
                rows = None
        edge = None
        if rows is not None and alpha is not None and partial.size:
            flat = partial
            ys, xs = np.divmod(flat, alpha.shape[1])
            tile = None
            if self._opaque_ranks.shape == (256, 256):
                # Índice na tela 256 × 256 em uint16: (y & 255) << 8 | (x & 255). A fase
                # vertical de cada tinta vira uma soma módulo 65536, sem % por pixel.
                tile = np.left_shift(np.bitwise_and(ys, 255).astype(np.uint16), 8)
                np.bitwise_or(tile, np.bitwise_and(xs, 255).astype(np.uint16), out=tile)
            edge = (flat, np.left_shift(alpha.ravel().take(flat), 8, dtype=np.uint16), ys, xs, tile)
        if rows is not None:
            # Canais contíguos; alfa 0 vira valor 0, que nunca passa do inverso (>= 0).
            raw = np.ascontiguousarray(raw.transpose(2, 0, 1))
            if alpha is not None:
                np.copyto(raw, 0, where=(alpha == 0)[None])
        levels = []
        for channel in range(4):
            values = raw[channel] if rows is not None else raw[..., channel]
            # Uma grade para todas as tintas, ou uma por tinta (C, M, Y, K).
            screen = ranks[channel] if isinstance(ranks, (list, tuple)) else ranks
            inverse = None if rows is None else self._inverse_screens(
                (ratio, limits, curve), channel, rows[channel][1], opaque_small[channel], opaque_large[channel])
            if inverse is None:
                if screen is None:
                    # Tela adiada: só a tabela (sem grade inversa) lê o limiar pixel a pixel.
                    start, inverted = screen_rows[channel]
                    screen = self._threshold_ranks(values.shape[0], values.shape[1], start)
                    if inverted:
                        screen = np.uint16(65535) - screen
                if alpha is None:
                    small_lut, large_lut = opaque_small, opaque_large
                else:
                    small_lut, large_lut = self._alpha_cutoffs(ratio, limits, curve)
                    # Alfa 0 dá tinta 0 na tabela, com ou sem o valor zerado acima.
                    values = np.bitwise_or(np.left_shift(alpha, 8, dtype=np.uint16), values, dtype=np.uint16)
                small = small_lut[channel][values] > screen
                large = large_lut[channel][values] > screen
                levels.append(self._levels_into(small, large, None if out is None else out[channel]))
                continue
            # corte[v] > limiar  <=>  v > inverso[limiar] (corte monotônico): compare
            # bytes com a grade inversa, sem buscar na tabela pixel a pixel.
            y0 = rows[channel][0]
            width = values.shape[1]
            small = _greater_tiled(values, self._inverse_band(inverse[0], width), y0)
            large = _greater_tiled(values, self._inverse_band(inverse[1], width), y0)
            level = self._levels_into(small, large, None if out is None else out[channel])
            del small, large
            if edge is not None:
                # Bordas: índices planos (take/put 1-D) e limiar lido direto da tela 256×256.
                flat, edge_alpha, ys, xs, tile = edge
                small_lut, large_lut = self._alpha_cutoffs(ratio, limits, curve)
                index = np.bitwise_or(edge_alpha, values.ravel().take(flat), dtype=np.uint16)
                base = self._opaque_ranks
                ny, nx = base.shape
                if tile is not None:
                    tile_index = np.add(tile, np.uint16((y0 % 256) << 8), dtype=np.uint16)
                else:
                    tile_index = np.add(np.multiply((ys + y0) % ny, nx), xs % nx)
                threshold = base.ravel().take(tile_index)
                if rows[channel][1]:
                    threshold = np.uint16(65535) - threshold
                level.ravel()[flat] = self._drop_levels(small_lut[channel].take(index) > threshold,
                                                        large_lut[channel].take(index) > threshold)
            levels.append(level)
        return levels

    def _inverse_band(self, grid, width):
        """Grade inversa 256 × width (ladrilhada na horizontal), reaproveitada no trabalho."""
        # Uma faixa por grade, na maior largura pedida: as larguras menores (blocos
        # compactos da cor e do branco, que mudam a cada tira) são o começo dela,
        # pois o ladrilho é periódico. Sem refazer o np.tile por largura.
        cache = self.__dict__.setdefault("_inverse_bands", {})
        key = id(grid)
        band = cache.get(key)
        if band is None or band[0] is not grid or band[1].shape[1] < width:
            reps = (width + grid.shape[1] - 1) // grid.shape[1]
            tiled = np.ascontiguousarray(np.tile(grid, (1, reps))[:, :width])
            tiled.setflags(write=False)
            if len(cache) > 32:
                cache.clear()
            band = cache[key] = (grid, tiled)
        return band[1] if band[1].shape[1] == width else band[1][:, :width]

    def _inverse_screens(self, key, channel, inverted, small_cut, large_cut):
        """Grades 256×256 uint8: maior valor de 8 bits cujo corte não passa do limiar.

        Só vale com cortes monotônicos e corte[0] = 0 (sem tinta no 0); senão, None.
        """
        base = self._opaque_ranks
        if not isinstance(base, np.ndarray):
            return None
        cache = self.__dict__.setdefault("_inverse_cache", {})
        full = (key, channel, inverted, id(base))
        cached = cache.get(full, cache)
        if cached is not cache:
            return cached
        result = None
        if (small_cut[0] == 0 and large_cut[0] == 0
                and np.all(np.diff(small_cut.astype(np.int64)) >= 0)
                and np.all(np.diff(large_cut.astype(np.int64)) >= 0)):
            tile = (np.uint16(65535) - base) if inverted else base
            result = tuple((np.searchsorted(cut, tile, side="right") - 1).astype(np.uint8)
                           for cut in (small_cut, large_cut))
            for grid in result:
                grid.setflags(write=False)
        if len(cache) > 64:
            cache.clear()
        cache[full] = result
        return result

    def _thresholds(self, height, width, y0):
        noise = self.noise
        ny, nx = noise.shape
        phase = y0 % ny
        ry, rx = (height + phase + ny - 1) // ny, (width + nx - 1) // nx
        if (ry * rx > 1 and noise is self._opaque_noise and not noise.flags.writeable
                and noise.dtype == np.float64
                and getattr(self._thresholds, "__func__", None) is Rip._builtin_thresholds
                and getattr(self._halftone, "__func__", None) is Rip._builtin_halftone
                and getattr(self._white_levels, "__func__", None) is Rip._builtin_white_levels):
            compact = self._threshold_noise32
            if compact is None:
                # Os limiares nativos (k + 0.5)/65536 cabem exatamente em float32.
                # Preserve o ruido original e aceite a copia so sem arredondamento.
                compact = False
                if np.isfinite(noise).all() and noise.min() >= 0 and noise.max() <= 1:
                    candidate = noise.astype(np.float32)
                    if np.array_equal(candidate, noise):
                        candidate.setflags(write=False)
                        compact = candidate
                self._threshold_noise32 = compact
            if compact is not False:
                noise = compact
            # Tiras com a mesma fase/altura/largura usam a mesma grade: reaproveite
            # uma cópia somente leitura em vez de recriá-la a cada tira.
            key = (phase, height, width, noise.dtype.str)
            cache = self._threshold_cache
            with self._threshold_lock:
                cached = cache.get(key)
            if cached is not None:
                return cached
            tiled = np.broadcast_to(noise[None, :, None, :], (ry, ny, rx, nx)).reshape(ry * ny, rx * nx)
            # Cópia própria: uma view contígua manteria vivo o buffer de ry·256 linhas
            # e o limite do cache contaria menos memória do que a retida.
            grid = tiled[phase:phase + height, :width].copy()
            grid.setflags(write=False)
            if grid.nbytes <= THRESHOLD_CACHE_BYTES:
                with self._threshold_lock:
                    while cache and (len(cache) >= THRESHOLD_CACHE_ENTRIES
                                     or sum(item.nbytes for item in cache.values()) + grid.nbytes > THRESHOLD_CACHE_BYTES):
                        cache.pop(next(iter(cache)))
                    cache[key] = grid
            return grid
        tiled = np.broadcast_to(noise[None, :, None, :], (ry, ny, rx, nx)).reshape(ry * ny, rx * nx)
        return tiled[phase:phase + height, :width]

    _builtin_thresholds = _thresholds

    def _levels_into(self, small, large, out):
        """_drop_levels escrito em `out`; respeita um _drop_levels substituído (2 argumentos)."""
        if out is None:
            return self._drop_levels(small, large)
        if self._drop_levels is Rip._drop_levels:
            return Rip._drop_levels(small, large, out)
        out[...] = self._drop_levels(small, large)
        return out

    @staticmethod
    def _drop_levels(small, large, out=None):
        # Mapas booleanos de mesma forma; saida privada com niveis 0, 1 ou 3.
        small, large = np.asarray(small), np.asarray(large)
        levels = np.empty_like(large, dtype=np.uint8) if out is None else out
        np.multiply(large, np.uint8(3), out=levels)
        np.maximum(levels, small, out=levels)
        return levels

    def _halftone(self, v: np.ndarray, y0: int, thresholds=None) -> np.ndarray:
        """v = volume de tinta (0..1, 1 = tudo gota grande) -> niveis {0,1,3}.
        Modelo medido nos .PRT reais (nivel 2 nunca usado): a gota pequena tem r~0,40 do volume da grande.
        v<=r : so gotas pequenas, cobertura v/r.  v>r : cobertura 100%, grandes na fracao (v-r)/(1-r).
        Conferido: branco 50% -> 16,7% de gotas grandes (real: 16,5%); 100% -> tudo nivel 3."""
        r = self.s.small_drop_ratio
        t = self._thresholds(*v.shape, y0) if thresholds is None else thresholds
        # Os canais CMYK chegam intercalados (passo 4); contíguos, as operações
        # abaixo leem a memória em sequência. Mesmas operações float, mesmos bits.
        v = np.ascontiguousarray(v)
        scaled = np.divide(v, r)
        small = np.greater(scaled, t)
        np.subtract(v, r, out=scaled)
        np.divide(scaled, 1.0 - r, out=scaled)
        large = np.greater(scaled, t)
        del scaled
        return self._drop_levels(small, large)

    _builtin_halftone = _halftone

    # ---------- branco ----------
    def _binary_white_pattern(self):
        """Níveis do branco de densidade uniforme numa célula da tela (ny × nx).

        Com o volume constante, o nível de cada ponto só depende do limiar da
        sua célula do ruído: a tira é este ladrilho (na fase da linha) vezes a
        máscara. Mesmas contas float32 de _binary_white_levels.
        """
        noise = self.noise
        key = (float(self.s.white_density), self.s.small_drop_ratio, id(noise))
        cached = self.__dict__.get("_binary_white_cache")
        if cached is not None and cached[0] == key and cached[1] is noise:
            return cached[2]
        ny, nx = noise.shape
        volume = np.asarray([self.s.white_density], dtype=np.float32)
        r = self.s.small_drop_ratio
        # Duas células na largura: o mesmo caminho (e dtype) das grades das tiras.
        thresholds = self._thresholds(ny, 2 * nx, 0)[:, :nx]
        small = (volume / r) > thresholds
        large = ((volume - r) / (1.0 - r)) > thresholds
        pattern = Rip._drop_levels(small, large)
        pattern.setflags(write=False)
        self._binary_white_cache = (key, noise, pattern)
        return pattern

    def _binary_white_levels(self, mask, y0):
        if self._drop_levels is Rip._drop_levels:
            band = self._inverse_band(self._binary_white_pattern(), mask.shape[1])
            out = np.empty(mask.shape, np.uint8)
            ny = band.shape[0]
            row, height, phase = 0, mask.shape[0], y0 % ny
            while row < height:
                count = min(ny - phase, height - row)
                # Fora da máscara o nível é 0 (nível × False).
                np.multiply(band[phase:phase + count], mask[row:row + count], out=out[row:row + count])
                row += count
                phase = 0
            return out
        # Calcule as mesmas probabilidades float32 uma vez para a densidade
        # uniforme. Arrays de tamanho 1 preservam a promocao de dtype do NumPy.
        volume = np.asarray([self.s.white_density], dtype=np.float32)
        r = self.s.small_drop_ratio
        thresholds = self._thresholds(*mask.shape, y0)
        small = (volume / r) > thresholds
        large = ((volume - r) / (1.0 - r)) > thresholds
        levels = self._drop_levels(small, large)
        # O ruído nativo é positivo: volume zero sempre produz nivel zero.
        levels[~mask] = 0
        return levels

    def _white_levels(self, alpha: np.ndarray, y0: int = 0, thresholds=None) -> np.ndarray:
        return self._white_levels_rows(alpha, y0, thresholds, 0, alpha.shape[0])

    def _white_levels_rows(self, alpha, y0, thresholds, k0, k1):
        """Morfologia em todas as linhas; meio-tom só nas linhas [k0, k1).

        As linhas fora de [k0, k1) são halo: servem à morfologia e voltam zeradas.
        """
        s = self.s
        if s.white_density == 0 or not alpha.any():
            return np.zeros(alpha.shape, dtype=np.uint8)
        if (alpha.dtype == np.bool_ and s.white_alpha_threshold > 0 and k1 > k0
                and self._binary_white_native(thresholds) and self._drop_levels is Rip._drop_levels
                and alpha.all()):
            # Tira toda coberta (arte opaca): fechar a máscara cheia a preserva e o
            # recuo só vem das bordas externas, um produto (linhas × colunas). O
            # branco é o ladrilho da tela vezes as colunas mantidas; linhas recuadas
            # e o halo ficam zero. Mesmos níveis, sem máscara nem morfologia na tira.
            rows_kept, columns_kept = morph.close_and_erode_full(
                alpha.shape, s.white_fill_holes_mm, s.white_choke_mm, s.dpi_x, s.dpi_y)
            levels = np.zeros(alpha.shape, dtype=np.uint8)
            band = self._inverse_band(self._binary_white_pattern(), alpha.shape[1])
            ny = band.shape[0]
            row, phase = k0, (y0 + k0) % ny
            while row < k1:
                count = min(ny - phase, k1 - row)
                np.multiply(band[phase:phase + count], columns_kept, out=levels[row:row + count])
                row += count
                phase = 0
            levels[k0:k1][~rows_kept[k0:k1]] = 0
            return levels
        # fecha furos de meio-tom / areas claras: cobertura = alpha >= limiar
        original_mask = alpha >= s.white_alpha_threshold
        # Fechamento + recuo em bits, sem desempacotar entre as etapas (mesmo resultado).
        mask = morph.close_and_erode(original_mask, s.white_fill_holes_mm, s.white_choke_mm, s.dpi_x, s.dpi_y)
        if (k0, k1) != (0, alpha.shape[0]):
            levels = np.zeros(alpha.shape, dtype=np.uint8)
            core = self._white_core_levels(alpha[k0:k1], original_mask[k0:k1], mask[k0:k1], y0 + k0,
                                           None if thresholds is None else thresholds[k0:k1])
            levels[k0:k1] = core
            return levels
        return self._white_core_levels(alpha, original_mask, mask, y0, thresholds)

    def _white_inverse(self):
        """Grades inversas (gota pequena, grande) do branco sobre o alfa efetivo de 8 bits.

        Volume do branco = (e/255)·densidade, com as mesmas operações float32 de
        _white_core_levels e _halftone; e = alfa, 255 em furo preenchido, 0 fora da
        máscara. None quando a tela não é a nativa ou o volume não é monotônico.
        """
        s = self.s
        noise = self.noise
        if (noise is not getattr(self, "_opaque_noise", None) or noise.flags.writeable
                or getattr(self._halftone, "__func__", None) is not Rip._builtin_halftone
                or getattr(self._thresholds, "__func__", None) is not Rip._builtin_thresholds
                or type(s.small_drop_ratio) is not float or not .05 <= s.small_drop_ratio <= .95):
            return None
        key = (float(s.white_density), s.small_drop_ratio, id(noise))
        cache = self.__dict__.setdefault("_white_inverse_cache", {})
        cached = cache.get(key, cache)
        if cached is not cache:
            return cached
        result = None
        if noise.dtype in (np.float32, np.float64) and np.isfinite(noise).all() and noise.min() > 0:
            r = s.small_drop_ratio
            volume = np.multiply(np.arange(256, dtype=np.float32) / 255.0, np.float32(s.white_density))
            small = np.divide(volume, r)
            large = np.subtract(volume, r)
            np.divide(large, 1.0 - r, out=large)
            if np.all(np.diff(small) >= 0) and np.all(np.diff(large) >= 0) and small[0] == 0:
                result = tuple((np.searchsorted(values, noise, side="right") - 1).astype(np.uint8)
                               for values in (small, large))
                for grid in result:
                    grid.setflags(write=False)
        if len(cache) > 16:
            cache.clear()
        cache[key] = result
        return result

    def _white_levels_u8(self, alpha, y0, k0, k1):
        """Como _white_levels_rows com alfa uint8 (bordas como o FlexiPrint), sem float32."""
        s = self.s
        if s.white_density == 0 or not alpha.any():
            return np.zeros(alpha.shape, dtype=np.uint8)
        keep = (np.arange(256, dtype=np.float32) / 255.0) >= s.white_alpha_threshold
        # keep é monotônico (alfa >= limiar): um limite em bytes substitui a tabela.
        first = int(np.argmax(keep)) if keep.any() else 256
        original_mask = (alpha >= first) if first < 256 else np.zeros(alpha.shape, np.bool_)
        # Fechamento + recuo em bits, sem desempacotar entre as etapas (mesmo resultado).
        mask = morph.close_and_erode(original_mask, s.white_fill_holes_mm, s.white_choke_mm, s.dpi_x, s.dpi_y)
        levels = np.zeros(alpha.shape, dtype=np.uint8)
        if k1 <= k0:
            return levels
        core_mask = mask[k0:k1]
        small_grid, large_grid = self._white_inverse()
        width = alpha.shape[1]
        period = small_grid.shape[1]
        blocks = (width + period - 1) // period
        if (blocks >= 3 and large_grid.shape[1] == period
                and self._drop_levels is Rip._drop_levels):
            # Fora da máscara o nível é 0 (0 nunca passa da grade inversa): só os
            # blocos do período da tela com máscara, colados na mesma fase.
            used = np.zeros(blocks * period, np.bool_)
            np.any(core_mask, axis=0, out=used[:width])
            runs = [(x0 * period, min(width, x1 * period))
                    for x0, x1 in _column_runs(used.reshape(blocks, period).any(axis=1), 0)]
            compact = sum(x1 - x0 for x0, x1 in runs)
            if compact <= self.COLOR_RUNS_MAX_OCCUPANCY * width:
                if not runs:
                    return levels
                part_mask = np.concatenate([core_mask[:, x0:x1] for x0, x1 in runs], axis=1)
                effective = np.concatenate([np.where(original_mask[k0:k1, x0:x1], alpha[k0:k1, x0:x1],
                                                     np.uint8(255)) for x0, x1 in runs], axis=1)
                effective[~part_mask] = 0
                small = _greater_tiled(effective, self._inverse_band(small_grid, compact), y0 + k0)
                large = _greater_tiled(effective, self._inverse_band(large_grid, compact), y0 + k0)
                part = Rip._drop_levels(small, large)
                cx = 0
                for x0, x1 in runs:
                    levels[k0:k1, x0:x1] = part[:, cx:cx + x1 - x0]
                    cx += x1 - x0
                return levels
        effective = np.where(original_mask[k0:k1], alpha[k0:k1], np.uint8(255))   # furo preenchido = cheio
        effective[~core_mask] = 0
        small = _greater_tiled(effective, self._inverse_band(small_grid, width), y0 + k0)
        large = _greater_tiled(effective, self._inverse_band(large_grid, width), y0 + k0)
        levels[k0:k1] = self._drop_levels(small, large)
        return levels

    def _binary_white_native(self, thresholds):
        """O branco binário pode usar a tela nativa (ladrilho de níveis)?"""
        return (thresholds is None and self.noise is self._opaque_noise and not self.noise.flags.writeable
                and getattr(self._halftone, "__func__", None) is Rip._builtin_halftone
                and getattr(self._thresholds, "__func__", None) is Rip._builtin_thresholds)

    def _white_core_levels(self, a, original_mask, mask, y0, thresholds):
        s = self.s
        # niveis: borda (alpha parcial) = 1, miolo = 3
        # densidade 100% = tudo gota grande (3); abaixo disso: gotas pequenas + grandes esparsas
        if a.dtype == np.bool_ and s.white_alpha_threshold > 0:
            # Alfa binario: todo pixel preservado/preenchido usa a mesma densidade.
            if self._binary_white_native(thresholds):
                return self._binary_white_levels(mask, y0)
            dens = np.where(mask, np.float32(s.white_density), np.float32(0))
        elif a.dtype == np.float32 and not s.legacy_edges:
            # Como o FlexiPrint: branco proporcional ao alfa (50% opaco = 50% do branco).
            density = np.float32(s.white_density)
            dens = np.multiply(a, density)
            np.copyto(dens, density, where=mask & ~original_mask)
            np.copyto(dens, np.float32(0), where=~mask)
        elif a.dtype == np.float32:
            # Mesma aritmética float32 de np.where(a >= 0.9, d, 0.5 * (a / 0.9) * d),
            # feita no lugar: um buffer em vez de seis temporários do tamanho da tira.
            density = np.float32(s.white_density)
            dens = np.divide(a, 0.9)
            np.multiply(0.5, dens, out=dens)
            np.multiply(dens, s.white_density, out=dens)
            np.copyto(dens, density, where=a >= 0.9)
            # Pixels transparentes adicionados pelo fechamento sao furos preenchidos:
            # sem esta atribuicao, a mascara fechava, mas a densidade continuava zero.
            np.copyto(dens, density, where=mask & ~original_mask)
            np.copyto(dens, np.float32(0), where=~mask)
        elif not s.legacy_edges:
            dens = (np.asarray(a, dtype=np.float32) * np.float32(s.white_density)).astype(np.float32)
            dens[mask & ~original_mask] = s.white_density
            dens = np.where(mask, dens, np.float32(0))
        else:
            dens = np.where(a >= 0.9, s.white_density, 0.5 * (a / 0.9) * s.white_density).astype(np.float32)
            dens[mask & ~original_mask] = s.white_density
            dens = np.where(mask, dens, 0.0)
        return self._halftone(dens, y0, thresholds)

    _builtin_white_levels = _white_levels

    # ---------- etiqueta ----------
    def _make_labels(self, name, w_cm, h_cm, n_dots, top, art_rows, bot):
        s = self.s
        text = f"{name} {w_cm:.3f} x {h_cm:.3f} cm".replace(f"{w_cm:.3f}", f"{w_cm:.3f}".replace(".", ",")).replace(f"{h_cm:.3f}", f"{h_cm:.3f}".replace(".", ","))
        operator = getattr(self, "label_operator", "")
        if operator:
            text = f"{text} - {operator}"      # conta logada no AutoRIP
        customer = getattr(self, "label_customer", "")
        if customer:
            text = f"{customer} - {text}"      # na frente: é o que se procura na bancada, com o filme já cortado
        try: font = ImageFont.load_default(size=28)
        except TypeError: font = ImageFont.load_default()
        probe = ImageDraw.Draw(Image.new("L", (1, 1)))
        box = probe.textbbox((0, 0), text, font=font)
        bw, bh = box[2] - box[0], box[3] - box[1]
        tmp = Image.new("L", (max(1, bw), max(1, bh)), 0)
        ImageDraw.Draw(tmp).text((-box[0], -box[1]), text, fill=255, font=font)
        h_rows = min(int(0.30 / 2.54 * s.dpi_y), top - 8, bot - 8)               # texto com 3 mm de altura
        if h_rows < 20: return []
        w_dots = int(h_rows / s.dpi_y * 2.54 * (bw / bh) / 2.54 * s.dpi_x)
        if w_dots > n_dots: w_dots = n_dots; 
        lab = np.asarray(tmp.resize((max(1, w_dots), h_rows), Image.LANCZOS)) > 110
        if s.mirror: lab = lab[:, ::-1]
        x0 = (n_dots - lab.shape[1]) // 2
        return [((top - h_rows) // 2, x0, lab), (top + art_rows + (bot - h_rows) // 2, x0, lab)]

    # ---------- job ----------
    def process(self, png_path: str, out_path: str, width_cm: float = None, progress=None, before_publish=None, control=None, source_ready=None):
        s = self.s
        if self.icc_error:
            raise RuntimeError(self.icc_error)
        source_path = os.path.realpath(png_path)
        out_path = os.path.realpath(out_path)
        same_source = source_path == out_path
        if not same_source:
            try:
                same_source = os.path.samefile(source_path, out_path)
            except (FileNotFoundError, OSError):
                # O destino normalmente ainda não existe. A comparação acima
                # cobre hard links quando ele já foi criado.
                same_source = False
        if same_source:
            raise ValueError("A origem e a saída do RIP precisam ser arquivos diferentes.")
        out_dir = os.path.dirname(out_path)
        os.makedirs(out_dir, exist_ok=True)
        loader = self._load_source
        load_options = {"source_ready": source_ready} if source_ready is not None else {}
        if getattr(loader, "__func__", None) is Rip._builtin_load_source:
            load_options["native_opaque"] = True
        im, has_alpha, source_dpi_x, source_dpi_y = loader(png_path, **load_options)
        source_dpi_assumed = bool(getattr(im, "info", {}).get(SOURCE_DPI_ASSUMED))
        opaque = not has_alpha or getattr(im, "mode", "") == "RGB"   # sem nada transparente: o fundo também imprime
        try:
            rotated = False
            if (s.auto_rotate and isinstance(im, Image.Image) and im.width > 0 and im.height > 0
                    and not im.info.get(SHEET_KEY)):
                natural_cm = width_cm if width_cm is not None else im.width / source_dpi_x * 2.54
                ratio = (im.height / source_dpi_y) / (im.width / source_dpi_x)
                if needs_rotation(natural_cm, natural_cm * ratio, s.max_print_width_cm):
                    turned = im.transpose(Image.Transpose.ROTATE_270)   # 90° horário
                    im.close()
                    im = turned
                    source_dpi_x, source_dpi_y = source_dpi_y, source_dpi_x
                    if width_cm is not None:
                        width_cm = natural_cm * ratio   # mesma arte física, agora deitada
                    rotated = True
            w_cm = width_cm if width_cm is not None else (im.width / source_dpi_x * 2.54)
            if not np.isfinite(w_cm) or w_cm <= 0:
                raise ValueError("A largura de impressão precisa ser um número positivo.")
            n_dots = int(round(w_cm / 2.54 * s.dpi_x))
            physical_ratio = (im.height / source_dpi_y) / (im.width / source_dpi_x)
            art_rows = int(round(physical_ratio * w_cm / 2.54 * s.dpi_y))
            if n_dots <= 0 or art_rows <= 0:
                raise ValueError("A largura ou a resolução escolhida gera uma arte sem pixels de saída; aumente as medidas.")
            print_dpi = round(im.width * 2.54 / w_cm, 1)     # resolução da arte no tamanho impresso
            top = int(round(s.margin_top_in * s.dpi_y)); bot = int(round(s.margin_bottom_in * s.dpi_y))
            n_rows = top + art_rows + bot
            if n_rows <= 0 or n_rows >= 2**32 or n_dots >= 2**32:
                raise ValueError("As dimensões de saída excedem o limite representável pelo formato PRT.")
            labels = self._make_labels(os.path.basename(png_path), w_cm, art_rows / s.dpi_y * 2.54, n_dots, top, art_rows, bot) if s.label_enabled else []
            estimated_bytes = HEADER_SIZE + n_rows * 12 * plane_bytes_for(n_dots)
            temp_dir = os.path.realpath(s.temp_folder) if getattr(s, "temp_folder", "") else out_dir
            os.makedirs(temp_dir, exist_ok=True)
            cross_volume = temp_dir != out_dir and not _same_volume(temp_dir, out_dir)
            # Em outro disco, o PRT ocupa espaço na pasta temporária e depois na saída.
            for folder, label in ((temp_dir, "na pasta temporária"), (out_dir, "na pasta de saída"))[:2 if cross_volume else 1]:
                free_bytes = shutil.disk_usage(folder).free
                if estimated_bytes + MIN_FREE_DISK_BYTES > free_bytes:
                    where = f" {label}" if cross_volume else ""
                    raise NotEnoughSpace(f"Espaço insuficiente{where}: o PRT deve ocupar cerca de {estimated_bytes / 1024**3:.2f} GB, além de 128 MB de reserva.".replace(".", ",", 1), estimated_bytes + MIN_FREE_DISK_BYTES)
            fill_rows = int(np.ceil(s.white_fill_holes_mm / 25.4 * s.dpi_y)) if s.white_enabled else 0
            choke_rows = int(np.ceil(s.white_choke_mm / 25.4 * s.dpi_y)) if s.white_enabled else 0
            halo = 2 * fill_rows + choke_rows + 2
            fast = s.experimental_fast_rip and self._builtin_color_path()
            plan = None
            if fast:
                try:
                    plan = _render_plan(n_dots, n_rows, halo, FAST_GEOMETRY_BUDGET_BYTES)
                except ValueError:
                    plan = None   # pouca RAM para tiras altas: geometria padrão
            workers, strip_rows = plan or _render_plan(n_dots, n_rows, halo)
            if fast:
                im = self._cmyk_source(im)
            else:
                im = self._prepare_resampling(im, n_dots, art_rows)
            fd, tmp_path = tempfile.mkstemp(prefix=f".{os.path.basename(out_path)}.", suffix=".part", dir=temp_dir)
            os.close(fd)
            wr = None
            try:
                wants_digest = getattr(before_publish, "requires_output_sha256", False) is True
                writer_options = {"hash_output": True} if wants_digest else {}
                wr = PrtWriter(tmp_path, s.dpi_x, s.dpi_y, n_rows, n_dots, **writer_options)
                if getattr(self._render, "__func__", None) is Rip._builtin_render:
                    render = self._render_rows
                else:
                    # _render substituído (testes/extensões): mantém a chamada original.
                    custom = self._render
                    render = lambda im_, b0, b1, t, rows, dots, labs, _c0, _c1: custom(im_, b0, b1, t, rows, dots, labs)
                if workers == 1:
                    y = 0
                    while y < n_rows:
                        if control:
                            control()
                        y1 = min(n_rows, y + strip_rows)
                        a0, a1 = max(0, y - halo), min(n_rows, y1 + halo)       # com halo para morfologia
                        planes_full = render(im, a0, a1, top, art_rows, n_dots, labels, y, y1)
                        o = y - a0
                        blk = [p[o:o + (y1 - y)] for p in planes_full]
                        wr.write_block(blk)
                        # Libere a tira anterior antes de alocar a próxima e seus buffers EDT.
                        del blk, planes_full
                        y = y1
                        if progress:
                            progress(y / n_rows)
                        if control:
                            control()
                else:
                    from collections import deque
                    from concurrent.futures import ThreadPoolExecutor
                    ranges = iter(range(0, n_rows, strip_rows))
                    pending = deque()
                    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="autorip-render") as pool:
                        def submit():
                            if control:
                                control()
                            start = next(ranges, None)
                            if start is None:
                                return
                            end = min(n_rows, start + strip_rows)
                            a0, a1 = max(0, start - halo), min(n_rows, end + halo)
                            future = pool.submit(render, im, a0, a1, top, art_rows, n_dots, labels, start, end)
                            pending.append((start, end, a0, future))
                        # Uma tira a mais na fila: enquanto o thread principal grava
                        # o PRT, o worker livre já começa a próxima. O pool continua
                        # com `workers` threads (mesmos temporários de render); só uma
                        # tira já pronta (planos uint8, ~1/16 da reserva) pode esperar a mais.
                        try:
                            for _ in range(workers + 1):
                                submit()
                            while pending:
                                if control:
                                    control()
                                start, end, a0, future = pending.popleft()
                                planes_full = future.result()
                                offset = start - a0
                                block = [plane[offset:offset + end - start] for plane in planes_full]
                                wr.write_block(block)
                                del block, planes_full, future
                                if progress:
                                    progress(end / n_rows)
                                if control:
                                    control()
                                submit()
                        except BaseException:
                            # Uma tira falha ou o job é interrompido: não inicie
                            # faixas que ainda estão na fila do executor.
                            for _, _, _, future in pending:
                                future.cancel()
                            raise
                wr.close()
                result = dict(n_rows=n_rows, n_dots=n_dots, width_cm=w_cm,
                              height_cm=art_rows / s.dpi_y * 2.54, dpi_x=s.dpi_x,
                              dpi_y=s.dpi_y, has_alpha=has_alpha,
                              source_dpi_x=round(float(source_dpi_x), 2),
                              source_dpi_y=round(float(source_dpi_y), 2),
                              source_dpi_assumed=source_dpi_assumed, rotated=rotated,
                              print_dpi=print_dpi, opaque=opaque)
                if before_publish:
                    preview = dict(result)
                    if wants_digest:
                        preview["output_sha256"] = wr.output_sha256
                    before_publish(tmp_path, preview)
                if cross_volume:
                    # Copia para temporário oculto na saída, fsync e rename sem sobrescrita.
                    out_path = move_unique(tmp_path, out_dir, os.path.basename(out_path))
                else:
                    out_path = publish_unique_file(tmp_path, out_path)
                try:
                    patiently(os.remove, tmp_path)
                except OSError:
                    pass
            except BaseException:
                if wr is not None:
                    wr.discard()
                try:
                    patiently(os.remove, tmp_path)
                except OSError:
                    pass
                raise
            result["output_path"] = out_path
            return result
        finally:
            im.close()
            # Grades de limiar valem por trabalho: não retenha RAM entre artes.
            with self._threshold_lock:
                self._threshold_cache.clear()
            # Faixas inversas têm a largura do trabalho (256 linhas × pontos): idem.
            self.__dict__.pop("_inverse_bands", None)

    def _white_layer_planes(self):
        """Planos do PRT que recebem a camada de branco (e, no DTF UV, o verniz).

        No DTF UV o verniz é a mesma camada do branco, no canal ``varnish_plane``:
        o gravador do PRT detecta o plano repetido e só o copia (sem recodificar).
        """
        s = self.s
        if getattr(s, "print_mode", "dtf") == "dtf_uv":
            return [*s.white_planes, s.varnish_plane]
        return s.white_planes

    def _render(self, im, a0, a1, top, art_rows, n_dots, labels):
        return self._render_rows(im, a0, a1, top, art_rows, n_dots, labels, a0, a1)

    _builtin_render = _render

    def _render_rows(self, im, a0, a1, top, art_rows, n_dots, labels, c0, c1):
        """Renderiza [a0, a1); a cor só é calculada nas linhas [c0, c1) usadas.

        O halo (fora de [c0, c1)) serve apenas à morfologia do branco. A
        reamostragem continua cobrindo [a0, a1): a janela do Lanczos define os
        bytes. Fora do núcleo, os planos de cor ficam zerados e são descartados.
        """
        s = self.s
        h = a1 - a0
        zero = np.zeros((h, n_dots), np.uint8)
        planes = [zero] * 12
        r0, r1 = max(a0, top), min(a1, top + art_rows)
        if r1 > r0:
            # Linhas de cor efetivamente gravadas: a interseção com o núcleo.
            k0, k1 = max(r0, c0), min(r1, c1)
            if k1 <= k0:
                k0 = k1 = r0
            strip = self._split_strip(im, n_dots, art_rows, r0 - top, r1 - top, k0 - top, k1 - top)
            split = strip is not None
            if not split:
                strip = self._resample_strip(im, n_dots, art_rows, r0 - top, r1 - top)
            cmyk_source = isinstance(strip, _CmykSource)
            # RGBa -> RGBA só altera a cor (o alfa é o mesmo): converta apenas as
            # linhas de cor, não o halo, que só precisa do alfa.
            premultiplied = not cmyk_source and strip.mode == "RGBa"
            if s.mirror:
                strip = strip.transpose(Image.FLIP_LEFT_RIGHT)
            if cmyk_source:
                opaque = strip.alpha is None
                arr = None if opaque else np.asarray(strip.alpha)
            else:
                opaque = strip.mode == "RGB"
                arr = None if opaque else strip.alpha() if split else self._strip_alpha(strip)
            if opaque or arr.any():
                alpha = None
                color_strip = (strip if (k0, k1) == (r0, r1) and not split
                               else strip.crop((0, k0 - r0, strip.width, k1 - r0)))
                if premultiplied and self._strip_rgb is Rip._builtin_strip_rgb:
                    # RGBa -> RGB direto é idêntico a RGBa -> RGBA -> RGB, em uma conversão.
                    rgb = color_strip.convert("RGB")
                    rgb.info.clear()
                else:
                    if premultiplied:
                        unpremultiplied = color_strip.convert("RGBA")
                        if color_strip is not strip:
                            color_strip.close()
                        color_strip = unpremultiplied
                    rgb = color_strip if opaque or cmyk_source else self._strip_rgb(color_strip)
                lookup = ((opaque or (not s.legacy_edges and arr.dtype == np.uint8))
                          and not cmyk_source and (k1 - k0) * n_dots >= 512 * 1024
                          and type(s.small_drop_ratio) is float and .05 <= s.small_drop_ratio <= .95
                          and self.noise is getattr(self, "_opaque_noise", None) and not self.noise.flags.writeable
                          and getattr(self._to_cmyk, "__func__", None) is Rip._builtin_to_cmyk
                          and getattr(self._halftone, "__func__", None) is Rip._builtin_halftone
                          and getattr(self._thresholds, "__func__", None) is Rip._builtin_thresholds)
                span = CHANNEL_SCREEN_SPAN if s.channel_screens else 0
                # Só valida a tela aqui; o caminho por tabela monta cada tela se precisar.
                lookup = lookup and self._threshold_ranks(1, 1, 0) is not None
                # Branco pelo alfa de 8 bits (grade inversa): sem alfa float32 da tira.
                white_u8 = (not opaque and s.white_enabled and not s.legacy_edges and arr.dtype == np.uint8
                            and getattr(self._white_levels, "__func__", None) is Rip._builtin_white_levels
                            and self._white_inverse() is not None)
                if not opaque and not (white_u8 and not cmyk_source and (lookup or k1 == k0)):
                    alpha = arr.astype(np.float32) / 255.0
                color_alpha = alpha if alpha is None or (k0, k1) == (r0, r1) else alpha[k0 - r0:k1 - r0]
                if cmyk_source:
                    cmyk = None if k1 == k0 else self._cmyk_strip_levels(rgb)   # já pré-multiplicado
                else:
                    cmyk = None if lookup or k1 == k0 else self._to_cmyk(rgb)
                    if cmyk is not None and s.legacy_edges:
                        # Até a v0.8.66: curva antes do alfa (borda = fração da tinta cheia).
                        ink_curves.apply_cmyk(s.ink_curve, cmyk)
                if not opaque and not cmyk_source and cmyk is not None:
                    cmyk *= color_alpha[..., None]  # tinta somente onde há arte, sem duplicar CMYK
                if cmyk is not None and not s.legacy_edges:
                    # Como o FlexiPrint: alfa antes da curva (bordas e degradês de
                    # transparência com menos tinta nos tons médios). CMYK do modo
                    # rápido já chega pré-multiplicado pelo alfa.
                    ink_curves.apply_cmyk(s.ink_curve, cmyk)
                elif cmyk_source and cmyk is not None and ink_curves.curve(s.ink_curve) is not None:
                    # CMYK pré-multiplicado: aplique a curva à cor cheia e devolva o alfa,
                    # como no caminho padrão (curva antes do alfa).
                    if opaque:
                        ink_curves.apply_cmyk(s.ink_curve, cmyk)
                    else:
                        a = color_alpha[..., None]
                        full = np.divide(cmyk, a, out=np.zeros_like(cmyk), where=a > 0)
                        np.clip(full, 0, 1, out=full)
                        ink_curves.apply_cmyk(s.ink_curve, full)
                        np.multiply(full, a, out=cmyk)
                        del full, a
                o = k0 - a0
                thresholds = None if lookup else self._thresholds(h + span, n_dots, a0)
                # Uma grade alta; cada tinta usa a sua fatia (mesma tela, outra fase).
                screens = {name: None if lookup else thresholds[o + (CHANNEL_SCREEN_ROWS[name] if span else 0):][:k1 - k0]
                           for name in "CMYK"}
                if span and not lookup:
                    for name in CHANNEL_SCREEN_INVERTED:
                        # Limiar t -> 1 - t, exato: (k + 0,5)/65536 -> (65535 - k + 0,5)/65536.
                        screens[name] = np.subtract(1, screens[name], dtype=screens[name].dtype)
                color_thresholds = _Screens(screens[name] for name in "CMYK")
                if lookup:
                    color_thresholds.rows = [(a0 + o + (CHANNEL_SCREEN_ROWS[name] if span else 0),
                                              bool(span) and name in CHANNEL_SCREEN_INVERTED)
                                             for name in "CMYK"]
                color_planes = None
                if lookup and k1 > k0:
                    # Níveis escritos direto no plano final da tira (halo zerado, não
                    # tocado), sem cópia de um plano do núcleo para outro com halo.
                    # np.empty + zerar só o halo: o núcleo é todo escrito pelos níveis,
                    # e np.zeros (calloc) segura o GIL enquanto zera o plano inteiro.
                    color_planes = [_plane_with_zero_halo(h, n_dots, o, o + (k1 - k0)) for _ in range(4)]
                    color_thresholds.out = [plane[o:o + (k1 - k0)] for plane in color_planes]
                if not lookup:
                    color_levels = None
                elif opaque:
                    color_levels = self._opaque_color_levels(rgb, color_thresholds)
                else:
                    color_levels = self._sparse_color_levels(
                        rgb, color_thresholds, arr if (k0, k1) == (r0, r1) else arr[k0 - r0:k1 - r0])
                idx = {"C": 0, "M": 1, "Y": 2, "K": 3}            # ordem do array CMYK do Pillow
                for pl, name in enumerate(s.channel_order):          # plano -> tinta
                    if k1 == k0:
                        break
                    if color_planes is not None:
                        levels = color_levels[idx[name]]
                        target = color_planes[idx[name]]
                        if levels.base is target or levels is target:
                            planes[pl] = target
                            continue
                    levels = (color_levels[idx[name]] if color_levels is not None
                              else self._halftone(cmyk[..., idx[name]], k0, screens[name]))
                    if o == 0 and levels.shape[0] == h:
                        planes[pl] = levels
                    else:
                        planes[pl] = zero.copy()
                        planes[pl][o:o + levels.shape[0]] = levels
                # EDT usa buffers grandes: libere a cor e sua tela antes da morfologia.
                white_arr = arr if white_u8 else None
                del color_levels, color_planes, color_thresholds, screens, thresholds, cmyk, rgb, arr, strip
                del color_strip, color_alpha
                if white_u8:
                    full_u8 = _plane_with_zero_halo(h, n_dots, r0 - a0, r1 - a0)
                    full_u8[r0 - a0:r1 - a0] = white_arr
                    del white_arr, alpha
                    lvl = self._white_levels_u8(full_u8, a0, max(0, c0 - a0), max(0, min(h, c1 - a0)))
                    drop = WHITE_DROP_LEVELS[s.white_drop_size]
                    if drop is not None:
                        lvl = np.where(lvl > 0, np.uint8(drop), np.uint8(0))
                    for pidx in self._white_layer_planes():
                        planes[pidx] = lvl
                elif s.white_enabled:
                    binary_alpha = (opaque and s.white_alpha_threshold > 0
                                    and getattr(self._white_levels, "__func__", None) is Rip._builtin_white_levels)
                    full_alpha = np.zeros((h, n_dots), np.bool_ if binary_alpha else np.float32)
                    full_alpha[r0 - a0:r1 - a0] = 1.0 if opaque else alpha
                    del alpha
                    if getattr(self._white_levels, "__func__", None) is Rip._builtin_white_levels:
                        lvl = self._white_levels_rows(full_alpha, a0, None, max(0, c0 - a0), max(0, min(h, c1 - a0)))
                    else:
                        lvl = self._white_levels(full_alpha, a0)
                    drop = WHITE_DROP_LEVELS[s.white_drop_size]
                    if drop is not None:
                        # Mesma cobertura do meio-tom; toda gota do branco com o tamanho escolhido.
                        lvl = np.where(lvl > 0, np.uint8(drop), np.uint8(0))
                    for pidx in self._white_layer_planes():
                        planes[pidx] = lvl
        label_channels = LABEL_COLORS.get(getattr(s, "label_color", "K"), "K")
        for (ly, lx, lab) in labels:                 # índice na cor escolhida (padrão: K)
            ys, ye = max(ly, a0), min(ly + lab.shape[0], a1)
            if ye > ys:
                seg = lab[ys - ly:ye - ly]
                for channel in label_channels:
                    plane = s.channel_order.index(channel)
                    if planes[plane] is zero:
                        planes[plane] = zero.copy()
                    dst = planes[plane][ys - a0:ye - a0, lx:lx + lab.shape[1]]
                    dst[seg] = 3
        return planes
