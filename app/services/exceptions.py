class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


class InvalidCredentials(Exception):
    pass


class InvalidResetToken(Exception):
    pass


class IncorrectPassword(Exception):
    """The current password given to confirm an account change is wrong (not a session error)."""


class RegistrationClosed(Exception):
    """The limit of temporary accounts is reached; new accounts are refused until some expire."""


class IntegrationUnavailable(Exception):
    pass


class DuplicateDocument(Conflict):
    def __init__(self, document_id, *, in_trash=False):
        self.document_id = document_id
        self.in_trash = in_trash
        super().__init__("A document with this content already exists.")


class UnsupportedMediaType(Exception):
    pass


class InvalidUploadOptions(Exception):
    pass


class InvalidReference(Exception):
    """A request referenced a folder or tag that is not in the active workspace."""

    def __init__(self, field):
        self.field = field
        super().__init__(field)


class ArtifactUnavailable(Exception):
    """A generated file (such as the searchable PDF) does not exist yet."""


class RestoreWindowExpired(Exception):
    """The 30-day restore window has ended; the document awaits permanent deletion."""


class InvalidFolderMove(Exception):
    """A folder cannot become its own parent or move into one of its subfolders."""


class RestoreConflict(Exception):
    """An active document with the same content exists, so the trashed copy can't be restored."""


class NotInTrash(Exception):
    """Permanent deletion requires the document to be in trash first."""


class QueueSubmissionFailed(Exception):
    def __init__(self, document_id, job_id):
        self.document_id, self.job_id = document_id, job_id
