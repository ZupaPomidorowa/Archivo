"""OCR engines (Strategy) tried in order by `OcrProcessor` (a simple chain of responsibility).

1. `OcrmypdfEngine()`: ocrmypdf with deskew/clean as configured.
2. `OcrmypdfEngine(safe=True)`: the same tool without deskew and cleanup, tolerating soft
   rendering errors; those steps are the likeliest cause of a crash.
3. `TesseractEngine`: no ocrmypdf at all. Each page is rendered with pdftoppm and recognized
   by Tesseract directly; its one-page PDFs are merged with pypdf.

An engine raises `EngineFailed` when the next one may do better, `PermanentError` when no
engine can help (a corrupt document, a broken installation), and `TransientError` when the
same attempt may succeed later (a killed process).
"""

import asyncio
import logging
import math
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from uuid import UUID

from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PyPdfError

from app.worker.errors import EngineFailed, PermanentError, TransientError
from app.worker.page_text import (
    SidecarMismatch,
    clean_text,
    hocr_files,
    page_confidences,
    split_sidecar,
    tsv_confidence,
)
from app.worker.subprocesses import ToolTimeout, run_process

logger = logging.getLogger("ocr.worker")

# ocrmypdf.ExitCode values (stable since ocrmypdf 6).
EXIT_INVALID_DOCUMENT = {2, 8}  # input_file, encrypted_pdf
EXIT_OUR_FAULT = {1, 3, 5, 9}  # bad_args, missing_dependency, file_access_error, invalid_config
EXIT_INVALID_OUTPUT = 4  # Text was recognized, but the output PDF failed validation.
EXIT_INTERRUPTED = 130

OCRMYPDF_BASE_SECONDS = 60
OCRMYPDF_PAGE_SECONDS = 20
RENDER_TIMEOUT_SECONDS = 60
RENDER_DPI = 300
ROTATIONS = (90, 180, 270)
# A turned page must beat the original confidence by this much to replace it.
ROTATION_MARGIN = 0.1
PDF_ERRORS = (PyPdfError, OSError, ValueError, KeyError, TypeError, RecursionError)

Progress = Callable[[float], None]  # Fraction 0-1 of the OCR stage.


@dataclass(frozen=True)
class OcrRequest:
    job_id: UUID
    pdf: Path
    page_count: int
    pages: tuple[int, ...]  # Pages to recognize; the others keep their text layer.
    languages: tuple[str, ...]
    # Automatic orientation and deskew; False reads the pages as they are.
    preprocess: bool = True
    # Counter-clockwise turns established by Tesseract for individual pages. Neural readers
    # apply these to the original page instead of repeating uncertain orientation detection.
    page_rotations: dict[int, int] = field(default_factory=dict)
    # Text already read from some pages (page number -> text): an LLM engine corrects these
    # against the page image instead of transcribing from scratch.
    drafts: dict[int, str] = field(default_factory=dict)


@dataclass(frozen=True)
class EngineResult:
    texts: dict[int, str]
    confidences: dict[int, float | None]
    searchable_pdf: Path | None
    # Pages the engine gave up on without failing the run (ocrmypdf's per-page timeout).
    timed_out: tuple[int, ...] = ()
    # One-page searchable PDFs, for engines that produce them (used to patch timed-out pages).
    page_pdfs: dict[int, Path] = field(default_factory=dict)


class OcrEngine(Protocol):
    name: str
    model_id: str  # Recorded per page as the model that read it.

    async def run(self, request: OcrRequest, workdir: Path, progress: Progress) -> EngineResult:
        """Recognize `request.pages` of `request.pdf`, writing only inside `workdir`."""
        ...


class NeuralEngine(OcrEngine, Protocol):
    """A model-based reader (`app/worker/handwriting.py`) that the reading plans choose from."""

    handwriting: bool  # Reads handwriting.
    reads_print: bool  # Reads print (a vision model reads both).
    is_llm: bool  # Costs money per page, so plans try it after the local models.

    def abort(self) -> None:
        """Ask a local model that is still reading to stop."""
        ...


