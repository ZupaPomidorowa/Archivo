import pytest

from app.worker.page_text import (
    SidecarMismatch,
    clean_text,
    hocr_confidence,
    page_confidences,
    split_sidecar,
    text_layer_pages,
    tsv_confidence,
)
from tests.ocr_fixtures import text_pdf


def word(text, confidence):
    return (
        f"<span class='ocrx_word' id='w' title='bbox 1 2 3 4; x_wconf {confidence}'>{text}</span>"
    )


def hocr(*words):
    return (
        "<html><body><div class='ocr_page'><span class='ocr_line' title='bbox 0 0 9 9'>"
        + " ".join(words)
        + "</span></div></body></html>"
    )


def test_confidence_is_the_mean_word_confidence():
    assert hocr_confidence(hocr(word("The", 90), word("fox", 70))) == pytest.approx(0.8)


def test_confidence_handles_formatted_words_and_skips_empty_or_unknown_ones():
    page = hocr(
        word("<strong>Bold</strong>", 60),
        word("<em><strong>x</strong></em>", 80),
        word(" ", 0),  # No visible text.
        word("noise", -1),  # Tesseract's "no confidence".
    )
    assert hocr_confidence(page) == pytest.approx(0.7)


def test_page_without_words_has_no_confidence():
    assert hocr_confidence(hocr()) is None


def test_confidences_are_read_from_ocrmypdf_temporary_folder(tmp_path):
    folder = tmp_path / "ocrmypdf.io.abc123"
    folder.mkdir()
    (folder / "000002_ocr_hocr.hocr").write_text(hocr(word("a", 50)))
    (folder / "000003_ocr_hocr.hocr").write_text(hocr())
    (folder / "000002_ocr_hocr.txt").write_text("ignored")
    assert page_confidences(tmp_path, [2, 3]) == ({2: 0.5, 3: None}, False)
    assert page_confidences(tmp_path, [2, 4]) == ({2: 0.5, 4: None}, True)


def test_sidecar_pages_map_to_page_numbers():
    sidecar = "first\n\fsecond\n"
    assert split_sidecar(sidecar, [1, 2], 2) == ({1: "first", 2: "second"}, [])


def test_sidecar_skipped_runs_are_collapsed_into_one_block():
    sidecar = "one\f[OCR skipped on page(s) 2-3]\ffour\f[OCR skipped on page(s) 5]"
    assert split_sidecar(sidecar, [1, 4], 5) == ({1: "one", 4: "four"}, [])


def test_sidecar_reports_pages_tesseract_timed_out_on():
    sidecar = "one\f[skipped page]\f[OCR skipped on page(s) 3]"
    assert split_sidecar(sidecar, [1, 2], 3) == ({1: "one", 2: ""}, [2])


@pytest.mark.parametrize(
    ("sidecar", "pages", "count"),
    [
        ("one", [1, 2], 2),  # Too few blocks.
        ("one\ftwo\fthree", [1, 2], 2),  # Too many blocks.
        ("[OCR skipped on page(s) 2]\ftwo", [1, 2], 2),  # Marker out of order.
        ("one\ftwo", [1], 2),  # Text for a page that was not OCR'd.
    ],
)
def test_sidecar_mismatch_is_detected(sidecar, pages, count):
    with pytest.raises(SidecarMismatch):
        split_sidecar(sidecar, pages, count)


def test_clean_text_removes_nul_and_form_feeds():
    assert clean_text("a\x00b\f  \n") == "ab"


def test_text_layer_accepts_short_text_and_numbers(tmp_path):
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(text_pdf(["A real paragraph of extracted text.", "12", ""]))
    assert text_layer_pages(pdf, 20) == {1: "A real paragraph of extracted text."}
    assert text_layer_pages(pdf, 1) == {
        1: "A real paragraph of extracted text.",
        2: "12",
    }


TSV_HEADER = (
    "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
)


def tsv_row(level, conf, text=""):
    return f"{level}\t1\t1\t1\t1\t1\t0\t0\t1\t1\t{conf}\t{text}"


def test_tsv_confidence_averages_recognized_words():
    tsv = "\n".join(
        [
            TSV_HEADER,
            tsv_row(1, -1),
            tsv_row(4, -1),
            tsv_row(5, 90.5, "The"),
            tsv_row(5, 70.5, "fox"),
            tsv_row(5, 10, " "),
            tsv_row(5, -1, "x"),
        ]
    )
    assert tsv_confidence(tsv) == pytest.approx(0.805)


@pytest.mark.parametrize("tsv", ["", TSV_HEADER, "not a tsv\n5\t90\tword"])
def test_tsv_without_words_has_no_confidence(tsv):
    assert tsv_confidence(tsv) is None
