"""State pattern for a processing job and its document.

A job is `queued`, `processing`, `completed` or `failed`, and its document always has the same
status. Every status change goes through the job's current state object, which either makes
the change, with all the fields that belong to it, or raises `InvalidTransition`:

    queued      --start-->    processing  --complete-->  completed
    queued      --fail--->    failed      (the queue refused it)
    processing  --fail--->    failed
    processing  --requeue-->  queued      (worker released it, or its lease expired)
    queued, processing, failed (queue only)  --submit-->  queued

The status stays a string column; the states hold no data, so one instance of each is shared.
Callers lock the document, then the job, before asking for a change, and decide themselves
whether a job is theirs to change (worker id, processing mode, trash).
"""

from datetime import datetime

from app.services.exceptions import Conflict

# A failure of the queue itself rather than of the document: the job can be submitted again.
QUEUE_UNAVAILABLE = "queue_unavailable"


class InvalidTransition(Conflict):
    """The job's current state does not allow this change (409 for API callers)."""


def _enter(document, job, status: str) -> None:
    document.status = job.status = status


def _to_queued(document, job) -> None:
    _enter(document, job, "queued")
    job.started_at = job.progress = None
    job.worker_id = job.lease_expires_at = None


def _submit(document, job) -> None:
    _to_queued(document, job)
    job.finished_at = None
    job.error_code = job.error_message = None
    job.attempt_count += 1


def _start(document, job, now: datetime, progress: int, worker_id, lease_until) -> None:
    _enter(document, job, "processing")
    job.started_at, job.progress = now, progress
    job.worker_id, job.lease_expires_at = worker_id, lease_until


def _complete(document, job, now: datetime) -> None:
    _enter(document, job, "completed")
    job.progress, job.finished_at = 100, now
    job.worker_id = job.lease_expires_at = None


def _fail(document, job, now: datetime, code: str, message: str) -> None:
    _enter(document, job, "failed")
    job.progress, job.finished_at = None, now
    job.error_code, job.error_message = code, message
    job.worker_id = job.lease_expires_at = None
    if code == QUEUE_UNAVAILABLE:
        job.submitted_at = None  # Never reached a worker: it has to be submitted again.


class JobState:
    """A status. Each method is one transition; the base class allows none of them."""

    name: str

    def submit(self, document, job) -> None:
        """Back to `queued` for the API to hand to the queue (counts as a new attempt)."""
        raise InvalidTransition()

    def start(self, document, job, now, *, progress, worker_id=None, lease_until=None) -> None:
        raise InvalidTransition()

    def complete(self, document, job, now) -> None:
        raise InvalidTransition()

    def fail(self, document, job, now, code: str, message: str) -> None:
        raise InvalidTransition()

    def requeue(self, document, job) -> None:
        """Back to `queued` without a new attempt (the job keeps its submission)."""
        raise InvalidTransition()


class Queued(JobState):
    name = "queued"

    def submit(self, document, job):
        _submit(document, job)  # Not yet dispatched, or an in-process demo job that was lost.

    def start(self, document, job, now, *, progress, worker_id=None, lease_until=None):
        _start(document, job, now, progress, worker_id, lease_until)

    def fail(self, document, job, now, code, message):
        _fail(document, job, now, code, message)


class Processing(JobState):
    name = "processing"

    def submit(self, document, job):
        _submit(document, job)  # Only an in-process demo job that was lost with its process.

    def complete(self, document, job, now):
        _complete(document, job, now)

    def fail(self, document, job, now, code, message):
        _fail(document, job, now, code, message)

    def requeue(self, document, job):
        _to_queued(document, job)


class Completed(JobState):
    name = "completed"  # Final: reprocessing creates a new job.


class Failed(JobState):
    name = "failed"

    def submit(self, document, job):
        if job.error_code != QUEUE_UNAVAILABLE:
            raise InvalidTransition()  # The document failed, not the queue: reprocess instead.
        _submit(document, job)


STATES: dict[str, JobState] = {
    state.name: state for state in (Queued(), Processing(), Completed(), Failed())
}


def state_of(job) -> JobState:
    """The state object for the job's current status."""
    return STATES[job.status]