class Rotator(Protocol):
    async def best_rotation(
        self, request: OcrRequest, number: int, baseline: float, workdir: Path
    ) -> "RotatedPage | None":
        """The best 90/180/270-degree turn of one page if it clearly beats `baseline`."""
        ...


def page_ranges(pages: Sequence[int]) -> str:
    """[1, 2, 3, 5] -> "1-3,5" (ocrmypdf's --pages syntax)."""
    parts, start = [], None
    for index, page in enumerate(pages):
        if start is None:
            start = page
        if index + 1 == len(pages) or pages[index + 1] != page + 1:
            parts.append(str(start) if start == page else f"{start}-{page}")
            start = None
    return ",".join(parts)


def tool_env(**extra: str) -> dict[str, str]:
    # One Tesseract thread per job; parallelism comes from OCR_WORKER_CONCURRENCY.
    return {**os.environ, "OMP_THREAD_LIMIT": "1", **extra}


def check_exit(code: int) -> None:
    """Raise the worker error for a failed ocrmypdf exit code."""
    if code == 0:
        return
    if code < 0 or code == EXIT_INTERRUPTED:
        raise TransientError()
    if code in EXIT_INVALID_DOCUMENT:
        raise PermanentError("invalid_document")
    if code in EXIT_OUR_FAULT:
        logger.error("ocrmypdf_setup_problem exit_code=%s: check the worker installation", code)
        raise PermanentError("processing_failed")
    raise EngineFailed()  # 4, 6, 7, 15, and anything new.


def replace_pages(base: Path, replacements: dict[int, Path], target: Path) -> Path | None:
    """Copy `base`, swapping in the first page of each replacement PDF; None if that fails."""
    try:
        writer = PdfWriter()
        for number, page in enumerate(PdfReader(base).pages, start=1):
            if number in replacements:
                page = PdfReader(replacements[number]).pages[0]
            writer.add_page(page)
        with target.open("wb") as output:
            writer.write(output)
    except PDF_ERRORS as error:
        logger.warning("searchable_pdf_merge_failed error=%s", type(error).__name__)
        return None
    return target


