import io

import pytest
from PIL import Image
from pypdf import PdfReader

from app.services.exports import combined_pdf, join_text, page_text
from tests.ocr_fixtures import text_pdf


def test_text_uses_corrections_and_marks_pages():
    class Page:
        def __init__(self, ocr, corrected=None):
            self.ocr_text, self.corrected_text = ocr, corrected

    assert page_text(Page("ocr", "fixed")) == "fixed"
    assert page_text(Page("ocr", "")) == ""  # An emptied page stays empty.
    assert page_text(Page("ocr")) == "ocr"
    assert join_text(["only"]) == "only"
    assert join_text(["a", "b"]) == "--- Page 1 ---\na\n\n--- Page 2 ---\nb"


def image_bytes(format_):
    out = io.BytesIO()
    Image.new("RGB", (300, 200), "white").save(out, format=format_)
    return out.getvalue()


def test_combined_pdf_puts_each_text_page_after_its_original_page():
    original = text_pdf(["first page", "second page"])
    result = PdfReader(io.BytesIO(combined_pdf(original, "application/pdf", ["one", "two"])))
    assert len(result.pages) == 4
    assert "first page" in result.pages[0].extract_text()
    assert "one" in result.pages[1].extract_text()
    assert "second page" in result.pages[2].extract_text()
    assert "two" in result.pages[3].extract_text()


@pytest.mark.parametrize(
    ("format_", "media_type"),
    [("JPEG", "image/jpeg"), ("PNG", "image/png"), ("WEBP", "image/webp"), ("TIFF", "image/tiff")],
)
def test_combined_pdf_from_images(format_, media_type):
    pdf = combined_pdf(image_bytes(format_), media_type, ["Zażółć gęślą jaźń"])
    pages = PdfReader(io.BytesIO(pdf)).pages
    assert len(pages) == 2
    assert "Page 1" in pages[1].extract_text()


def test_missing_text_gives_an_empty_text_page():
    pdf = combined_pdf(text_pdf(["a", "b"]), "application/pdf", ["only the first"])
    pages = PdfReader(io.BytesIO(pdf)).pages
    assert len(pages) == 4 and "(No text)" in pages[3].extract_text()
