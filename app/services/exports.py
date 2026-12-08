"""Downloads built from a document: its text, and a PDF with the original pages and the text."""

import asyncio
import io
from pathlib import Path

import img2pdf
from fpdf import FPDF
from fpdf.enums import WrapMode
from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter

from app.core.context import WorkspaceContext
from app.repositories.accounts import WorkspaceRepository
from app.repositories.archive import DocumentRepository, PageRepository
from app.schemas.documents import MAX_UPLOAD_BYTES
from app.services.documents import DocumentService
from app.services.exceptions import Conflict

A4 = (595.28, 841.89)  # Points.
FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
)
PAGE_LIMIT = 500  # Pages read in one export.


def page_text(page) -> str:
    """What people see for a page: their correction if there is one, else the OCR text."""
    return page.corrected_text if page.corrected_text is not None else page.ocr_text


def join_text(texts: list[str]) -> str:
    """One page as it is; several pages with a heading before each."""
    if len(texts) == 1:
        return texts[0]
    return "\n\n".join(f"--- Page {number} ---\n{text}" for number, text in enumerate(texts, 1))


def original_as_pdf(data: bytes, media_type: str) -> PdfReader:
    """The original as a PDF: PDFs unchanged, images one page per frame, fitted to A4."""
    if media_type == "application/pdf":
        return PdfReader(io.BytesIO(data))
    layout = img2pdf.get_layout_fun(A4, fit=img2pdf.FitMode.into, auto_orient=True)
    try:
        pdf = img2pdf.convert(data, layout_fun=layout)
    except Exception:  # noqa: BLE001  # WebP, 16-bit and other modes img2pdf cannot embed.
        frames = []
        with Image.open(io.BytesIO(data)) as image:
            for number in range(getattr(image, "n_frames", 1)):
                image.seek(number)
                frame = (ImageOps.exif_transpose(image) or image).convert("RGB")
                out = io.BytesIO()
                frame.save(out, format="PNG")
                frames.append(out.getvalue())
        pdf = img2pdf.convert(*frames, layout_fun=layout)
    return PdfReader(io.BytesIO(pdf))


def text_page_pdf(number: int, text: str) -> bytes:
    """An A4 PDF (one or more pages) with the page's text, selectable and searchable."""
    pdf = FPDF(unit="pt", format="A4")
    pdf.set_auto_page_break(True, margin=48)
    pdf.set_margins(48, 48, 48)
    font = next((path for path in FONT_CANDIDATES if Path(path).is_file()), None)
    if font:
        pdf.add_font("body", "", font)
        family, body = "body", text
    else:  # No Unicode font installed: the built-in one can only draw Latin-1.
        family, body = "Helvetica", text.encode("latin-1", "replace").decode("latin-1")
    pdf.add_page()
    pdf.set_font(family, size=13)
    pdf.multi_cell(0, 18, f"Page {number}: text", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(6)
    pdf.set_font(family, size=11)
    pdf.multi_cell(
        0, 15, body or "(No text)", new_x="LMARGIN", new_y="NEXT", wrapmode=WrapMode.CHAR
    )
    return bytes(pdf.output())


def combined_pdf(data: bytes, media_type: str, texts: list[str]) -> bytes:
    """Each original page followed by a page holding its text."""
    originals = original_as_pdf(data, media_type).pages
    writer = PdfWriter()
    for index, original in enumerate(originals):
        writer.add_page(original)
        text = texts[index] if index < len(texts) else ""
        for page in PdfReader(io.BytesIO(text_page_pdf(index + 1, text))).pages:
            writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


class ExportService:
    def __init__(self, sessions, storage):
        self.sessions, self.documents = sessions, DocumentService(sessions, storage)

    async def _texts(self, context: WorkspaceContext, document_id) -> list[str]:
        async with self.sessions() as session:
            await WorkspaceRepository(session).require_access(context.user_id, context.workspace_id)
            await DocumentRepository(session, context).get(document_id)
            pages = PageRepository(session, context)
            texts: list[str] = []
            while len(texts) < PAGE_LIMIT:
                chunk = await pages.list(document_id, limit=100, offset=len(texts))
                texts.extend(page_text(page) for page in chunk.items)
                if len(texts) >= chunk.total or not chunk.items:
                    break
        return texts

    async def text(self, context: WorkspaceContext, document_id) -> tuple[str, str]:
        """(file name stem, text); Conflict while no page has any text yet."""
        texts = await self._texts(context, document_id)
        if not texts:
            raise Conflict()
        original, stream = await self.documents.open_original_file(context, document_id)
        await asyncio.to_thread(stream.close)
        return original.filename, join_text(texts)

    async def combined(self, context: WorkspaceContext, document_id) -> tuple[str, bytes]:
        texts = await self._texts(context, document_id)
        original, stream = await self.documents.open_original_file(context, document_id)
        try:
            data = await asyncio.to_thread(stream.read, MAX_UPLOAD_BYTES + 1)
        finally:
            await asyncio.to_thread(stream.close)
        pdf = await asyncio.to_thread(combined_pdf, data, original.media_type, texts)
        return original.filename, pdf
