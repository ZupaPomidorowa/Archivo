"""Reading page text and confidence: PDF text layers, the ocrmypdf sidecar, and hOCR files.

Pure parsing, no subprocesses, so all of it is unit-tested without OCR tools installed.
"""

import logging
import re
from html.parser import HTMLParser
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PyPdfError

logger = logging.getLogger("ocr.worker")

SKIPPED_MARKER = re.compile(r"\[OCR skipped on page\(s\) (\d+)(?:-(\d+))?\]")
HOCR_FILE = re.compile(r"(\d+)_ocr_hocr\.hocr")
WORD_CONFIDENCE = re.compile(r"\bx_wconf\s+(-?\d+(?:\.\d+)?)")
# What ocrmypdf writes for a page whose Tesseract run hit --tesseract-timeout (exit code 0).
TIMED_OUT_PAGE = "[skipped page]"


class SidecarMismatch(ValueError):
    """The sidecar does not have one text block per OCR'd page."""


def clean_text(text: str) -> str:
    """PostgreSQL text cannot hold NUL characters; trailing blank space is meaningless."""
    return text.replace("\x00", "").replace("\f", "").rstrip()


def visible_char_count(text: str) -> int:
    return sum(not character.isspace() for character in text)


def text_layer_pages(pdf: Path, min_chars: int) -> dict[int, str]:
    """Pages with at least `min_chars` extractable, non-whitespace characters."""
    found = {}
    reader = PdfReader(pdf, strict=False)
    try:
        for number, page in enumerate(reader.pages, start=1):
            try:
                text = clean_text(page.extract_text() or "")
            except (PyPdfError, ValueError, KeyError, TypeError, RecursionError) as error:
                logger.info("text_layer_unreadable page=%s error=%s", number, type(error).__name__)
                continue
            if visible_char_count(text) >= min_chars:
                found[number] = text
    finally:
        reader.close()
    return found


def split_sidecar(
    sidecar: str, ocr_pages: list[int], page_count: int
) -> tuple[dict[int, str], list[int]]:
    """Map ocrmypdf's sidecar text to page numbers; also return the pages that timed out.

    Pages are separated by form feeds. Runs of pages that were not OCR'd appear as a single
    "[OCR skipped on page(s) 2-3]" block, so a page cursor is needed. A page whose Tesseract
    run timed out reads "[skipped page]"; it gets empty text and is listed separately.
    """
    texts, timed_out, page = {}, [], 1
    for block in sidecar.split("\f"):
        marker = SKIPPED_MARKER.fullmatch(block.strip())
        if marker:
            first, last = int(marker[1]), int(marker[2] or marker[1])
            if first != page:
                raise SidecarMismatch()
            page = last + 1
            continue
        text = clean_text(block)
        if text == TIMED_OUT_PAGE:
            timed_out.append(page)
            text = ""
        texts[page] = text
        page += 1
    if page != page_count + 1 or sorted(texts) != sorted(ocr_pages):
        raise SidecarMismatch()
    return texts, timed_out


class _WordConfidences(HTMLParser):
    """Collect `x_wconf` of every hOCR word that contains visible text."""

    def __init__(self):
        super().__init__()
        self.confidences: list[float] = []
        self._word: float | None = None
        self._depth = 0  # Span nesting inside the current word.
        self._has_text = False

    def handle_starttag(self, tag, attrs):
        if tag != "span":
            return
        if self._word is not None:
            self._depth += 1
            return
        values = dict(attrs)
        if "ocrx_word" in (values.get("class") or "").split():
            match = WORD_CONFIDENCE.search(values.get("title") or "")
            if match:
                self._word, self._depth, self._has_text = float(match[1]), 0, False

    def handle_data(self, data):
        if self._word is not None and data.strip():
            self._has_text = True

    def handle_endtag(self, tag):
        if tag != "span" or self._word is None:
            return
        if self._depth:
            self._depth -= 1
            return
        if self._has_text and self._word >= 0:
            self.confidences.append(self._word)
        self._word = None


def hocr_confidence(hocr: str) -> float | None:
    """Mean word confidence on a 0-1 scale, or None for a page without recognized words."""
    parser = _WordConfidences()
    parser.feed(hocr)
    parser.close()
    if not parser.confidences:
        return None
    mean = sum(parser.confidences) / len(parser.confidences) / 100
    return min(max(mean, 0.0), 1.0)


def tsv_confidence(tsv: str) -> float | None:
    """Mean word confidence (0-1) from Tesseract's TSV output, or None without words."""
    lines = tsv.splitlines()
    if not lines:
        return None
    header = lines[0].split("\t")
    try:
        level, conf, text = header.index("level"), header.index("conf"), header.index("text")
    except ValueError:
        return None
    scores = []
    for line in lines[1:]:
        cells = line.split("\t")
        if len(cells) <= text or cells[level] != "5" or not cells[text].strip():
            continue
        try:
            score = float(cells[conf])
        except ValueError:
            continue
        if score >= 0:
            scores.append(score)
    if not scores:
        return None
    return min(max(sum(scores) / len(scores) / 100, 0.0), 1.0)


def hocr_files(ocrmypdf_temp: Path) -> dict[int, Path]:
    """hOCR files that ocrmypdf 16 keeps (`-k`) in `$TMPDIR/ocrmypdf.io.*/`, by page number."""
    files = {}
    for path in ocrmypdf_temp.glob("ocrmypdf.io.*/*_ocr_hocr.hocr"):
        match = HOCR_FILE.fullmatch(path.name)
        if match:
            files[int(match[1])] = path
    return files


def page_confidences(ocrmypdf_temp: Path, pages: list[int]) -> tuple[dict[int, float | None], bool]:
    """Confidence per OCR'd page, and whether any page's hOCR file was missing."""
    files = hocr_files(ocrmypdf_temp)
    confidences, missing = {}, False
    for page in pages:
        path = files.get(page)
        if path is None:
            confidences[page], missing = None, True
            continue
        confidences[page] = hocr_confidence(path.read_text(encoding="utf-8", errors="replace"))
    return confidences, missing
