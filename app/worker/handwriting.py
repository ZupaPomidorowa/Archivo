"""The handwriting engine: a second way to read pages that Tesseract cannot.

Tesseract is built for printed text and returns garbage (with low confidence) for cursive.
`HandwritingEngine` renders each page, turns it upright, and asks a recognizer
(`app/worker/recognizers.py`, a Strategy) for its text. The factory functions at the end build
the engines a worker or a job may use (Factory pattern). `OcrProcessor` decides when to use them
(`app/worker/ocr.py`, `app/worker/plans.py`). These engines return no searchable PDF and no
confidence.
"""

import asyncio
import logging
from pathlib import Path

from PIL import Image, ImageOps

from app.llm.base import UnavailableLLM
from app.services.secrets import SecretBox
from app.worker.engines import (
    PDF_ERRORS,
    RENDER_TIMEOUT_SECONDS,
    EngineResult,
    OcrRequest,
    Progress,
    page_sizes,
    render_dpi,
    tool_env,
)
from app.worker.errors import EngineFailed, PermanentError, TransientError, WorkerSetupError
from app.worker.imaging import enhance_for_reading
from app.worker.orientation import TURN_MARGIN, parse_orientation, word_score
from app.worker.recognizers import (
    DocTRRecognizer,
    EasyOCRRecognizer,
    PageRecognizer,
    TrOCRRecognizer,
    VisionLLMRecognizer,
)
from app.worker.subprocesses import ToolTimeout, run_process

logger = logging.getLogger("ocr.worker")

HANDWRITING_DPI = 200  # Enough to read pen strokes; far below the 300 DPI used for print.


class HandwritingEngine:
    """Renders each requested page, prepares it, and lets a `PageRecognizer` read it."""

    name = "handwriting"

    def __init__(self, settings, recognizer: PageRecognizer):
        self.settings, self.recognizer = settings, recognizer
        # The id users switch on or off (app/services/ocr_models.py), and what it reads.
        self.model_id, self.handwriting = recognizer.name, recognizer.handwriting
        self.reads_print = getattr(recognizer, "reads_print", not recognizer.handwriting)
        self.is_llm = isinstance(recognizer, VisionLLMRecognizer)

    def abort(self) -> None:
        """Ask a local model to stop reading (its thread cannot be cancelled otherwise)."""
        stop = getattr(self.recognizer, "abort", None)
        if stop:
            stop()

    async def _render(self, request: OcrRequest, number: int, size, workdir: Path) -> Path:
        dpi = min(HANDWRITING_DPI, render_dpi(*size, self.settings.max_image_pixels))
        base = workdir / f"page-{number}"
        command = ["pdftoppm", "-r", str(dpi), "-f", str(number), "-l", str(number)]
        command += ["-singlefile", "-png", str(request.pdf), str(base)]
        try:
            code = await run_process(command, env=tool_env(), time_limit=RENDER_TIMEOUT_SECONDS)
        except ToolTimeout:
            raise EngineFailed() from None
        if code < 0:
            raise TransientError()
        if code != 0:
            raise EngineFailed()
        return base.with_suffix(".png")

    async def _orientation(self, request: OcrRequest, image: Path, workdir: Path) -> int:
        """Degrees clockwise (0/90/180/270) the page must turn to read upright, by Tesseract's
        orientation detection, or failing that (handwriting) by which turn reads best. 0 when
        unsure."""
        base = workdir / f"{image.stem}-osd"
        command = ["tesseract", str(image), str(base), "--psm", "0", "-l", "osd"]
        try:
            code = await run_process(command, env=tool_env(), time_limit=RENDER_TIMEOUT_SECONDS)
        except (ToolTimeout, PermanentError):
            return 0
        report = base.with_suffix(".osd")
        try:
            turn = (
                await asyncio.to_thread(
                    parse_orientation, report, self.settings.ocr_rotate_threshold
                )
                if code == 0
                else 0
            )
        finally:
            report.unlink(missing_ok=True)
        if turn:
            return turn
        # Unsure (typical for handwriting): read the page turned each way with Tesseract and turn
        # it only when one way reads far better than the page as it is.
        return await self._probe_turns(image, workdir)

    async def _probe_turns(self, image: Path, workdir: Path) -> int:
        scores: dict[int, int] = {}
        try:
            with Image.open(image) as opened:
                page = (ImageOps.exif_transpose(opened) or opened).convert("RGB")
            page.thumbnail((1400, 1400))
            for turn in (0, 90, 180, 270):
                probe = workdir / f"{image.stem}-turn{turn}.png"
                page.rotate(-turn, expand=True).save(probe)
                base = probe.with_suffix("")
                try:
                    code = await run_process(
                        ["tesseract", str(probe), str(base), "--psm", "6", "-l", "eng", "tsv"],
                        env=tool_env(),
                        time_limit=RENDER_TIMEOUT_SECONDS,
                    )
                    report = base.with_suffix(".tsv")
                    scores[turn] = await asyncio.to_thread(word_score, report) if code == 0 else 0
                    report.unlink(missing_ok=True)
                finally:
                    probe.unlink(missing_ok=True)
        except (OSError, ValueError, Image.DecompressionBombError, ToolTimeout, PermanentError):
            return 0
        best = max(scores, key=scores.get)
        return best if best and scores[best] >= max(scores[0], 1) * TURN_MARGIN else 0

    async def run(self, request: OcrRequest, workdir: Path, progress: Progress) -> EngineResult:
        await asyncio.to_thread(workdir.mkdir, parents=True, exist_ok=True)
        try:
            sizes = await asyncio.to_thread(page_sizes, request.pdf, request.pages)
        except PDF_ERRORS:
            raise EngineFailed() from None
        texts: dict[int, str] = {}
        for index, number in enumerate(request.pages):
            rendered = await self._render(request, number, sizes[number], workdir)
            turn = 0
            if request.preprocess:
                # The Tesseract retry reports counter-clockwise degrees; `enhance_for_reading`
                # accepts clockwise degrees. Skip OSD when that retry already found a turn.
                turn = (-request.page_rotations.get(number, 0)) % 360
                if not turn:
                    turn = await self._orientation(request, rendered, workdir)
                if turn:
                    logger.info(
                        "page_turned job_id=%s page=%s degrees=%s", request.job_id, number, turn
                    )
            try:
                prepared = await asyncio.to_thread(
                    enhance_for_reading,
                    rendered,
                    workdir / f"read-{number}.jpg",
                    self.settings.handwriting_max_side,
                    contrast=request.preprocess,
                    turn=turn,
                )
            except (OSError, ValueError, Image.DecompressionBombError):
                raise EngineFailed() from None
            finally:
                rendered.unlink(missing_ok=True)  # Rendered pages are large.
            try:
                draft = request.drafts.get(number)
                if draft is None:
                    texts[number] = await self.recognizer.recognize(prepared, request.languages)
                else:  # Only LLM recognizers take a draft to correct.
                    texts[number] = await self.recognizer.recognize(
                        prepared, request.languages, draft
                    )
            finally:
                prepared.unlink(missing_ok=True)
            progress((index + 1) / len(request.pages))
        return EngineResult(texts, {}, None)


