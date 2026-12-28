"""Miniaturas do painel: redução, codificação e publicação atômica."""
import io
import os
import tempfile

from PIL import ImageOps

from .engine import _HIGH_BIT_GRAY, _high_bit_gray_to_8bit
from .imaging import Image

# Até o Pillow 12, resize(RGBA) descartava reducing_gap ao converter para RGBa.
# Preserve os mesmos pixels ao reduzir diretamente uma origem opaca.
OPAQUE_THUMBNAIL_REDUCING_GAP = 2.0 if int(Image.__version__.split('.', 1)[0]) >= 13 else None


def _encode_thumbnail(image):
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=82)
    return buffer.getvalue()


def _write_thumbnail_atomic(encoded, destination):
    """Publica os mesmos bytes completos sem repetir a codificação JPEG."""
    directory = os.path.dirname(destination)
    fd, temporary = tempfile.mkstemp(prefix=".thumb.", suffix=".part", dir=directory)
    try:
        with os.fdopen(fd, "wb") as target:
            target.write(encoded)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, destination)
    finally:
        try:
            os.remove(temporary)
        except OSError:
            pass


def _save_thumbnail_atomic(image, destination):
    """Escreve JPEG completo antes de substituir uma miniatura visivel no painel."""
    _write_thumbnail_atomic(_encode_thumbnail(image), destination)


def _thumbnail_owned(image, bounds):
    """Consome um wrapper próprio e entrega somente o raster da miniatura."""
    result = None
    try:
        if image.mode in ("RGB", "L") and "transparency" not in image.info:
            image.thumbnail(bounds, reducing_gap=OPAQUE_THUMBNAIL_REDUCING_GAP)
            converted = image.convert("RGBA")
            image.close()
            image = converted
        else:
            if image.mode != "RGBA":
                converted = image.convert("RGBA")
                image.close()
                image = converted
            image.thumbnail(bounds)
        result = image
        return result
    finally:
        if image is not result:
            image.close()


class _SourcePreview:
    """Miniatura privada por job, capturada antes do ICC e publicada só após o RIP."""
    def __init__(self, bounds=(220, 220)):
        self.bounds = bounds
        self.image = None

    def capture(self, source):
        self.close()
        # Outros modos precisam de uma expansão RGBA completa antes do resize.
        # Retê-los junto à origem aumentaria o pico de RAM; preserve o fallback.
        if (source.readonly or source.mode not in ("RGB", "RGBA", "L")
                or "transparency" in source.info):
            return
        image = None
        try:
            # _new cria apenas um wrapper sobre o core carregado. thumbnail e
            # convert alocam a saída; nenhuma operação escreve nos pixels da origem.
            image = _thumbnail_owned(source._new(source.im), self.bounds)
            if image.im is source.im:
                # Uma RGBA já pequena não foi reduzida: solte a referência ao
                # core que o carregador poderá transformar no próprio buffer.
                independent = image.copy()
                image.close()
                image = independent
            self.image = image
        except Exception:
            if image is not None:
                image.close()
            # A prévia é opcional. O caminho habitual poderá tentar novamente
            # pelo arquivo depois do RIP, sem impedir a impressão.

    def take(self):
        image, self.image = self.image, None
        return image

    def close(self):
        image = self.take()
        if image is not None:
            image.close()


def _load_thumbnail(path, bounds, *, orient=True):
    image = result = None
    with Image.open(path) as source:
        try:
            # A orientação PNG/TIFF pode estar disponível somente após o load.
            source.load()
            orientation = source.getexif().get(274, 1) if orient else 1
            image = ImageOps.exif_transpose(source) if orientation in (2, 3, 4, 5, 6, 7, 8) else source
            if image is not source:
                source.close()
            if image.mode in _HIGH_BIT_GRAY:               # cinza de 16 bits: sem virar branco na miniatura
                wide, image = image, _high_bit_gray_to_8bit(image)
                if wide is not source:
                    wide.close()
            image = _thumbnail_owned(image, bounds)
            result = image.copy() if image is source else image
            return result
        finally:
            if image is not None and image is not source and image is not result:
                image.close()
            source.close()
