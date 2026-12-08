import pytest

from app.worker.language import detect_language
from tests.ocr_fixtures import ENGLISH, GERMAN, POLISH

ALL = ["eng", "deu", "pol"]


@pytest.mark.parametrize(("text", "expected"), [(ENGLISH, "eng"), (GERMAN, "deu"), (POLISH, "pol")])
def test_detects_the_page_language(text, expected):
    assert detect_language(text, ALL) == expected


def test_only_chooses_among_ocr_languages():
    assert detect_language(GERMAN, ["eng", "pol"]) is None


def test_single_language_is_used_for_any_text():
    assert detect_language("Rechnung 42", ["deu"]) == "deu"


@pytest.mark.parametrize("text", ["", "   ", "12 345 / 6"])
def test_no_language_without_words(text):
    assert detect_language(text, ALL) is None
    assert detect_language(text, ["eng"]) is None


def test_no_clear_winner_gives_none():
    assert detect_language("Invoice 2024 Rechnung", ALL) is None
    mixed = ENGLISH + " " + GERMAN
    assert detect_language(mixed, ALL) is None


def test_language_without_profile_never_wins_against_profiled_ones():
    assert detect_language(ENGLISH, ["fra", "eng"]) == "eng"
    assert detect_language("Bonjour madame", ["fra", "eng"]) is None
