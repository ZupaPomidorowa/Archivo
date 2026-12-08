"""The engine chain, timed-out pages, retries, and system errors (no OCR tools needed)."""

import asyncio
import errno
from pathlib import Path
from uuid import uuid4

import pytest
from pypdf import PdfReader

from app.services.processing_results import ClaimedJob, DocumentResult, PageResult
from app.worker import preprocessing
from app.worker.engines import EngineResult, RotatedPage, render_dpi, replace_pages
from app.worker.errors import EngineFailed, PermanentError, TransientError
from app.worker.ocr import OcrProcessor
from app.worker.retry import RetryingProcessor
from tests.ocr_fixtures import image_bytes, render_page, text_pdf


def claimed():
    return ClaimedJob(uuid4(), uuid4(), uuid4(), "key", "application/pdf", None, ())


class FakeEngine:
    """Returns `outcome(request, workdir)` or raises it; records the pages it was asked for."""

    model_id = "tesseract"

    def __init__(self, name, outcome):
        self.name, self.outcome, self.requests = name, outcome, []

    async def run(self, request, workdir, progress):
        self.requests.append(request.pages)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        workdir.mkdir(parents=True)
        return self.outcome(request, workdir)


def recognized(text="recognized", confidence=0.9, timed_out=(), pdf=None):
    def outcome(request, workdir):
        return EngineResult(
            {page: "" if page in timed_out else f"{text} {page}" for page in request.pages},
            {page: None if page in timed_out else confidence for page in request.pages},
            pdf(workdir) if pdf else None,
            tuple(timed_out),
        )

    return outcome


@pytest.fixture
def process(tmp_path, settings):
    def run(engines, data=None):
        workdir = tmp_path / uuid4().hex
        workdir.mkdir()
        source = workdir / "original"
        source.write_bytes(data or text_pdf(["", "", ""]))
        processor = OcrProcessor(settings, engines)
        return asyncio.run(processor.process(claimed(), source, workdir, lambda _: None))

    return run


def texts(result):
    return [page.text for page in result.pages]


def test_next_engine_runs_when_one_fails(process, caplog):
    caplog.set_level("INFO", logger="ocr.worker")
    first = FakeEngine("first", EngineFailed())
    second = FakeEngine("second", recognized("second"))
    result = process([first, second])
    assert texts(result) == ["second 1", "second 2", "second 3"]
    assert first.requests == second.requests == [(1, 2, 3)]
    assert "ocr_engine_failed" in caplog.text and "ocr_fallback_used" in caplog.text


def test_all_engines_failing_is_an_ocr_failure(process):
    engines = [FakeEngine(name, EngineFailed()) for name in ("a", "b", "c")]
    with pytest.raises(PermanentError) as error:
        process(engines)
    assert error.value.code == "ocr_failed"
    assert all(engine.requests for engine in engines)


@pytest.mark.parametrize("failure", [PermanentError("invalid_document"), TransientError()])
def test_permanent_and_transient_errors_skip_the_fallbacks(process, failure):
    fallback = FakeEngine("fallback", recognized())
    with pytest.raises(type(failure)):
        process([FakeEngine("first", failure), fallback])
    assert fallback.requests == []


def one_page_pdf(text):
    def write(workdir):
        path = workdir / f"{uuid4().hex}.pdf"
        path.write_bytes(text_pdf([text]))
        return path

    return write


def three_page_pdf(workdir):
    path = workdir / "searchable.pdf"
    path.write_bytes(text_pdf(["Page one text", "Page two missing", "Page three text"]))
    return path


def test_timed_out_pages_are_recognized_by_the_last_engine(process):
    def fallback(request, workdir):
        page_pdf = one_page_pdf("Recovered page two")(workdir)
        return EngineResult({2: "recovered 2"}, {2: 0.7}, None, page_pdfs={2: page_pdf})

    first = FakeEngine("ocrmypdf", recognized(timed_out=(2,), pdf=three_page_pdf))
    last = FakeEngine("tesseract", fallback)
    result = process([first, FakeEngine("safe", EngineFailed()), last])
    assert last.requests == [(2,)]
    assert texts(result) == ["recognized 1", "recovered 2", "recognized 3"]
    assert [page.confidence for page in result.pages] == [0.9, 0.7, 0.9]
    pages = PdfReader(result.searchable_pdf).pages
    assert [page.extract_text().strip() for page in pages] == [
        "Page one text",
        "Recovered page two",
        "Page three text",
    ]


