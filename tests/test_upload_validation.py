import io

import pytest
from PIL import Image
from pypdf import PdfWriter

from app.services.exceptions import InvalidUploadOptions, UnsupportedMediaType
from app.services.storage import FileTooLarge, InvalidFile
from app.services.upload_validation import inspect_upload, upload_filename


def pdf_bytes(pages=1, *, encrypted=False):
    output = io.BytesIO()
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=72, height=72)
    if encrypted:
        writer.encrypt("private password")
    writer.write(output)
    return output.getvalue()


@pytest.mark.parametrize(
    "format,media_type",
    [("JPEG", "image/jpeg"), ("PNG", "image/png"), ("TIFF", "image/tiff"), ("WEBP", "image/webp")],
)
def test_real_images_are_detected_and_stream_is_reusable(settings, format, media_type):
    source = io.BytesIO()
    Image.new("RGB", (20, 30), color="white").save(source, format=format)
    source.seek(0)
    original = source.getvalue()
    result = inspect_upload(source, settings)
    assert result.media_type == media_type and result.page_count == 1
    assert source.read() == original


def test_pdf_pages_and_stream_preservation(settings):
    original = pdf_bytes(2)
    source = io.BytesIO(original)
    result = inspect_upload(source, settings)
    assert result.media_type == "application/pdf" and result.page_count == 2
    assert source.read() == original


@pytest.mark.parametrize(
    "data,error",
    [
        (b"", InvalidFile),
        (b"%PDF-1.7\nbroken", InvalidFile),
        (b"\x89PNG\r\n\x1a\ntruncated", InvalidFile),
        (b"<script>not an image</script>", UnsupportedMediaType),
    ],
)
def test_empty_corrupt_and_unsupported_files(settings, data, error):
    source = io.BytesIO(data)
    with pytest.raises(error):
        inspect_upload(source, settings)
    assert not source.closed
    assert source.read() == data


def test_document_limits_and_encryption(settings):
    with pytest.raises(InvalidFile):
        inspect_upload(io.BytesIO(pdf_bytes(encrypted=True)), settings)
    with pytest.raises(InvalidFile):
        inspect_upload(io.BytesIO(pdf_bytes(0)), settings)
    settings.max_document_pages = 1
    with pytest.raises(InvalidFile):
        inspect_upload(io.BytesIO(pdf_bytes(2)), settings)
    settings.max_upload_bytes = 10
    with pytest.raises(FileTooLarge):
        inspect_upload(io.BytesIO(pdf_bytes()), settings)


def test_image_pixel_limits(settings):
    source = io.BytesIO()
    Image.new("RGB", (20, 30)).save(source, format="PNG")
    settings.max_image_pixels = 500
    with pytest.raises(InvalidFile):
        inspect_upload(source, settings)


def test_multiframe_tiff(settings):
    source = io.BytesIO()
    first, second = Image.new("RGB", (20, 30)), Image.new("RGB", (10, 10))
    first.save(source, format="TIFF", save_all=True, append_images=[second])
    assert inspect_upload(source, settings).page_count == 2
    assert not source.closed


def test_multiframe_tiff_total_pixel_limit(settings):
    source = io.BytesIO()
    frames = [Image.new("RGB", (20, 30)) for _ in range(5)]
    frames[0].save(source, format="TIFF", save_all=True, append_images=frames[1:])
    settings.max_image_pixels = 600  # Each frame fits, but five exceed the combined budget.
    with pytest.raises(InvalidFile):
        inspect_upload(source, settings)
    assert not source.closed and source.tell() == 0


def test_image_page_limit(settings):
    source = io.BytesIO()
    first, second = Image.new("RGB", (20, 30)), Image.new("RGB", (10, 10))
    first.save(source, format="TIFF", save_all=True, append_images=[second])
    settings.max_document_pages = 1
    with pytest.raises(InvalidFile):
        inspect_upload(source, settings)
    assert not source.closed and source.tell() == 0


def test_client_filenames_are_display_names():
    assert upload_filename("C:\\fakepath\\invoice.pdf") == "invoice.pdf"
    assert upload_filename("../../invoice.pdf") == "invoice.pdf"
    for name in (None, "", "..", "abc\x00.pdf", "a\nb.pdf", "x" * 256):
        with pytest.raises(InvalidUploadOptions):
            upload_filename(name)


def test_tiff_preview_is_a_jpeg_of_the_first_page():
    import io

    from PIL import Image

    from app.services.upload_validation import tiff_to_jpeg

    first, second = Image.new("RGB", (40, 20), "red"), Image.new("RGB", (10, 10), "blue")
    buffer = io.BytesIO()
    first.save(buffer, format="TIFF", save_all=True, append_images=[second])
    jpeg = Image.open(io.BytesIO(tiff_to_jpeg(buffer.getvalue())))
    assert jpeg.format == "JPEG" and jpeg.size == (40, 20)
    sixteen = io.BytesIO()
    Image.new("I;16", (8, 8), 40000).save(sixteen, format="TIFF")
    assert Image.open(io.BytesIO(tiff_to_jpeg(sixteen.getvalue()))).mode == "RGB"
