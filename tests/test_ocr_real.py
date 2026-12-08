"""The production OCR processor with the real ocrmypdf and Tesseract (marker `ocr`).

Skipped automatically when the tools or the eng/deu/pol/osd language packs are missing. Every
fixture is rendered with Pillow at test time.
"""

import asyncio
import importlib.util
import io
import os
from pathlib import Path
from uuid import uuid4

import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter

from app.services.processing_results import ClaimedJob
from app.worker.errors import PermanentError, TransientError
from app.worker.ocr import OcrProcessor
from app.worker.preprocessing import EXIF_ORIENTATION
from app.worker.processor import create_processor
from app.worker.retry import RetryingProcessor
from tests.ocr_fixtures import ENGLISH, GERMAN, POLISH, image_bytes, render_page, text_pdf

pytestmark = pytest.mark.ocr


@pytest.fixture
def ocr_settings(settings):
    settings.supported_ocr_languages = ["eng", "deu", "pol"]
    return settings


@pytest.fixture
def process(tmp_path, ocr_settings):
    def run(data: bytes, languages=(), processor=None):
        workdir = tmp_path / uuid4().hex
        workdir.mkdir()
        source = workdir / "original"
        source.write_bytes(data)
        job = ClaimedJob(uuid4(), uuid4(), uuid4(), "key", "x", None, tuple(languages))
        progress = []
        result = asyncio.run(
            (processor or OcrProcessor(ocr_settings)).process(job, source, workdir, progress.append)
        )
        return result, progress

    return run


def words(text):
    return set(text.lower().replace(".", " ").replace(",", " ").split())


def test_processor_starts_with_installed_tools(ocr_settings):
    processor = create_processor(ocr_settings)
    assert isinstance(processor, RetryingProcessor) and isinstance(processor.inner, OcrProcessor)


def test_scanned_english_page(process):
    result, progress = process(image_bytes(render_page(ENGLISH), "PNG", dpi=(150, 150)))
    (page,) = result.pages
    assert {"invoice", "heating", "thirty"} <= words(page.text)
    assert page.language == "eng" and page.confidence > 0.8
    assert progress[0] == 15 and progress[-1] == 95 and progress == sorted(progress)
    searchable = PdfReader(result.searchable_pdf)
    assert "invoice" in searchable.pages[0].extract_text().lower()


def test_exif_rotated_phone_photo(process):
    sideways = render_page(ENGLISH).convert("RGB").rotate(90, expand=True)
    exif = Image.Exif()
    exif[EXIF_ORIENTATION] = 6
    result, _ = process(image_bytes(sideways, "JPEG", quality=92, exif=exif))
    assert {"invoice", "heating"} <= words(result.pages[0].text)


def test_rotated_scan_without_exif_is_turned_upright(process):
    sideways = render_page(ENGLISH).rotate(90, expand=True)
    result, _ = process(image_bytes(sideways, "PNG", dpi=(150, 150)))
    assert {"invoice", "heating"} <= words(result.pages[0].text)


@pytest.mark.parametrize(
    ("text", "language", "expected"),
    [(GERMAN, "deu", {"rechnung", "heizung"}), (POLISH, "pol", {"faktura", "ogrzewania"})],
)
def test_german_and_polish_pages(process, text, language, expected):
    result, _ = process(image_bytes(render_page(text), "PNG", dpi=(150, 150)))
    (page,) = result.pages
    assert page.language == language
    assert expected <= words(page.text)


def test_selected_language_is_used(process):
    result, _ = process(image_bytes(render_page(GERMAN), "PNG", dpi=(150, 150)), ["deu"])
    assert result.pages[0].language == "deu"


def test_multi_page_tiff(process):
    frames = [render_page(ENGLISH), render_page(GERMAN)]
    buffer = io.BytesIO()
    frames[0].save(buffer, "TIFF", save_all=True, append_images=frames[1:], dpi=(150, 150))
    result, _ = process(buffer.getvalue())
    assert [page.language for page in result.pages] == ["eng", "deu"]
    assert len(PdfReader(result.searchable_pdf).pages) == 2


def test_pdf_with_text_layer_is_not_ocrd(process):
    result, _ = process(text_pdf([ENGLISH]))
    (page,) = result.pages
    assert page.confidence is None and page.language == "eng"
    assert page.text.startswith("The invoice for the repair")
    assert result.searchable_pdf is None


def test_mixed_pdf_ocrs_only_the_scanned_page(process):
    scan = io.BytesIO()
    render_page(GERMAN).save(scan, "PDF", resolution=150)
    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(text_pdf([ENGLISH]))))
    writer.append(PdfReader(scan))
    combined = io.BytesIO()
    writer.write(combined)
    result, _ = process(combined.getvalue())
    first, second = result.pages
    assert first.confidence is None and first.text.startswith("The invoice for the repair")
    assert second.confidence > 0.8 and second.language == "deu"
    pages = PdfReader(result.searchable_pdf).pages
    assert "invoice" in pages[0].extract_text().lower()
    assert "rechnung" in pages[1].extract_text().lower()


def test_blank_page_has_no_text_or_confidence(process):
    result, _ = process(image_bytes(Image.new("L", (1240, 1754), 255), "PNG", dpi=(150, 150)))
    (page,) = result.pages
    assert (page.text, page.language, page.confidence) == ("", None, None)


