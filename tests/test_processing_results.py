import pytest

from app.services.processing_results import MAX_PAGE_TEXT, DocumentResult, PageResult


def test_page_result_enforces_contract_rules():
    assert PageResult(1, "text", "chi_sim", 0.0).language == "chi_sim"
    for bad in (
        {"page_number": 0},
        {"language": "eng+deu"},
        {"language": "English"},
        {"confidence": 1.5},
        {"confidence": -0.1},
    ):
        with pytest.raises(ValueError):
            PageResult(**{"page_number": 1, "text": "", **bad})


def test_long_page_text_is_truncated_and_flagged():
    page = PageResult(1, "x" * (MAX_PAGE_TEXT + 5))
    assert len(page.text) == MAX_PAGE_TEXT and page.truncated


def test_document_result_requires_contiguous_pages():
    DocumentResult((PageResult(1, "a"), PageResult(2, "b")))
    for numbers in ((), (2,), (1, 3)):
        with pytest.raises(ValueError):
            DocumentResult(tuple(PageResult(n, "") for n in numbers))
