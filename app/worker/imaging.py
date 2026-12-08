"""Page images for the readers: upright, contrast-stretched copies, and handwriting cut into lines.

Pillow only. `segment_lines` cuts a page into text lines for line-level models (TrOCR); with
`clean=True` each line is cut from a copy of the page where only the pen is left.
"""

from pathlib import Path

from PIL import Image, ImageChops, ImageFilter, ImageOps


def enhance_for_reading(
    source: Path, target: Path, max_side: int, *, contrast: bool = True, turn: int = 0
) -> Path:
    """Upright, opaque, contrast-stretched, and no larger than `max_side` pixels; written as JPEG.

    `turn` rotates the page clockwise by 0/90/180/270 degrees first (detected orientation);
    `contrast=False` skips the contrast stretch.

    Colour is kept on purpose: ink colour (red or blue pen) helps a model separate writing from
    ruled lines. Large photos are scaled down because models read pages at modest resolution.
    """
    with Image.open(source) as opened:
        image = ImageOps.exif_transpose(opened) or opened
        if image.mode in {"RGBA", "LA", "PA"} or "transparency" in image.info:
            rgba = image.convert("RGBA")
            flat = Image.new("RGB", rgba.size, "white")
            flat.paste(rgba, mask=rgba.getchannel("A"))
            image = flat
        else:
            image = image.convert("RGB")
        if turn:
            image = image.rotate(-turn, expand=True)
        if contrast:
            image = ImageOps.autocontrast(image, cutoff=1)
        image.thumbnail((max_side, max_side), Image.LANCZOS)
        image.save(target, format="JPEG", quality=90)
    return target


def _pixels(image: Image.Image):
    # `getdata` is deprecated in newer Pillow releases in favour of `get_flattened_data`.
    return (getattr(image, "get_flattened_data", None) or image.getdata)()


def segment_lines(
    image: Image.Image, *, min_height: int = 14, gap: int = 10, clean: bool = False
) -> list[Image.Image]:
    """Cut a page into text lines with a horizontal ink profile (Pillow only).

    With `clean`, and when the pen can be told apart from the paper, each line is cut from a copy
    of the page with everything but the writing painted white (ruling lines, margins, shadows)
    and trimmed to the writing's width. A line model otherwise reads those as text.

    Ink is anything clearly darker than the page; a row belongs to a line when enough of it is
    ink. Short gaps are bridged so letters with tall strokes stay in one line. A page that
    yields no lines comes back whole, so the model still gets a chance.
    """
    gray = ImageOps.autocontrast(image.convert("L"), cutoff=2)
    mean = sum(_pixels(gray.resize((1, 1), Image.BOX))) or 255
    ink = gray.point(lambda value: 255 if value < mean * 0.75 else 0)

    def spans_for(mask, threshold, bridge_gap=gap):
        profile = _pixels(mask.resize((1, image.height), Image.BOX))
        spans, start, last = [], None, None
        for y, value in enumerate(profile):
            if value > threshold:
                if start is None:
                    start = y
                last = y
            elif start is not None and y - last > bridge_gap:
                spans.append((start, last))
                start = None
        if start is not None:
            spans.append((start, last))
        return [span for span in spans if span[1] - span[0] + 1 >= min_height]

    spans = spans_for(ink, 6)  # More than ~2% of the row is dark ink.
    # Pen is much darker than the paper around it, while ruling lines are only slightly darker.
    plain = image.convert("L")  # Not the stretched copy: the threshold below depends on scale.
    darkness = ImageChops.subtract(plain.filter(ImageFilter.GaussianBlur(25)), plain)
    strongest = max(darkness.getextrema()[1], 1)
    pen_mask = darkness.point(lambda value: 255 if value > max(30, strongest * 0.4) else 0)
    pen = spans_for(pen_mask, 6)
    if len(pen) >= 2 and (len(spans) < 2 or len(spans) > 2 * len(pen)):
        spans = pen  # The gray profile found no lines, or mostly ruling lines.
    if len(spans) < 2:
        # A dark photo or ruled paper can make the gray profile cover the entire page. Red or
        # blue handwriting still stands out from that background by its channel difference.
        red, green, blue = image.convert("RGB").split()
        colored_spans = max(
            (
                spans_for(
                    ImageChops.subtract(first, second).point(
                        lambda value: 255 if value > 12 else 0
                    ),
                    10,
                    min(gap, 4),
                )
                for first, second in ((red, green), (blue, red))
            ),
            key=len,
        )
        if len(colored_spans) >= 2:
            spans = colored_spans
    if clean and len(pen) >= 2:
        cleaned = _clean_lines(image, pen_mask, spans)
        if cleaned:
            return cleaned
    lines = []
    for top, bottom in spans:
        pad = max(4, (bottom - top) // 6)
        lines.append(
            image.crop((0, max(0, top - pad), image.width, min(image.height, bottom + pad)))
        )
    return lines or [image]


def _clean_lines(image: Image.Image, pen_mask: Image.Image, spans) -> list[Image.Image]:
    """Lines cut from a page where only the pen (and a thin halo around it) is left."""
    halo = pen_mask.filter(ImageFilter.MaxFilter(7))  # Keeps anti-aliased stroke edges.
    page = Image.composite(image.convert("RGB"), Image.new("RGB", image.size, "white"), halo)
    lines = []
    for top, bottom in spans:
        pad = max(4, (bottom - top) // 6)
        box = (0, max(0, top - pad), image.width, min(image.height, bottom + pad))
        ink = halo.crop(box).getbbox()
        if not ink:  # Only ruling lines or shadow here: nothing to read.
            continue
        box = (max(0, ink[0] - 12), box[1], min(image.width, ink[2] + 12), box[3])
        lines.append(page.crop(box))
    return lines
