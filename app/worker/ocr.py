"""The production `DocumentProcessor`: preprocessing, text-layer detection, and OCR engines.

- Pages that already have a usable text layer keep it; only the others are OCR'd, so
  `OCR_TEXT_LAYER_MIN_CHARS` decides, not ocrmypdf.
- OCR engines are tried in order (`app/worker/engines.py`) until one succeeds; if all fail,
  the job fails with `ocr_failed`.
- Pages ocrmypdf gave up on (its per-page timeout) are recognized again by the last engine,
  and their pages are swapped into the searchable PDF.
- If no searchable PDF can be produced, the job still completes with page text.
- Neural models (`app/worker/handwriting.py`): the job's `ocr_mode` and the models the user
  switched on pick the reader. "printed" uses Tesseract, or docTR/EasyOCR when Tesseract is off;
  "llm" reads every page with the uploader's Auto-LLM model (their OpenRouter key);
  "handwritten" uses a handwriting engine (TrOCR or the vision model) only; "auto" reads with
  Tesseract first and sends pages it is unsure about (confidence below
  `OCR_HANDWRITING_THRESHOLD`, after the rotation retry) to the handwriting engine, if any.
  "mix" reads like "auto" with local models only, then sends each page and that text to the
  job's LLM model to correct (a failed correction keeps the local text).
  Pages the neural engines read have no confidence, and a document with such pages has no
  searchable PDF, because its text layer would hold Tesseract's guesses.

Transient errors are retried around the whole processor (`app/worker/retry.py`).
"""

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from app.services.processing_results import ClaimedJob, DocumentResult, PageResult
from app.worker.engines import (
    EngineResult,
    NeuralEngine,
    OcrEngine,
    OcrmypdfEngine,
    OcrRequest,
    Rotator,
    TesseractEngine,
    replace_pages,
)
from app.worker.errors import EngineFailed, PermanentError
from app.worker.handwriting import close_engines, create_openrouter_engines
from app.worker.language import detect_language
from app.worker.page_text import text_layer_pages
from app.worker.plans import ReadingPlan, plan_reading
from app.worker.preprocessing import prepare, prepare_enhanced_image

logger = logging.getLogger("ocr.worker")

PROGRESS_PREPARED = 15
PROGRESS_OCR_START = 20
PROGRESS_OCR_END = 70
PROGRESS_SAVING = 95
# OCR'd pages below this confidence are tried turned (see `_retry_rotations`).
LOW_CONFIDENCE = 0.75


def ocr_languages(job: ClaimedJob, supported: Sequence[str]) -> list[str]:
    """The job's selected languages, or all supported ones; never an uninstalled language."""
    selected = [code for code in job.ocr_languages if code in supported]
    return selected or list(supported)


def default_engines(settings, tesseract: TesseractEngine) -> list[OcrEngine]:
    return [OcrmypdfEngine(settings), OcrmypdfEngine(settings, safe=True), tesseract]


@dataclass
class Reading:
    """What was read from a document so far: text per page, the confidence and the model that
    read it where there is one, and the searchable PDF if the reader made one."""

    texts: dict[int, str]
    confidences: dict[int, float | None] = field(default_factory=dict)
    searchable: Path | None = None
    models: dict[int, str] = field(default_factory=dict)


