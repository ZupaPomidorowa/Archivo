import io

import pytest
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter

from app.worker.errors import PermanentError
from app.worker.preprocessing import (
    EXIF_ORIENTATION,
    enhance_photo,
    normalize,
    plausible_dpi,
    prepare,
    prepare_enhanced_image,
)
from tests.ocr_fixtures import image_bytes, text_pdf


@pytest.fixture
def run(tmp_path, settings):
    def run(data: bytes):
        source = tmp_path / "original"
        source.write_bytes(data)
        return prepare(source, tmp_path, settings)

    return run


def pdf_pages(path):
    return PdfReader(path).pages


def page_size(page):
    return float(page.mediabox.width), float(page.mediabox.height)


def test_pdf_passes_through_unchanged(run, tmp_path):
    prepared = run(text_pdf(["one", "two"]))
    assert prepared.pdf == tmp_path / "original"
    assert (prepared.page_count, prepared.from_image) == (2, False)


def test_upright_jpeg_is_embedded_without_recompression(run):
    original = image_bytes(Image.new("RGB", (800, 1100), "white"), "JPEG", dpi=(200, 200))
    prepared = run(original)
    (page,) = pdf_pages(prepared.pdf)
    assert prepared.from_image and prepared.page_count == 1
    (image,) = page["/Resources"]["/XObject"].values()
    image = image.get_object()
    assert image["/Filter"] == "/DCTDecode" and image._data == original  # Raw stream, unchanged.
    assert page_size(page) == pytest.approx((800 * 72 / 200, 1100 * 72 / 200))


def test_exif_rotation_is_applied(run):
    landscape = Image.new("RGB", (1100, 800), "white")
    exif = Image.Exif()
    exif[EXIF_ORIENTATION] = 6  # Stored sideways, displayed upright after a 90° turn.
    prepared = run(image_bytes(landscape, "JPEG", exif=exif))
    width, height = page_size(pdf_pages(prepared.pdf)[0])
    assert height > width


def test_multi_frame_tiff_becomes_one_page_per_frame(run):
    frames = [Image.new("L", (600, 800), shade) for shade in (255, 200, 150)]
    buffer = io.BytesIO()
    frames[0].save(buffer, "TIFF", save_all=True, append_images=frames[1:])
    prepared = run(buffer.getvalue())
    assert prepared.page_count == 3 and len(pdf_pages(prepared.pdf)) == 3


@pytest.mark.parametrize("format_", ["WEBP", "PNG"])
def test_other_image_formats_become_pdfs(run, format_):
    prepared = run(image_bytes(Image.new("RGBA", (300, 400), (0, 0, 0, 0)), format_))
    assert prepared.page_count == 1 and len(pdf_pages(prepared.pdf)) == 1


def test_transparency_is_flattened_onto_white():
    image = Image.new("RGBA", (2, 1), (0, 0, 0, 0))
    image.putpixel((1, 0), (10, 20, 30, 255))
    flat = normalize(image)
    assert flat.mode == "RGB"
    assert flat.getpixel((0, 0)) == (255, 255, 255) and flat.getpixel((1, 0)) == (10, 20, 30)


@pytest.mark.parametrize(
    ("image", "mode"),
    [
        (Image.new("LA", (2, 2), (0, 0)), "L"),
        (Image.new("CMYK", (2, 2)), "RGB"),
        (Image.new("P", (2, 2)), "RGB"),
        (Image.new("1", (2, 2)), "1"),
        (Image.new("L", (2, 2)), "L"),
    ],
)
def test_colour_modes_are_normalized(image, mode):
    assert normalize(image).mode == mode


def test_sixteen_bit_greyscale_is_scaled_to_eight_bits():
    image = Image.new("I;16", (1, 1))
    image.putpixel((0, 0), 65535)
    converted = normalize(image)
    assert converted.mode == "L" and converted.getpixel((0, 0)) == 255


@pytest.mark.parametrize(
    ("size", "dpi", "expected"),
    [
        ((2480, 3508), (300, 300), 300),
        ((2480, 3508), (72, 72), 2480 / 8.27),  # Implausible: estimated from A4 width.
        ((2480, 3508), None, 2480 / 8.27),
        ((3508, 2480), (5000, 5000), 2480 / 8.27),  # Landscape: the shorter side is the width.
        ((200, 300), None, 72),  # Never below 72.
        ((40000, 1000), None, 200),  # Never wider than the 200-inch PDF limit.
    ],
)
def test_plausible_dpi(size, dpi, expected):
    assert plausible_dpi(*size, dpi) == pytest.approx((expected, expected))


