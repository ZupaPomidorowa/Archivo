"""Turn an original upload into a PDF that ocrmypdf can process.

PDFs pass through unchanged. Images are normalized with Pillow (EXIF rotation, transparency
flattened onto white, a colour mode Tesseract understands, one page per frame) and wrapped
into a PDF with img2pdf, which embeds them without lossy recompression. The original file
is never modified: everything is written to the job's scratch folder.
"""

import logging
import warnings
from dataclasses import dataclass
from pathlib import Path

import img2pdf
from PIL import Image, ImageEnhance, ImageFilter, ImageMath, ImageOps, ImageStat

from app.services.exceptions import UnsupportedMediaType
from app.services.storage import FileTooLarge, InvalidFile
from app.services.upload_validation import IMAGE_TYPES, inspect_upload
from app.worker.errors import PermanentError, TransientError, system_error

logger = logging.getLogger("ocr.worker")

A4_WIDTH_INCHES = 8.27
PLAUSIBLE_DPI = (150, 1200)  # Phone photos often claim 72 DPI, which makes huge PDF pages.
DPI_LIMITS = (72, 1200)
MAX_PAGE_INCHES = 200  # The PDF format's page size limit.
EXIF_ORIENTATION = 0x0112
DIRECT_MODES = {"1", "L", "RGB"}
IMAGE_ERRORS = (
    OSError,
    ValueError,
    SyntaxError,
    EOFError,
    Image.DecompressionBombError,
    Image.DecompressionBombWarning,
    img2pdf.AlphaChannelError,
    img2pdf.ExifOrientationError,
    img2pdf.ImageOpenError,
    img2pdf.JpegColorspaceError,
    img2pdf.NegativeDimensionError,
    img2pdf.PdfTooLargeError,
    img2pdf.UnsupportedColorspaceError,
)


@dataclass(frozen=True)
class Prepared:
    pdf: Path
    page_count: int
    from_image: bool  # Image pages never have a text layer, so every page needs OCR.


def prepare(source: Path, workdir: Path, settings, enhance: bool = False) -> Prepared:
    """Re-check the upload limits and return a PDF version of `source`.

    `enhance` (the job's preprocessing switch) evens out the lighting of photos that have shadows
    or a dark edge before they are read; clean, evenly lit images are embedded as they are.

    Raises `PermanentError("invalid_document")` for corrupt, unsupported, or oversized files.
    """
    try:
        with source.open("rb") as file:
            inspected = inspect_upload(file, settings)
    except (InvalidFile, FileTooLarge, UnsupportedMediaType):
        raise PermanentError("invalid_document") from None
    if inspected.media_type == "application/pdf":
        return Prepared(source, inspected.page_count, from_image=False)
    target = workdir / "prepared.pdf"
    try:
        frames = _image_frames(source, workdir, enhance)
        with target.open("wb") as output:
            img2pdf.convert(*map(str, frames), outputstream=output, layout_fun=_layout)
    except MemoryError:
        raise TransientError() from None
    except IMAGE_ERRORS as error:
        if isinstance(error, OSError) and error.errno is not None:
            raise system_error(error) from None  # Disk full, not a broken image.
        logger.info("image_conversion_failed error=%s", type(error).__name__)
        raise PermanentError("invalid_document") from None
    return Prepared(target, len(frames), from_image=True)