def test_timed_out_pages_that_fail_again_fail_the_document(process):
    first = FakeEngine("ocrmypdf", recognized(timed_out=(2,)))
    with pytest.raises(PermanentError) as error:
        process([first, FakeEngine("tesseract", EngineFailed())])
    assert error.value.code == "ocr_failed"


def test_last_engine_cannot_recover_its_own_timeouts(process):
    with pytest.raises(PermanentError):
        process([FakeEngine("tesseract", recognized(timed_out=(1,)))])


def test_unmergeable_pages_complete_with_text_only(process):
    def broken_fallback(request, workdir):
        bad = workdir / "bad.pdf"
        bad.write_bytes(b"not a pdf")
        return EngineResult({2: "recovered 2"}, {2: 0.7}, None, page_pdfs={2: bad})

    first = FakeEngine("ocrmypdf", recognized(timed_out=(2,), pdf=three_page_pdf))
    result = process([first, FakeEngine("tesseract", broken_fallback)])
    assert result.searchable_pdf is None and texts(result)[1] == "recovered 2"


def test_replace_pages_keeps_untouched_pages(tmp_path):
    base, replacement = tmp_path / "base.pdf", tmp_path / "two.pdf"
    base.write_bytes(text_pdf(["one", "two", "three"]))
    replacement.write_bytes(text_pdf(["TWO"]))
    merged = replace_pages(base, {2: replacement}, tmp_path / "out.pdf")
    pages = PdfReader(merged).pages
    assert [page.extract_text().strip() for page in pages] == ["one", "TWO", "three"]


@pytest.mark.parametrize(
    ("size", "max_pixels", "expected"),
    [
        ((595, 842), 20_000_000, 300),  # A4 renders at 300 DPI (about 8.7 MP).
        ((2384, 3370), 20_000_000, 113),  # A0 would be 140 MP at 300 DPI.
        ((595, 842), 1, 1),
    ],
)
def test_fallback_render_dpi_respects_the_pixel_limit(size, max_pixels, expected):
    assert render_dpi(*size, max_pixels) == expected


# Retries (Decorator) ---------------------------------------------------------------------


class Flaky:
    def __init__(self, failures):
        self.failures, self.folders = list(failures), []

    async def process(self, job, source, workdir, report):
        self.folders.append(workdir)
        assert workdir.is_dir() and not any(workdir.iterdir())  # A fresh folder each time.
        (workdir / "scratch").write_text("x")
        if self.failures:
            raise self.failures.pop(0)
        return DocumentResult((PageResult(1, "done"),))


def retry(inner, tmp_path, delays=(0, 0)):
    return asyncio.run(
        RetryingProcessor(inner, delays).process(claimed(), tmp_path, tmp_path, lambda _: None)
    )


def test_transient_errors_are_retried(tmp_path, caplog):
    inner = Flaky([TransientError(), MemoryError()])
    assert retry(inner, tmp_path).pages[0].text == "done"
    assert [folder.name for folder in inner.folders] == ["attempt-1", "attempt-2", "attempt-3"]
    assert not inner.folders[0].exists()  # Failed attempts are cleaned up.
    assert caplog.text.count("job_transient_error") == 2


def test_retries_give_up_after_two_delays(tmp_path):
    inner = Flaky([TransientError()] * 3)
    with pytest.raises(TransientError):
        retry(inner, tmp_path)
    assert len(inner.folders) == 3


def test_permanent_errors_are_not_retried(tmp_path):
    inner = Flaky([PermanentError("invalid_document")])
    with pytest.raises(PermanentError):
        retry(inner, tmp_path)
    assert len(inner.folders) == 1


def test_default_delays_are_five_then_twenty_seconds():
    assert RetryingProcessor(None).delays == (5.0, 20.0)


