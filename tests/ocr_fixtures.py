"""Test documents generated on the fly (OCR tests): no binary fixtures in the repo."""

import io
import shutil
import subprocess
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ENGLISH = (
    "The invoice for the repair of the heating system is attached to this letter. Please pay "
    "the amount within thirty days. If you have any questions, you can contact our office at "
    "any time. Thank you for your order and we look forward to working with you again."
)
GERMAN = (
    "Sehr geehrte Damen und Herren, wir bedanken uns für Ihre Bestellung. Die Rechnung für "
    "die Reparatur der Heizung ist diesem Schreiben beigefügt. Bitte überweisen Sie den "
    "Betrag innerhalb von dreißig Tagen. Für Rückfragen stehen wir Ihnen gerne zur Verfügung."
)
POLISH = (
    "Szanowni Państwo, dziękujemy za złożenie zamówienia. Faktura za naprawę ogrzewania jest "
    "załączona do tego pisma. Prosimy o zapłatę kwoty w ciągu trzydziestu dni. W razie pytań "
    "nasze biuro jest do dyspozycji przez cały tydzień i chętnie pomoże."
)

FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
)
OCR_TOOLS = ("ocrmypdf", "tesseract", "pdftoppm", "gs")
OCR_LANGUAGES = {"eng", "deu", "pol", "osd"}


def font(size=34):
    for candidate in FONT_CANDIDATES:
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default(size=size)


def render_page(text, *, size=(1240, 1754), width=52, font_size=34) -> Image.Image:
    """An A4 page at 150 DPI with dark text on white."""
    page = Image.new("L", size, 255)
    draw = ImageDraw.Draw(page)
    face = font(font_size)
    y = 150
    for line in textwrap.wrap(text, width):
        draw.text((110, y), line, font=face, fill=0)
        y += int(font_size * 1.6)
    return page


def image_bytes(image: Image.Image, format_="PNG", **options) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=format_, **options)
    return buffer.getvalue()


def text_pdf(pages: list[str]) -> bytes:
    """A minimal PDF whose pages carry a real (ASCII) text layer, built by hand."""

    def escape(value: str) -> str:
        return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    count = len(pages)
    page_ids = [4 + 2 * index for index in range(count)]
    objects = {
        1: "<< /Type /Catalog /Pages 2 0 R >>",
        2: f"<< /Type /Pages /Kids [{' '.join(f'{i} 0 R' for i in page_ids)}] /Count {count} >>",
        3: "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    }
    for page_id, text in zip(page_ids, pages, strict=True):
        lines = textwrap.wrap(text, 80) or [""]
        body = "BT /F1 11 Tf 14 TL 60 780 Td " + " ".join(
            f"({escape(line)}) Tj T*" for line in lines
        )
        body += " ET"
        objects[page_id] = (
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {page_id + 1} 0 R >>"
        )
        objects[page_id + 1] = f"<< /Length {len(body)} >>\nstream\n{body}\nendstream"
    output = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for number in sorted(objects):
        offsets[number] = len(output)
        output += f"{number} 0 obj\n{objects[number]}\nendobj\n".encode("latin-1")
    xref = len(output)
    size = max(objects) + 1
    output += f"xref\n0 {size}\n0000000000 65535 f \n".encode()
    for number in range(1, size):
        output += f"{offsets[number]:010d} 00000 n \n".encode()
    output += f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(output)


def missing_ocr_tools() -> list[str]:
    """What the real-OCR tests need but this machine lacks (empty when they can run)."""
    missing = [tool for tool in OCR_TOOLS if shutil.which(tool) is None]
    if "tesseract" not in missing:
        try:
            listing = subprocess.run(
                ["tesseract", "--list-langs"], capture_output=True, text=True, timeout=30
            ).stdout.split()
        except (OSError, subprocess.SubprocessError):
            listing = []
        missing += sorted(f"tesseract-{code}" for code in OCR_LANGUAGES - set(listing))
    return missing