def enhance_photo(frame: Image.Image) -> Image.Image:
    """Lift uneven lighting while keeping colored handwriting distinct from ruled lines.

    A blurred, downscaled copy estimates the local paper color. Dividing by that estimate
    brightens shadowed parts of a phone photo without flattening the pen strokes.
    """
    image = normalize(frame).convert("RGB")
    image.thumbnail((2500, 2500), Image.Resampling.LANCZOS)
    width, height = image.size
    background = (
        image.resize((max(1, width // 8), max(1, height // 8)), Image.Resampling.BOX)
        .filter(ImageFilter.GaussianBlur(12))
        .resize(image.size, Image.Resampling.BILINEAR)
    )
    channels = [
        ImageMath.lambda_eval(
            lambda args: ImageMath.imagemath_convert(args["ink"] * 255 / (args["paper"] + 1), "L"),
            ink=ink,
            paper=paper,
        )
        for ink, paper in zip(image.split(), background.split(), strict=True)
    ]
    bright = ImageOps.autocontrast(Image.merge("RGB", channels), cutoff=1, preserve_tone=True)
    bright = ImageEnhance.Color(bright).enhance(1.4)
    return bright.filter(ImageFilter.MedianFilter(3)).filter(
        ImageFilter.UnsharpMask(radius=1.5, percent=100, threshold=3)
    )


def prepare_enhanced_image(source: Path, workdir: Path) -> Path | None:
    """A separate PDF for Auto's handwriting readers when a photo has a dark paper background."""
    frames = []
    needs_enhancement = False
    try:
        with Image.open(source, formats=list(IMAGE_TYPES)) as image:
            for number in range(getattr(image, "n_frames", 1)):
                image.seek(number)
                page = normalize(image)
                sample = page.resize((128, 128), Image.Resampling.BOX).convert("L")
                dark = min(page.size) >= 800 and ImageStat.Stat(sample).median[0] < 210
                if dark:
                    page = enhance_photo(page)
                    needs_enhancement = True
                path = workdir / f"enhanced-page-{number + 1:04d}.png"
                page.save(path, format="PNG")
                frames.append(path)
        if not needs_enhancement:
            return None
        target = workdir / "enhanced.pdf"
        with target.open("wb") as output:
            img2pdf.convert(*map(str, frames), outputstream=output, layout_fun=_layout)
        return target
    except MemoryError:
        raise TransientError() from None
    except IMAGE_ERRORS as error:
        if isinstance(error, OSError) and error.errno is not None:
            raise system_error(error) from None
        logger.warning("image_enhancement_failed error=%s", type(error).__name__)
        return None


UNEVEN_LIGHTING = (
    0.25  # Spread of paper brightness (5th to 95th percentile) above which to even out
)


def uneven_lighting(page: Image.Image) -> bool:
    """True for a photo with shadows or a dark edge: paper brightness varies a lot across it."""
    if min(page.size) < 800:
        return False
    # Shrinking and then taking the local maximum removes the strokes and leaves the paper.
    paper = (
        page.convert("L").resize((64, 64), Image.Resampling.BOX).filter(ImageFilter.MaxFilter(7))
    )
    values = sorted(
        paper.getdata() if not hasattr(paper, "get_flattened_data") else paper.get_flattened_data()
    )
    low, high = values[len(values) * 5 // 100], values[len(values) * 95 // 100]
    return high > 0 and (high - low) / high > UNEVEN_LIGHTING


def _image_frames(source: Path, workdir: Path, enhance: bool = False) -> list[Path]:
    """Write each frame as a file img2pdf accepts; unchanged JPEG frames are kept as is."""
    frames = []
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(source, formats=list(IMAGE_TYPES)) as image:
            count = getattr(image, "n_frames", 1)
            if count == 1 and _usable_as_is(image):
                if not (enhance and uneven_lighting(image)):
                    return [source]
            for number in range(count):
                image.seek(number)
                page = normalize(image)
                if enhance and uneven_lighting(page):
                    page = enhance_photo(page)
                path = workdir / f"page-{number + 1:04d}.png"
                page.save(path, format="PNG")  # Lossless.
                frames.append(path)
    return frames


def _usable_as_is(image: Image.Image) -> bool:
    """A JPEG that needs no changes; re-encoding it would only lose quality."""
    orientation = image.getexif().get(EXIF_ORIENTATION, 1)
    return image.format == "JPEG" and image.mode in {"L", "RGB"} and orientation == 1


def normalize(frame: Image.Image) -> Image.Image:
    """Upright, opaque, and in mode 1, L, or RGB."""
    image = ImageOps.exif_transpose(frame) or frame
    mode = image.mode
    if mode in DIRECT_MODES:
        return image.copy() if image is frame else image
    if mode.startswith("I"):  # 16- or 32-bit greyscale.
        return image.convert("I").point(lambda value: value * (1 / 256)).convert("L")
    if mode == "F":
        return image.convert("L")
    has_alpha = mode in {"RGBA", "LA", "PA", "La", "RGBa"} or (
        mode == "P" and "transparency" in image.info
    )
    if has_alpha:
        rgba = image.convert("RGBA")
        flat = Image.new("RGB", rgba.size, "white")
        flat.paste(rgba, mask=rgba.getchannel("A"))
        return flat.convert("L") if mode in {"LA", "La"} else flat
    return image.convert("RGB")  # P, CMYK, YCbCr, LAB, HSV.


def plausible_dpi(width: int, height: int, dpi: tuple[float, float] | None) -> tuple[float, float]:
    """The image's DPI if believable, otherwise an estimate that makes it an A4-wide page."""
    if dpi and all(PLAUSIBLE_DPI[0] <= value <= PLAUSIBLE_DPI[1] for value in dpi):
        return float(dpi[0]), float(dpi[1])
    estimate = min(width, height) / A4_WIDTH_INCHES
    estimate = max(estimate, max(width, height) / MAX_PAGE_INCHES)
    estimate = min(max(estimate, DPI_LIMITS[0]), DPI_LIMITS[1])
    return estimate, estimate


def _layout(width_px, height_px, dpi):
    """img2pdf layout function: page size in points from the (possibly estimated) DPI."""
    x_dpi, y_dpi = plausible_dpi(width_px, height_px, dpi)
    width, height = width_px * 72 / x_dpi, height_px * 72 / y_dpi
    return width, height, width, height
