import asyncio
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.main import create_app
from app.services.chat import question_terms
from app.services.development_ai import FAKE_PREFIX, DevelopmentArchiveAI
from app.services.ports import SourcePage


def test_question_terms_are_safe_distinct_and_skip_stopwords():
    terms = question_terms(
        "When is the NEXT payment due? Wann ist die Zahlung fällig? Kiedy płatność?"
    )
    assert terms[:4] == ["next", "payment", "due", "zahlung"]
    assert "fällig" in terms and "płatność" in terms
    assert "the" not in terms and "ist" not in terms and "kiedy" not in terms
    # Only letters/digits survive, so the terms are safe inside to_tsquery.
    assert question_terms("a & b | c:* (d) !e 'f'") == []
    assert len(question_terms(" ".join(f"word{i}" for i in range(40)))) == 12


def test_development_ai_labels_answers_and_cites_only_given_sources():
    sources = tuple(
        SourcePage(uuid4(), page, 1, f"Text of page {page} with several words")
        for page in (1, 2, 3, 4)
    )
    answer = asyncio.run(DevelopmentArchiveAI().answer(None, "question", sources))
    assert answer.text.startswith(FAKE_PREFIX)
    assert [c.page_number for c in answer.citations] == [1, 2, 3]
    assert all(c.text in s.text for c, s in zip(answer.citations, sources, strict=False))


def test_production_rejects_development_fakes():
    base = {
        "_env_file": None,
        "environment": "production",
        "session_secret": "x" * 40,
        "public_base_url": "https://archive.example.org",
    }
    with pytest.raises(ValueError, match="fake AI"):
        Settings(**base, ai_backend="development_fake")
    with pytest.raises(ValueError, match="disabled in production"):
        create_app(Settings(**base), ai=DevelopmentArchiveAI())


def test_development_ai_is_selected_by_configuration(settings):
    settings.ai_backend = "development_fake"
    # Users' own keys come first; the labelled fake answers everyone without one.
    links = create_app(settings).state.ai.links
    assert isinstance(links[-1], DevelopmentArchiveAI)
