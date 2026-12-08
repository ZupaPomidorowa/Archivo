import errno
import logging

from app.services.processing_results import WorkerErrorCode

logger = logging.getLogger("ocr.worker")

TRANSIENT_ERRNOS = {errno.EAGAIN, errno.ENOMEM, errno.EMFILE, errno.ENFILE}


class PermanentError(Exception):
    """Retrying cannot help (for example, a corrupt file): fail the job with `code`."""

    def __init__(self, code: WorkerErrorCode):
        self.code = code
        super().__init__(code)


class TransientError(Exception):
    """A retry may succeed (killed subprocesses, temporary resource shortages)."""


class EngineFailed(Exception):
    """This OCR engine could not process the document; the next engine in the chain may."""


class WorkerSetupError(Exception):
    """The worker cannot start: a missing tool, language pack, or setting. Shown to the admin."""


def system_error(error: OSError) -> Exception:
    """The worker error for an operating-system failure (not a problem with the document).

    Resource shortages are worth a retry; anything else (a full disk, a missing tool, missing
    permissions) is a problem with the worker itself, which needs an administrator.
    """
    if error.errno in TRANSIENT_ERRNOS:
        return TransientError()
    logger.error(
        "worker_system_error errno=%s: check disk space, permissions, and installed tools",
        errno.errorcode.get(error.errno or 0, error.errno),
    )
    return PermanentError("processing_failed")