def test_phone_photo_with_72_dpi_becomes_an_a4_page(run):
    prepared = run(image_bytes(Image.new("L", (2480, 3508), 255), "PNG", dpi=(72, 72)))
    assert page_size(pdf_pages(prepared.pdf)[0]) == pytest.approx((595.3, 842.2), abs=0.5)


def encrypted_pdf():
    writer = PdfWriter(clone_from=io.BytesIO(text_pdf(["secret"])))
    writer.encrypt("password")
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


@pytest.mark.parametrize(
    "data",
    [
        image_bytes(Image.new("RGB", (50, 50)), "PNG")[:60],  # Truncated.
        b"plain text, not a document",
        b"%PDF-1.7 broken",
        encrypted_pdf(),
    ],
    ids=["truncated-png", "unsupported", "corrupt-pdf", "encrypted-pdf"],
)
def test_unreadable_files_are_invalid_documents(run, data):
    with pytest.raises(PermanentError) as error:
        run(data)
    assert error.value.code == "invalid_document"


def test_limits_are_checked_again(run, settings):
    settings.max_image_pixels = 100
    with pytest.raises(PermanentError) as error:
        run(image_bytes(Image.new("L", (20, 20)), "PNG"))
    assert error.value.code == "invalid_document"


def test_original_is_not_modified(run, tmp_path):
    data = image_bytes(Image.new("RGBA", (30, 40), (1, 2, 3, 4)), "PNG")
    run(data)
    assert (tmp_path / "original").read_bytes() == data


def test_auto_photo_enhancement_lifts_dark_paper_and_preserves_colored_ink(tmp_path):
    photo = Image.new("RGB", (900, 900), (110, 110, 110))
    ImageDraw.Draw(photo).rectangle((100, 420, 800, 450), fill=(150, 65, 75))
    original = image_bytes(photo, "JPEG")
    source = tmp_path / "original.jpg"
    source.write_bytes(original)
    enhanced = enhance_photo(photo)
    assert min(enhanced.getpixel((450, 200))) > 225
    ink = enhanced.getpixel((450, 435))
    assert ink[0] > ink[1] + 35
    pdf = prepare_enhanced_image(source, tmp_path)
    assert pdf is not None and len(pdf_pages(pdf)) == 1
    assert source.read_bytes() == original


def test_auto_photo_enhancement_skips_clean_white_scan(tmp_path):
    source = tmp_path / "clean.png"
    Image.new("RGB", (900, 900), "white").save(source)
    assert prepare_enhanced_image(source, tmp_path) is None


def test_uneven_lighting_is_detected_only_for_shadowed_photos():
    from PIL import Image

    from app.worker.preprocessing import uneven_lighting

    flat = Image.new("RGB", (1000, 1000), (230, 230, 225))
    shaded = Image.new("RGB", (1000, 1000), (230, 230, 225))
    for x in range(300):  # A dark band down the left edge, like a book spine in shadow.
        shaded.paste((90, 90, 90), (x, 0, x + 1, 1000))
    assert not uneven_lighting(flat)
    assert uneven_lighting(shaded)
    assert not uneven_lighting(Image.new("RGB", (400, 400), (10, 10, 10)))  # Too small to judge.


def test_prepare_evens_out_a_shadowed_photo_only_when_asked(tmp_path, settings):
    from PIL import Image

    from app.worker.preprocessing import prepare

    photo = Image.new("RGB", (1000, 1000), (230, 230, 225))
    for x in range(300):
        photo.paste((90, 90, 90), (x, 0, x + 1, 1000))
    source = tmp_path / "photo.jpg"
    photo.save(source, format="JPEG")
    (tmp_path / "a").mkdir(exist_ok=True)
    (tmp_path / "b").mkdir(exist_ok=True)
    plain = prepare(source, tmp_path / "a", settings, False)
    even = prepare(source, tmp_path / "b", settings, True)
    assert plain.pdf.read_bytes() != even.pdf.read_bytes()
