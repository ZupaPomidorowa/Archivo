from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.services.exceptions import Conflict
from app.services.job_states import QUEUE_UNAVAILABLE, InvalidTransition, state_of

NOW = datetime(2026, 12, 7, 12, tzinfo=UTC)
TRANSITIONS = {
    "submit": lambda s, d, j: s.submit(d, j),
    "start": lambda s, d, j: s.start(d, j, NOW, progress=5),
    "complete": lambda s, d, j: s.complete(d, j, NOW),
    "fail": lambda s, d, j: s.fail(d, j, NOW, "ocr_failed", "Text recognition failed."),
    "requeue": lambda s, d, j: s.requeue(d, j),
}
ALLOWED = {
    "queued": {"submit", "start", "fail"},
    "processing": {"submit", "complete", "fail", "requeue"},
    "completed": set(),
    "failed": set(),  # Only a queue failure may be resubmitted; see below.
}


def make(status, **fields):
    document = SimpleNamespace(status=status)
    job = SimpleNamespace(
        status=status,
        started_at=None,
        finished_at=None,
        progress=None,
        worker_id=None,
        lease_expires_at=None,
        error_code=None,
        error_message=None,
        submitted_at=NOW,
        attempt_count=1,
    )
    vars(job).update(fields)
    return document, job


@pytest.mark.parametrize("status", ALLOWED)
@pytest.mark.parametrize("transition", TRANSITIONS)
def test_only_allowed_transitions_change_anything(status, transition):
    document, job = make(status)
    before = dict(vars(job))
    if transition in ALLOWED[status]:
        TRANSITIONS[transition](state_of(job), document, job)
        assert document.status == job.status
    else:
        with pytest.raises(InvalidTransition):
            TRANSITIONS[transition](state_of(job), document, job)
        assert vars(job) == before and document.status == status


def test_invalid_transition_is_a_conflict():
    assert issubclass(InvalidTransition, Conflict)  # The API answers 409.


def test_worker_start_then_complete_clears_the_lease():
    document, job = make("queued")
    state_of(job).start(document, job, NOW, progress=5, worker_id="w1", lease_until=NOW)
    assert (job.status, job.started_at, job.progress, job.worker_id) == ("processing", NOW, 5, "w1")
    state_of(job).complete(document, job, NOW)
    assert (document.status, job.progress, job.finished_at) == ("completed", 100, NOW)
    assert job.worker_id is None and job.lease_expires_at is None


def test_failure_keeps_the_submission_unless_the_queue_failed():
    document, job = make("processing", worker_id="w1")
    state_of(job).fail(document, job, NOW, "ocr_failed", "message")
    assert (job.status, job.error_code, job.submitted_at, job.worker_id) == (
        "failed",
        "ocr_failed",
        NOW,
        None,
    )
    document, job = make("queued")
    state_of(job).fail(document, job, NOW, QUEUE_UNAVAILABLE, "message")
    assert job.submitted_at is None


def test_only_a_queue_failure_can_be_submitted_again():
    document, job = make("failed", error_code=QUEUE_UNAVAILABLE, error_message="x", progress=None)
    state_of(job).submit(document, job)
    assert (document.status, job.status, job.attempt_count) == ("queued", "queued", 2)
    assert job.error_code is None and job.error_message is None and job.finished_at is None
    document, job = make("failed", error_code="ocr_failed")
    with pytest.raises(InvalidTransition):
        state_of(job).submit(document, job)


def test_requeue_is_not_a_new_attempt():
    document, job = make("processing", worker_id="w1", lease_expires_at=NOW, progress=40)
    state_of(job).requeue(document, job)
    assert (document.status, job.status, job.attempt_count, job.submitted_at) == (
        "queued",
        "queued",
        1,
        NOW,
    )
    assert job.worker_id is job.lease_expires_at is job.progress is job.started_at is None
