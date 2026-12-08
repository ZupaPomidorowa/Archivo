"""Which way up a page is: reading Tesseract's orientation report, and scoring turned copies."""

from pathlib import Path


def word_score(tsv: Path) -> int:
    """How much word-like text a Tesseract `.tsv` report holds: confidence times letters, summed
    over words of at least two letters. Upright pages score far higher than turned ones."""
    try:
        lines = tsv.read_text(errors="ignore").splitlines()[1:]
    except OSError:
        return 0
    total = 0
    for line in lines:
        fields = line.split("\t")
        if len(fields) < 12:
            continue
        letters = sum(char.isalpha() for char in fields[11])
        try:
            confidence = float(fields[10])
        except ValueError:
            continue
        if confidence > 0 and letters >= 2:
            total += round(confidence * letters)
    return total


# A turned page must read this many times better than the page as it is before it is turned.
TURN_MARGIN = 2.0


def parse_orientation(report: Path, min_confidence: float) -> int:
    """The clockwise turn from a Tesseract `.osd` report, or 0 when it is not confident enough."""
    try:
        text = report.read_text(errors="ignore")
    except OSError:
        return 0
    values = {}
    for line in text.splitlines():
        key, _, value = line.partition(":")
        values[key.strip()] = value.strip()
    try:
        turn = int(values["Rotate"])
        confidence = float(values["Orientation confidence"])
    except (KeyError, ValueError):
        return 0
    return turn if turn in {90, 180, 270} and confidence >= min_confidence else 0