class OcrmypdfEngine:
    model_id = "tesseract"

    def __init__(self, settings, *, safe: bool = False):
        self.settings, self.safe = settings, safe
        self.name = "ocrmypdf-safe" if safe else "ocrmypdf"

    def time_limit(self, pages: int) -> float:
        budget = OCRMYPDF_BASE_SECONDS + OCRMYPDF_PAGE_SECONDS * pages
        # Each of the three engines can use at most a third of the job's time.
        return min(budget, self.settings.worker_job_timeout_seconds / 3)

    def command(self, request: OcrRequest, output: Path, sidecar: Path) -> list[str]:
        settings = self.settings
        command = [
            "ocrmypdf",
            "--force-ocr",
            "--pages",
            page_ranges(request.pages),
        ]
        if request.preprocess:
            command += ["--rotate-pages", "--rotate-pages-threshold"]
            command.append(f"{settings.ocr_rotate_threshold:g}")
        if self.safe:
            command.append("--continue-on-soft-render-error")
        elif request.preprocess:
            if settings.ocr_deskew:
                command.append("--deskew")
            if settings.ocr_clean:
                command.append("--clean")
        command += [
            "--tesseract-timeout",
            f"{settings.ocr_page_timeout_seconds:g}",
            "--language",
            "+".join(request.languages),
            "--sidecar",
            str(sidecar),
            "--pdf-renderer",
            "hocr",
            "--output-type",
            "pdf",
            "--keep-temporary-files",
            "--jobs",
            "1",
            "--quiet",
            str(request.pdf),
            str(output),
        ]
        return command

    async def run(self, request: OcrRequest, workdir: Path, progress: Progress) -> EngineResult:
        temp = workdir / "tmp"
        await asyncio.to_thread(temp.mkdir, parents=True)
        output, sidecar = workdir / "searchable.pdf", workdir / "sidecar.txt"
        pages = list(request.pages)

        def tick():  # hOCR files appear as pages finish.
            progress(min(len(hocr_files(temp)), len(pages)) / len(pages))

        try:
            code = await run_process(
                self.command(request, output, sidecar),
                env=tool_env(TMPDIR=str(temp)),
                tick=tick,
                time_limit=self.time_limit(len(pages)),
            )
        except ToolTimeout:
            logger.warning("ocrmypdf_timed_out job_id=%s engine=%s", request.job_id, self.name)
            raise EngineFailed() from None
        if code != 0:
            logger.warning(
                "ocrmypdf_failed job_id=%s engine=%s exit_code=%s", request.job_id, self.name, code
            )
        text_only = code == EXIT_INVALID_OUTPUT
        if not text_only:
            check_exit(code)

        try:
            sidecar_text = await asyncio.to_thread(sidecar.read_text, "utf-8", "replace")
            texts, timed_out = split_sidecar(sidecar_text, pages, request.page_count)
        except (OSError, SidecarMismatch) as error:
            logger.warning(
                "ocr_sidecar_unusable job_id=%s error=%s", request.job_id, type(error).__name__
            )
            raise EngineFailed() from None
        recognized = [page for page in pages if page not in timed_out]
        confidences, missing = await asyncio.to_thread(page_confidences, temp, recognized)
        if missing:
            logger.warning(
                "ocr_confidence_unavailable job_id=%s (hOCR files missing)", request.job_id
            )
        searchable = None if text_only or not output.is_file() else output
        if searchable is None:
            logger.warning("searchable_pdf_unavailable job_id=%s", request.job_id)
        progress(1)
        return EngineResult(texts, confidences, searchable, tuple(timed_out))


def render_dpi(width_pt: float, height_pt: float, max_pixels: int) -> int:
    """300 DPI, or less if the rendered page would exceed the image pixel limit."""
    area = max(width_pt / 72 * height_pt / 72, 1e-6)
    return max(1, min(RENDER_DPI, math.floor(math.sqrt(max_pixels / area))))


def page_sizes(pdf: Path, pages: Sequence[int]) -> dict[int, tuple[float, float]]:
    reader = PdfReader(pdf)
    try:
        sizes = {}
        for number in pages:
            box = reader.pages[number - 1].mediabox
            sizes[number] = (float(box.width), float(box.height))
        return sizes
    finally:
        reader.close()


@dataclass(frozen=True)
class RotatedPage:
    angle: int  # Degrees counter-clockwise the rendered page was turned.
    text: str
    confidence: float
    pdf: Path  # One-page searchable PDF of the turned page.


def _rotate(source: Path, target: Path, angle: int) -> None:
    with Image.open(source) as image:
        image.rotate(angle, expand=True).save(target)


