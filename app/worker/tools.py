"""Startup checks for the external OCR tools; a missing piece stops the worker early."""

import logging
import shutil
import subprocess

from app.worker.errors import WorkerSetupError

logger = logging.getLogger("ocr.worker")

CHECK_TIMEOUT_SECONDS = 30
TESTED_OCRMYPDF_MAJOR = "16"


def _output(*command: str) -> str:
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=CHECK_TIMEOUT_SECONDS,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        raise WorkerSetupError(f"Running `{command[0]}` failed.") from None
    return result.stdout + result.stderr


def installed_tesseract_languages() -> set[str]:
    # The first line is a header such as 'List of available languages in "...":'.
    lines = _output("tesseract", "--list-langs").splitlines()
    return {line.strip() for line in lines[1:] if line.strip()}


def check_tools(settings) -> str:
    """Verify ocrmypdf, Tesseract and its language packs, and Poppler; return the version."""
    required = ["ocrmypdf", "tesseract", "pdftoppm", "gs"]
    if settings.ocr_clean:
        required.append("unpaper")
    missing = [tool for tool in required if shutil.which(tool) is None]
    if missing:
        raise WorkerSetupError(f"Install the missing OCR tools: {', '.join(missing)}.")
    needed = {"osd", *settings.supported_ocr_languages}
    absent = sorted(needed - installed_tesseract_languages())
    if absent:
        packs = " ".join(f"tesseract-ocr-{code.replace('_', '-')}" for code in absent)
        raise WorkerSetupError(f"Install the missing Tesseract languages: {packs}.")
    version = _output("ocrmypdf", "--version").strip()
    if version.split(".", 1)[0] != TESTED_OCRMYPDF_MAJOR:
        logger.warning(
            "ocrmypdf_version_untested version=%s tested=%s.x (confidence comes from its hOCR "
            "files, and is stored as null if they change)",
            version,
            TESTED_OCRMYPDF_MAJOR,
        )
    return version
