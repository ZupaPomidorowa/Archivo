import io
import os
import warnings
from dataclasses import dataclass
from typing import BinaryIO, Protocol

from PIL import Image, ImageOps, UnidentifiedImageError
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from app.core.config import Settings
from app.services.exceptions import InvalidUploadOptions, UnsupportedMediaType
from app.services.storage import FileTooLarge, InvalidFile

IMAGE_TYPES = {"JPEG": "image/jpeg", "PNG": "image/png", "TIFF": "image/tiff", "WEBP": "image/webp"}


@dataclass(frozen=True)
class InspectedFile:
    media_type: str
    page_count: int


class UploadInspector(Protocol):
    """Format-specific validation strategy; the caller owns size checks and stream rewind."""

    def inspect(self, source: BinaryIO, settings: Settings) -> InspectedFile: ...


class PdfUploadInspector:
    def inspect(self, source: BinaryIO, settings: Settings) -> InspectedFile:
        reader = PdfReader(source, strict=True, xref_stream_maximum_entries=100_000)
        try:
            if reader.is_encrypted:
                raise InvalidFile()
            pages = len(reader.pages)
            if not 1 <= pages <= settings.max_document_pages:
                raise InvalidFile()
            return InspectedFile("application/pdf", pages)
        finally:
            reader.close()


class ImageUploadInspector:
    def inspect(self, source: BinaryIO, settings: Settings) -> InspectedFile:
        # Restrict decoder selection to supported image formats.
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(source, formats=list(IMAGE_TYPES)) as image:
                media_type = IMAGE_TYPES[image.format]
                pages = getattr(image, "n_frames", 1)
                if not 1 <= pages <= settings.max_document_pages:
                    raise InvalidFile()
                total_pixels = 0
                for number in range(pages):
                    image.seek(number)
                    pixels = image.width * image.height
                    total_pixels += pixels
                    if (
                        pixels > settings.max_image_pixels
                        or total_pixels > settings.max_image_pixels * 4
                    ):
                        raise InvalidFile()
                    image.load()  # Detect truncated image data as well as invalid headers.
                return InspectedFile(media_type, pages)


def upload_filename(filename: str | None) -> str:
    # Browsers may supply a full path. Keep only a display name, never a storage path.
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if (
        not name
        or name in {".", ".."}
        or len(name) > 255
        or any(ord(c) < 32 or ord(c) == 127 for c in name)
    ):
        raise InvalidUploadOptions()
    return name


def inspect_upload(source: BinaryIO, settings: Settings) -> InspectedFile:
    """Inspect structure outside the event loop; never extract text or perform OCR."""
    try:
        source.seek(0, os.SEEK_END)
        size = source.tell()
        if size == 0:
            raise InvalidFile()
        if size > settings.max_upload_bytes:
            raise FileTooLarge()
        source.seek(0)
        header = source.read(16)
        source.seek(0)
        inspector: UploadInspector = (
            PdfUploadInspector() if header.startswith(b"%PDF-") else ImageUploadInspector()
        )
        return inspector.inspect(source, settings)
    except UnidentifiedImageError:
        # A recognized signature with broken structure is malformed, not a new supported type.
        if header.startswith((b"\xff\xd8", b"\x89PNG", b"II*\x00", b"MM\x00*", b"RIFF")):
            raise InvalidFile() from None
        raise UnsupportedMediaType() from None
    except InvalidFile:
        raise
    except (
        PyPdfError,
        OSError,
        ValueError,
        SyntaxError,
        EOFError,
        KeyError,
        RecursionError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ):
        raise InvalidFile() from None
    finally:
        if not source.closed:
            source.seek(0)


def tiff_to_jpeg(data: bytes, max_side: int = 3000) -> bytes:
    """The first page of a TIFF as an RGB JPEG no larger than `max_side` pixels, for display."""
    with Image.open(io.BytesIO(data)) as opened:
        opened.seek(0)
        page = ImageOps.exif_transpose(opened) or opened
        if page.mode in {"RGBA", "LA", "PA"} or "transparency" in page.info:
            rgba = page.convert("RGBA")
            flat = Image.new("RGB", rgba.size, "white")
            flat.paste(rgba, mask=rgba.getchannel("A"))
            page = flat
        elif page.mode.startswith("I"):
            # 16-bit and 32-bit grayscale TIFFs: scale down to 8 bits before making RGB.
            page = page.point(lambda value: value / 256).convert("L").convert("RGB")
        else:
            page = page.convert("RGB")
        page.thumbnail((max_side, max_side))
        out = io.BytesIO()
        page.save(out, format="JPEG", quality=88)
        return out.getvalue()
