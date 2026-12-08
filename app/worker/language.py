"""Per-page language guess from recognized text (contract section 7, decision 9).

Tesseract runs once with all candidate languages. Afterwards, this small scorer counts common
function words and language-specific letters to pick each page's language among those
candidates. It returns None when no language clearly wins; there is no second OCR pass and no
detection library. To support another language, add a profile here and install its
Tesseract pack; languages without a profile can only be chosen when they are the sole candidate.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

WORD = re.compile(r"[^\W\d_]+")
MIN_SCORE = 3.0
WIN_RATIO = 2.0
LETTER_WEIGHT = 0.5


@dataclass(frozen=True)
class Profile:
    stopwords: frozenset[str]
    letters: str = ""


PROFILES = {
    "eng": Profile(
        frozenset(
            "the and of to in is that for it with as was on are be this by at from or an have "
            "not you your we our will which has been were they their can all if but its there "
            "would should these those what when".split()
        )
    ),
    "deu": Profile(
        frozenset(
            "der die das und ist nicht ein eine einen einem einer zu den dem des mit von für "
            "auf im sich auch es sie wir ihr ihre sind wird werden bei oder nach aus wie über "
            "als dass zum zur noch nur kann haben hat wurde sehr geehrte bitte".split()
        ),
        letters="äöüß",
    ),
    "pol": Profile(
        frozenset(
            "w z na się nie do to że jest jak od po co ale za dla przez jego jej tak są lub "
            "oraz czy już ten ta te tym przy może być było który która które ze we ich tylko "
            "pan pani bardzo proszę".split()
        ),
        letters="ąćęłńśźż",
    ),
}


def score(text: str, language: str) -> float:
    profile = PROFILES.get(language)
    if profile is None:
        return 0.0
    lowered = text.lower()
    hits = sum(word in profile.stopwords for word in WORD.findall(lowered))
    letters = sum(lowered.count(letter) for letter in profile.letters)
    return hits + LETTER_WEIGHT * letters


def detect_language(text: str, candidates: Sequence[str]) -> str | None:
    """The candidate language that clearly fits `text`, or None."""
    if not WORD.search(text):
        return None
    if len(candidates) == 1:
        return candidates[0]
    ranked = sorted(((score(text, code), code) for code in candidates), reverse=True)
    (best, code), (second, _) = ranked[0], ranked[1]
    if best >= MIN_SCORE and best >= WIN_RATIO * second:
        return code
    return None