class TesseractEngine:
    """Last resort: pdftoppm and Tesseract, one page at a time."""

    name = model_id = "tesseract"

    def __init__(self, settings):
        self.settings = settings

    async def _tool(self, command: list[str], time_limit: float, job_id) -> None:
        try:
            code = await run_process(command, env=tool_env(), time_limit=time_limit)
        except ToolTimeout:
            logger.warning("fallback_timed_out job_id=%s tool=%s", job_id, command[0])
            raise EngineFailed() from None
        if code < 0:
            raise TransientError()
        if code != 0:
            logger.warning(
                "fallback_failed job_id=%s tool=%s exit_code=%s", job_id, command[0], code
            )
            raise EngineFailed()

    async def run(self, request: OcrRequest, workdir: Path, progress: Progress) -> EngineResult:
        await asyncio.to_thread(workdir.mkdir, parents=True)
        try:
            sizes = await asyncio.to_thread(page_sizes, request.pdf, request.pages)
        except PDF_ERRORS as error:
            logger.warning(
                "fallback_unreadable job_id=%s error=%s", request.job_id, type(error).__name__
            )
            raise EngineFailed() from None
        texts, confidences, page_pdfs = {}, {}, {}
        for index, number in enumerate(request.pages):
            dpi = render_dpi(*sizes[number], self.settings.max_image_pixels)
            image, base = workdir / f"page-{number}", workdir / f"ocr-{number}"
            await self._tool(
                ["pdftoppm", "-r", str(dpi), "-f", str(number), "-l", str(number)]
                + ["-singlefile", "-gray", "-png", str(request.pdf), str(image)],
                RENDER_TIMEOUT_SECONDS,
                request.job_id,
            )
            await self._tool(
                ["tesseract", f"{image}.png", str(base), "-l", "+".join(request.languages)]
                + ["--dpi", str(dpi), "--psm", "1", "txt", "tsv", "pdf"],
                self.settings.ocr_page_timeout_seconds,
                request.job_id,
            )
            texts[number], confidences[number] = await asyncio.to_thread(self._read, image, base)
            page_pdfs[number] = base.with_suffix(".pdf")
            progress((index + 1) / len(request.pages))
        searchable = await asyncio.to_thread(
            replace_pages, request.pdf, page_pdfs, workdir / "searchable.pdf"
        )
        return EngineResult(texts, confidences, searchable, page_pdfs=page_pdfs)

    async def best_rotation(
        self, request: OcrRequest, number: int, baseline: float, workdir: Path
    ) -> RotatedPage | None:
        """OCR one page turned 90, 180, and 270 degrees; the best turn if it clearly beats
        `baseline` (the confidence of the page as it was read), otherwise None.

        For pages whose orientation Tesseract could not detect confidently enough to rotate,
        such as sparse, blurry phone photos. Raises `EngineFailed` if a tool fails.
        """
        await asyncio.to_thread(workdir.mkdir, parents=True, exist_ok=True)
        try:
            sizes = await asyncio.to_thread(page_sizes, request.pdf, (number,))
        except PDF_ERRORS:
            raise EngineFailed() from None
        dpi = render_dpi(*sizes[number], self.settings.max_image_pixels)
        upright = workdir / "page"
        await self._tool(
            ["pdftoppm", "-r", str(dpi), "-f", str(number), "-l", str(number)]
            + ["-singlefile", "-gray", "-png", str(request.pdf), str(upright)],
            RENDER_TIMEOUT_SECONDS,
            request.job_id,
        )
        best = None
        try:
            for angle in ROTATIONS:
                turned, base = workdir / f"turned-{angle}", workdir / f"ocr-{angle}"
                await asyncio.to_thread(
                    _rotate, upright.with_suffix(".png"), turned.with_suffix(".png"), angle
                )
                await self._tool(
                    ["tesseract", f"{turned}.png", str(base), "-l", "+".join(request.languages)]
                    + ["--dpi", str(dpi), "--psm", "3", "txt", "tsv", "pdf"],
                    self.settings.ocr_page_timeout_seconds,
                    request.job_id,
                )
                text, confidence = await asyncio.to_thread(self._read, turned, base)
                if confidence is not None and (best is None or confidence > best.confidence):
                    best = RotatedPage(angle, text, confidence, base.with_suffix(".pdf"))
        finally:
            upright.with_suffix(".png").unlink(missing_ok=True)
        if best is not None and best.confidence >= baseline + ROTATION_MARGIN:
            return best
        return None

    @staticmethod
    def _read(image: Path, base: Path) -> tuple[str, float | None]:
        image.with_suffix(".png").unlink(missing_ok=True)  # Rendered pages are large.
        try:
            text = base.with_suffix(".txt").read_text("utf-8", "replace")
            tsv = base.with_suffix(".tsv").read_text("utf-8", "replace")
        except OSError:
            raise EngineFailed() from None
        return clean_text(text), tsv_confidence(tsv)