def create_handwriting_engine(settings) -> HandwritingEngine | None:
    """The engine for `OCR_HANDWRITING_BACKEND` (a vision model), or None when it is off."""
    if settings.handwriting_backend != "vision_llm":
        return None
    from app.llm.factory import create_llm

    llm = create_llm(settings)
    if isinstance(llm, UnavailableLLM):
        raise WorkerSetupError(
            "OCR_HANDWRITING_BACKEND=vision_llm needs a language model: set OCR_AI_BACKEND to "
            "anthropic or openai_compatible (and OCR_LLM_MODEL for the latter)."
        )
    return HandwritingEngine(settings, VisionLLMRecognizer(llm))


def create_openrouter_engines(settings, job) -> list[HandwritingEngine]:
    """Engines for the LLM models the uploader picked, using their own OpenRouter key.

    Empty when they picked none, saved no key, or the saved key can no longer be decrypted (the
    job then reads with the other models). The key is decrypted here and only held in memory."""
    if not job.llm_models or not job.llm_key:
        return []
    key = SecretBox(settings).decrypt(job.llm_key)
    if not key:
        logger.warning("openrouter_key_unreadable job_id=%s", job.job_id)
        return []
    from app.llm.decorators import RetryingLLM, TimeoutLLM, UsageRecordingLLM
    from app.llm.openai_compatible import OpenAICompatibleProvider
    from app.services.llm_models import LLM_BY_ID

    engines = []
    for model_id in job.llm_models:
        model = LLM_BY_ID.get(model_id)
        if model is None:
            continue
        provider = OpenAICompatibleProvider(
            base_url=settings.openrouter_base_url,
            model=model.slug,
            api_key=key,
            report_cost=True,
        )
        llm = UsageRecordingLLM(
            RetryingLLM(TimeoutLLM(provider, settings.llm_timeout_seconds)), job.llm_usage
        )
        engines.append(HandwritingEngine(settings, VisionLLMRecognizer(llm, name=model_id)))
    return engines


async def close_engines(engines) -> None:
    """Close the HTTP clients of per-job LLM engines."""
    for engine in engines:
        llm = getattr(engine.recognizer, "llm", None)
        while hasattr(llm, "inner"):
            llm = llm.inner
        client = getattr(llm, "client", None)
        if client is not None:
            await client.aclose()


def create_neural_engines(settings) -> list[HandwritingEngine]:
    """One engine per model in `OCR_INSTALLED_MODELS` (and the vision model, if configured).

    Checks that the packages are installed now, so a misconfigured worker fails at startup; the
    model weights themselves load on first use."""
    engines = []
    if "trocr" in settings.installed_models:
        TrOCRRecognizer.check_installed()
        engines.append(HandwritingEngine(settings, TrOCRRecognizer(settings.trocr_model)))
    if "doctr" in settings.installed_models:
        DocTRRecognizer.check_installed()
        engines.append(HandwritingEngine(settings, DocTRRecognizer()))
    if "easyocr" in settings.installed_models:
        EasyOCRRecognizer.check_installed()
        engines.append(HandwritingEngine(settings, EasyOCRRecognizer()))
    vision = create_handwriting_engine(settings)
    if vision is not None:
        engines.append(vision)
    return engines
