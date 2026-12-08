from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol
from uuid import UUID

from app.core.context import WorkspaceContext
from app.services.exceptions import IntegrationUnavailable


@dataclass(frozen=True)
class SourcePage:
    document_id: UUID
    page_number: int
    revision: int
    text: str
    # Document title (or filename) so the model can name documents in its answer.
    title: str | None = None


@dataclass(frozen=True)
class AIUsage:
    """Token usage of one AI answer, stored on the assistant message (contract decision 7)."""

    provider: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: Decimal | None = None  # None when unknown.


@dataclass(frozen=True)
class AIAnswer:
    text: str
    citations: tuple[SourcePage, ...]
    usage: AIUsage | None = None


class JobQueue(Protocol):
    # "external" (the worker) or "development_fake" (in-process demo). Stored on each job, so a
    # job is only ever resubmitted to the kind of queue that created it.
    processing_mode: str
    available: bool

    def has_job(self, job_id: UUID) -> bool:
        """True while this process still holds the job (only an in-process queue can)."""
        ...

    async def submit(self, *, workspace_id: UUID, document_id: UUID, job_id: UUID) -> None:
        """Acknowledge broker acceptance promptly; never run/wait for OCR here.

        Repeated submissions reuse the job ID. Ensure redelivery after an uncertain dispatch;
        workers must claim queued jobs idempotently, locking document then job before changing
        state. Submission holds those locks until its acknowledgement is committed.
        """
        ...


class ManagedQueue(JobQueue, Protocol):
    """A queue `create_app` built itself, so the app starts and closes it with its lifespan."""

    async def start(self) -> None: ...

    async def close(self) -> None: ...


# What answers a user's chat: the server's model, their own key, the development fake, or nothing.
Source = Literal["server", "own_key", "development_fake", "none"]


class ArchiveAI(Protocol):
    # Server-wide status for the usage summary: "configured" (a server model),
    # "development_fake", or None for an adapter that depends on the user (their own key).
    service_status: str | None

    async def answer(
        self, context: WorkspaceContext, question: str, sources: tuple[SourcePage, ...]
    ) -> AIAnswer: ...

    async def source_for(self, user_id: UUID | None) -> tuple[Source, str | None] | None:
        """What this adapter would answer this user with (and their model's name when it is
        their own), or None when it would not answer them."""
        ...


class UnavailableQueue:
    """Null Object: no processing is configured, so submissions fail with a clean 503."""

    # Jobs created meanwhile are worker jobs, so they can be retried once a worker is set up.
    processing_mode = "external"
    available = False

    def has_job(self, job_id):
        return False

    async def submit(self, **kwargs):
        raise IntegrationUnavailable()

    async def start(self):
        pass

    async def close(self):
        pass