class OcrProcessor:
    def __init__(
        self,
        settings,
        engines: Sequence[OcrEngine] | None = None,
        rotator: Rotator | None = None,
        neural: Sequence[NeuralEngine] = (),
        fallback: OcrEngine | None = None,
    ):
        """`engines` read print, in order. `rotator` retries low-confidence pages turned.
        `fallback` reads the pages an engine timed out on (default: the last engine).
        Without `engines`, Tesseract is the last engine, the rotator and the fallback."""
        self.settings = settings
        self.neural = list(neural)
        if engines is None:
            tesseract = TesseractEngine(settings)
            engines = default_engines(settings, tesseract)
            rotator = rotator or tesseract
            fallback = fallback or tesseract
        self.engines = list(engines)
        self.rotator = rotator
        self.fallback = fallback if fallback is not None else (engines[-1] if engines else None)

    async def process(self, job: ClaimedJob, source: Path, workdir: Path, report) -> DocumentResult:
        # Planning chooses local readers first for Auto and Handwritten, with LLM fallback.
        llm_engines = create_openrouter_engines(self.settings, job)
        try:
            return await self._process(job, source, workdir, report, [*llm_engines, *self.neural])
        finally:
            await close_engines(llm_engines)

    async def _process(self, job, source: Path, workdir: Path, report, neural) -> DocumentResult:
        settings = self.settings
        prepared = await asyncio.to_thread(
            prepare, source, workdir, settings, bool(job.ocr_preprocess)
        )
        report(PROGRESS_PREPARED)
        languages = ocr_languages(job, settings.supported_ocr_languages)

        text_pages = {}
        if not prepared.from_image:
            text_pages = await asyncio.to_thread(
                text_layer_pages, prepared.pdf, settings.text_layer_min_chars
            )
        ocr_pages = [n for n in range(1, prepared.page_count + 1) if n not in text_pages]

        reading = Reading(dict(text_pages))
        if ocr_pages:
            request = OcrRequest(
                job.job_id,
                prepared.pdf,
                prepared.page_count,
                tuple(ocr_pages),
                tuple(languages),
                job.ocr_preprocess,
            )

            def progress(fraction):
                span = PROGRESS_OCR_END - PROGRESS_OCR_START
                report(PROGRESS_OCR_START + int(span * fraction))

            report(PROGRESS_OCR_START)
            image_source = source if prepared.from_image else None
            reading = await self._read_pages(
                job, request, workdir, progress, neural, image_source, reading
            )
            report(PROGRESS_OCR_END)
        texts, confidences, searchable = reading.texts, reading.confidences, reading.searchable

        pages = tuple(
            PageResult(
                page_number=number,
                text=texts[number],
                language=detect_language(texts[number], languages),
                confidence=confidences.get(number),
                ocr_model=reading.models.get(number),
            )
            for number in range(1, prepared.page_count + 1)
        )
        report(PROGRESS_SAVING)
        logger.info(
            "ocr_finished job_id=%s pages=%s ocr_pages=%s text_layer_pages=%s searchable_pdf=%s",
            job.job_id,
            prepared.page_count,
            len(ocr_pages),
            len(text_pages),
            searchable is not None,
        )
        return DocumentResult(pages, searchable)

    async def _read_pages(
        self, job, request: OcrRequest, workdir, progress, neural, image_source, reading: "Reading"
    ) -> "Reading":
        """Run the job's reading plan on the pages that need OCR; for Auto-mix, then correct."""
        plan = self._plan(job, neural)
        if plan.kind == "none":
            logger.warning("no_ocr_model_allowed job_id=%s", job.job_id)
            raise PermanentError("ocr_failed")
        pages = request.pages
        if plan.kind == "neural":
            result, model_id = await self._read_neural(plan.candidates, request, workdir, progress)
            handwritten, models = set(pages), {page: model_id for page in pages}
        else:
            result, model_id = await self._recognize(request, workdir, progress)
            models = {page: model_id for page in pages}
            handwritten, rotations = set(), {}
            if request.preprocess:
                result, rotations = await self._retry_rotations(request, result, workdir)
            if plan.kind == "auto":
                result, handwritten, model_id = await self._auto_handwriting(
                    plan.candidates, request, result, workdir, image_source, rotations
                )
                models.update({page: model_id for page in handwritten})
        if handwritten:  # Pages a neural reader read have no text layer worth keeping.
            result = EngineResult(result.texts, result.confidences, None)
        reading.texts.update(result.texts)
        reading.confidences, reading.searchable = result.confidences, result.searchable_pdf
        reading.models.update(models)
        if job.ocr_mode == "mix":
            await self._apply_correction(reading, neural, request, workdir)
        return reading

    async def _apply_correction(self, reading: "Reading", neural, request, workdir) -> None:
        """Auto-mix: replace the local text with what the job's LLM corrected it to."""
        engine = self._corrector(neural)
        corrected = await self._correct(neural, request, reading.texts, workdir)
        for page, text in corrected.items():
            reading.texts[page] = text
            reading.confidences.pop(page, None)  # The local confidence no longer describes it.
            reading.models[page] = f"{reading.models[page]}+{engine.model_id}"
        if corrected:
            reading.searchable = None  # Its text layer would still hold the uncorrected text.

    def _plan(self, job: ClaimedJob, neural) -> ReadingPlan:
        """Which readers may run for this job; see `app/worker/plans.py`."""
        return plan_reading(job, neural)

    @staticmethod
    def _corrector(neural):
        return next((e for e in neural if e.is_llm), None)

    async def _correct(self, neural, request: OcrRequest, texts, workdir: Path) -> dict[int, str]:
        """Page number -> text the job's LLM corrected from the local reader's text. A failure,
        or an LLM that is not available, leaves the local text as it is."""
        engine = self._corrector(neural)
        if engine is None:
            logger.warning("mix_without_llm job_id=%s", request.job_id)
            return {}
        pages = tuple(page for page in request.pages if page in texts)
        drafts = {page: texts[page] for page in pages}
        try:
            read = await engine.run(
                replace(request, pages=pages, drafts=drafts), workdir / "correction", lambda _: None
            )
        except EngineFailed:
            logger.warning("mix_correction_failed job_id=%s engine=%s", request.job_id, engine.name)
            return {}
        return {page: text for page, text in read.texts.items() if text.strip()}

    async def _run_limited(self, engine, later, request, workdir: Path, progress):
        """Run one reader. A local model that is still reading after `handwriting_local_seconds`
        is stopped when an LLM is waiting behind it; with no LLM it is left to finish."""
        run = engine.run(request, workdir / engine.name, progress)
        if engine.is_llm or not any(e.is_llm for e in later):
            return await run
        try:
            return await asyncio.wait_for(run, self.settings.handwriting_local_seconds)
        except TimeoutError:
            logger.warning(
                "local_engine_too_slow job_id=%s engine=%s seconds=%s",
                request.job_id,
                engine.name,
                self.settings.handwriting_local_seconds,
            )
            engine.abort()
            raise EngineFailed() from None

    async def _read_neural(self, candidates, request: OcrRequest, workdir: Path, progress):
        """Try allowed readers in order; fail only after every reader fails."""
        for index, engine in enumerate(candidates):
            try:
                result = await self._run_limited(
                    engine, candidates[index + 1 :], request, workdir, progress
                )
                return result, engine.model_id
            except EngineFailed:
                logger.warning(
                    "neural_engine_failed job_id=%s engine=%s", request.job_id, engine.name
                )
        raise PermanentError("ocr_failed")

    async def _auto_handwriting(
        self,
        candidates,
        request,
        result: EngineResult,
        workdir,
        image_source: Path | None = None,
        rotations: dict[int, int] | None = None,
    ):
        """In auto mode, re-read the pages Tesseract was unsure about as handwriting.

        Returns the (possibly updated) result and the set of pages the engine read.
        A failure keeps Tesseract's text: auto mode never makes a job fail by trying.
        """
        if not candidates:
            return result, set(), None
        threshold = self.settings.handwriting_threshold
        weak = [
            page
            for page in request.pages
            if result.confidences.get(page) is not None and result.confidences[page] < threshold
        ][: self.settings.handwriting_max_pages]
        if not weak:
            return result, set(), None
        enhanced = (
            await asyncio.to_thread(prepare_enhanced_image, image_source, workdir)
            if request.preprocess and image_source is not None
            else None
        )
        retry = replace(
            request,
            pdf=enhanced or request.pdf,
            pages=tuple(weak),
            page_rotations=rotations or {},
        )
        for index, engine in enumerate(candidates):
            try:
                read = await self._run_limited(
                    engine, candidates[index + 1 :], retry, workdir, lambda _: None
                )
                # TrOCR can return a few repeated digits after a full photographed page is
                # compressed into its line-sized input. Keep looking when Tesseract saw much
                # more text on that page, even though its confidence was low.
                if engine.model_id == "trocr" and any(
                    sum(char.isalpha() for char in result.texts.get(page, "")) >= 20
                    and sum(char.isalpha() for char in read.texts.get(page, ""))
                    < max(3, sum(char.isalpha() for char in result.texts[page]) // 5)
                    for page in weak
                ):
                    logger.warning(
                        "handwriting_auto_sparse job_id=%s engine=%s", request.job_id, engine.name
                    )
                    continue
                break
            except EngineFailed:
                logger.warning(
                    "handwriting_auto_failed job_id=%s engine=%s pages=%s",
                    request.job_id,
                    engine.name,
                    len(weak),
                )
        else:
            return result, set(), None
        texts = {**result.texts, **{page: text for page, text in read.texts.items() if text}}
        confidences = dict(result.confidences)
        used = {page for page in weak if read.texts.get(page)}
        for page in used:
            confidences.pop(page, None)
        logger.info("handwriting_auto_used job_id=%s pages=%s", request.job_id, len(used))
        return EngineResult(texts, confidences, result.searchable_pdf), used, engine.model_id

    async def _recognize(self, request: OcrRequest, workdir: Path, progress):
        for position, engine in enumerate(self.engines):
            try:
                result = await engine.run(request, workdir / engine.name, progress)
            except EngineFailed:
                logger.warning("ocr_engine_failed job_id=%s engine=%s", request.job_id, engine.name)
                continue
            if position:
                logger.info("ocr_fallback_used job_id=%s engine=%s", request.job_id, engine.name)
            if result.timed_out:
                result = await self._recover(request, result, engine, workdir)
            return result, engine.model_id
        logger.warning("ocr_all_engines_failed job_id=%s", request.job_id)
        raise PermanentError("ocr_failed")

    async def _retry_rotations(self, request, result: EngineResult, workdir):
        """Read low-confidence pages again turned 90/180/270 degrees; keep a turn only if it is
        clearly better. Catches sideways or upside-down pages whose orientation Tesseract could
        not detect confidently enough for ocrmypdf to rotate them."""
        if self.rotator is None:
            return result, {}
        low = [
            page
            for page in request.pages
            if result.confidences.get(page) is not None
            and result.confidences[page] < LOW_CONFIDENCE
        ]
        if not low:
            return result, {}
        texts, confidences, turned, rotations = dict(result.texts), dict(result.confidences), {}, {}
        for page in low:
            try:
                better = await self.rotator.best_rotation(
                    request, page, confidences[page], workdir / "rotation" / str(page)
                )
            except EngineFailed:
                logger.warning("ocr_rotation_failed job_id=%s page=%s", request.job_id, page)
                continue
            if better is None:
                logger.info("ocr_rotation_kept job_id=%s page=%s", request.job_id, page)
                continue
            logger.info(
                "ocr_page_rotated job_id=%s page=%s angle=%s confidence=%.2f->%.2f",
                request.job_id,
                page,
                better.angle,
                confidences[page],
                better.confidence,
            )
            texts[page], confidences[page], turned[page] = (
                better.text,
                better.confidence,
                better.pdf,
            )
            rotations[page] = better.angle
        if not turned:
            return result, {}
        searchable = None
        if result.searchable_pdf is not None:
            searchable = await asyncio.to_thread(
                replace_pages, result.searchable_pdf, turned, workdir / "searchable-rotated.pdf"
            )
        return EngineResult(texts, confidences, searchable), rotations

    async def _recover(self, request, result: EngineResult, used, workdir) -> EngineResult:
        """Recognize the pages an engine timed out on with the last engine, then merge."""
        fallback = self.fallback
        logger.warning(
            "ocr_pages_timed_out job_id=%s pages=%s", request.job_id, len(result.timed_out)
        )
        if fallback is None or fallback is used:
            raise PermanentError("ocr_failed")
        retry = replace(request, pages=result.timed_out)
        try:
            recovered = await fallback.run(
                retry, workdir / f"{fallback.name}-timed-out", lambda _: None
            )
        except EngineFailed:
            logger.warning("ocr_timed_out_pages_failed job_id=%s", request.job_id)
            raise PermanentError("ocr_failed") from None
        searchable = None
        if result.searchable_pdf is not None and recovered.page_pdfs:
            searchable = await asyncio.to_thread(
                replace_pages,
                result.searchable_pdf,
                recovered.page_pdfs,
                workdir / "searchable-patched.pdf",
            )
        return EngineResult(
            {**result.texts, **recovered.texts},
            {**result.confidences, **recovered.confidences},
            searchable,
        )