def test_waiting_for_a_retry_can_be_cancelled(tmp_path):
    async def scenario():
        processor = RetryingProcessor(Flaky([TransientError()]), delays=(60,))
        task = asyncio.create_task(processor.process(claimed(), tmp_path, tmp_path, lambda _: None))
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)

    asyncio.run(scenario())


# System errors during preprocessing ------------------------------------------------------


@pytest.fixture
def convert(tmp_path, settings, monkeypatch):
    def run(error):
        def fail(*args, **kwargs):
            raise error

        monkeypatch.setattr(preprocessing.img2pdf, "convert", fail)
        source = tmp_path / "original"
        source.write_bytes(image_bytes(render_page("x", size=(200, 300)), "PNG"))
        return preprocessing.prepare(source, tmp_path, settings)

    return run


def test_full_disk_is_not_blamed_on_the_document(convert, caplog):
    with pytest.raises(PermanentError) as error:
        convert(OSError(errno.ENOSPC, "No space left on device"))
    assert error.value.code == "processing_failed"
    assert "worker_system_error errno=ENOSPC" in caplog.text


@pytest.mark.parametrize("error", [MemoryError(), OSError(errno.ENOMEM, "Cannot allocate")])
def test_memory_shortage_is_transient(convert, error):
    with pytest.raises(TransientError):
        convert(error)


def test_decoder_errors_are_still_invalid_documents(convert):
    with pytest.raises(PermanentError) as error:
        convert(OSError("image file is truncated"))
    assert error.value.code == "invalid_document"


def test_engine_failed_is_internal(tmp_path):
    # Never stored: the processor turns it into ocr_failed after the last engine.
    assert not issubclass(EngineFailed, (PermanentError, TransientError))
    assert Path(tmp_path).is_dir()


# Rotation retry for low-confidence pages ---------------------------------------------------


class FakeRotator:
    def __init__(self, outcome):
        self.outcome, self.calls = outcome, []

    async def best_rotation(self, request, number, baseline, workdir):
        self.calls.append((number, baseline))
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        if self.outcome is None:
            return None
        workdir.mkdir(parents=True)
        pdf = workdir / "turned.pdf"
        pdf.write_bytes(text_pdf([f"Turned page {number}"]))
        return RotatedPage(90, f"turned {number}", self.outcome, pdf)


@pytest.fixture
def process_rotating(tmp_path, settings):
    def run(engines, rotator):
        workdir = tmp_path / uuid4().hex
        workdir.mkdir()
        source = workdir / "original"
        source.write_bytes(text_pdf(["", "", ""]))
        processor = OcrProcessor(settings, engines, rotator=rotator)
        return asyncio.run(processor.process(claimed(), source, workdir, lambda _: None))

    return run


def low_confidence_pages(request, workdir):
    confidences = {1: 0.95, 2: 0.6, 3: None}
    return EngineResult(
        {page: f"read {page}" for page in request.pages},
        confidences,
        three_page_pdf(workdir),
    )


def test_only_low_confidence_pages_are_tried_turned(process_rotating, caplog):
    caplog.set_level("INFO", logger="ocr.worker")
    rotator = FakeRotator(0.93)
    result = process_rotating([FakeEngine("ocrmypdf", low_confidence_pages)], rotator)
    assert rotator.calls == [(2, 0.6)]  # Not page 1 (confident) or page 3 (no words).
    assert texts(result) == ["read 1", "turned 2", "read 3"]
    assert [page.confidence for page in result.pages] == [0.95, 0.93, None]
    pages = PdfReader(result.searchable_pdf).pages
    assert pages[1].extract_text().strip() == "Turned page 2"
    assert "ocr_page_rotated" in caplog.text and "angle=90" in caplog.text


@pytest.mark.parametrize("outcome", [None, EngineFailed()])
def test_pages_stay_as_read_when_turning_does_not_help(process_rotating, outcome):
    result = process_rotating([FakeEngine("ocrmypdf", low_confidence_pages)], FakeRotator(outcome))
    assert texts(result) == ["read 1", "read 2", "read 3"]
    assert result.pages[1].confidence == 0.6


def test_rotation_retry_is_off_for_custom_engine_chains(settings):
    assert OcrProcessor(settings, [FakeEngine("x", EngineFailed())]).rotator is None
    assert OcrProcessor(settings).rotator is not None