def test_corrupt_file_is_an_invalid_document(process):
    data = image_bytes(render_page(ENGLISH), "PNG")
    with pytest.raises(PermanentError) as error:
        process(data[: len(data) // 2])
    assert error.value.code == "invalid_document"


# Failures and fallbacks, with a stub `ocrmypdf` first on PATH --------------------


@pytest.fixture
def stub_ocrmypdf(tmp_path, monkeypatch):
    """Replace ocrmypdf with a shell script that logs each call; Tesseract stays real."""

    def install(body: str) -> Path:
        calls = tmp_path / "calls"
        folder = tmp_path / "stub-bin"
        folder.mkdir()
        script = folder / "ocrmypdf"
        script.write_text(f"#!/bin/sh\necho run >> '{calls}'\n" + body)
        script.chmod(0o755)
        monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
        return calls

    return install


def mixed_pdf(*scanned):
    """A text-layer English page followed by scanned pages."""
    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(text_pdf([ENGLISH]))))
    for text in scanned:
        scan = io.BytesIO()
        render_page(text).save(scan, "PDF", resolution=150)
        writer.append(PdfReader(scan))
    combined = io.BytesIO()
    writer.write(combined)
    return combined.getvalue()


def test_crashing_ocrmypdf_falls_back_to_tesseract(process, stub_ocrmypdf, caplog):
    calls = stub_ocrmypdf("exit 7\n")
    result, progress = process(mixed_pdf(GERMAN))
    assert calls.read_text().count("run") == 2  # Normal, then safe mode.
    first, second = result.pages
    assert first.confidence is None and first.text.startswith("The invoice for the repair")
    assert second.language == "deu" and second.confidence > 0.8
    assert {"rechnung", "heizung"} <= words(second.text)
    pages = PdfReader(result.searchable_pdf).pages
    assert "invoice" in pages[0].extract_text().lower()
    assert "rechnung" in pages[1].extract_text().lower()
    assert progress == sorted(progress) and progress[-1] == 95
    assert caplog.text.count("ocr_engine_failed") == 2


def test_hanging_ocrmypdf_is_killed_and_falls_back(process, stub_ocrmypdf, ocr_settings):
    ocr_settings.worker_job_timeout_seconds = 3  # ocrmypdf gets a third: 1 s per run.
    stub_ocrmypdf("exec sleep 60\n")
    result, _ = process(image_bytes(render_page(ENGLISH), "PNG", dpi=(150, 150)))
    assert {"invoice", "heating"} <= words(result.pages[0].text)
    assert result.searchable_pdf is not None


def test_page_tesseract_timed_out_on_is_recovered(process, stub_ocrmypdf):
    # Like ocrmypdf after --tesseract-timeout: exit 0, "[skipped page]", no text in the PDF.
    stub_ocrmypdf(
        'for arg; do [ "$prev" = "--sidecar" ] && sidecar=$arg; prev=$arg; '
        "input=$output; output=$arg; done\n"
        'printf "[skipped page]" > "$sidecar"\ncp "$input" "$output"\n'
    )
    result, _ = process(image_bytes(render_page(ENGLISH), "PNG", dpi=(150, 150)))
    (page,) = result.pages
    assert {"invoice", "heating"} <= words(page.text) and page.confidence > 0.8
    assert "invoice" in PdfReader(result.searchable_pdf).pages[0].extract_text().lower()


def test_killed_ocrmypdf_is_retried_then_fails(process, stub_ocrmypdf, ocr_settings):
    calls = stub_ocrmypdf("kill -9 $$\n")
    processor = RetryingProcessor(OcrProcessor(ocr_settings), delays=(0, 0))
    with pytest.raises(TransientError):
        process(image_bytes(render_page(ENGLISH), "PNG"), processor=processor)
    assert calls.read_text().count("run") == 3


def test_missing_language_pack_fails_cleanly(process, ocr_settings):
    ocr_settings.supported_ocr_languages = ["eng", "xyz"]  # Not installed.
    with pytest.raises(PermanentError) as error:
        process(image_bytes(render_page(ENGLISH), "PNG"), languages=["xyz"])
    assert error.value.code in {"processing_failed", "ocr_failed"}


def test_sideways_photo_with_weak_orientation_signal_is_read_upright(process, caplog):
    # The demo receipt: Tesseract's orientation check is right but unsure (about 2),
    # below the rotation threshold, so the low-confidence page is retried turned.
    caplog.set_level("INFO", logger="ocr.worker")
    path = Path(__file__).resolve().parents[0] / "make_demo_files.py"
    spec = importlib.util.spec_from_file_location("demo_files", path)
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    result, _ = process(demo.DOCUMENTS["pharmacy receipt.jpg"])
    (page,) = result.pages
    assert {"ibuprofen", "total"} <= words(page.text) and page.confidence > 0.85
    assert "ocr_page_rotated" in caplog.text
    assert "ibuprofen" in PdfReader(result.searchable_pdf).pages[0].extract_text().lower()


def test_confident_pages_are_not_retried(process, caplog):
    caplog.set_level("INFO", logger="ocr.worker")
    process(image_bytes(render_page(ENGLISH), "PNG", dpi=(150, 150)))
    assert "ocr_rotation" not in caplog.text and "ocr_page_rotated" not in caplog.text
