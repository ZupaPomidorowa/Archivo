import asyncio
from uuid import uuid4

from app.core.config import Settings
from app.main import create_app
from app.services.development_ai import DevelopmentArchiveAI
from app.services.ports import UnavailableQueue
from app.services.postgres_queue import PostgresQueue
from app.services.queues import create_queue
from app.services.usage import service_status


def test_worker_backend_selects_postgres_queue(settings):
    settings.processing_backend = "worker"
    queue = create_app(settings).state.queue
    assert isinstance(queue, PostgresQueue)
    assert queue.processing_mode == "external"
    assert service_status(queue, DevelopmentArchiveAI()).processing == "external"


def test_injected_queue_wins_over_configuration(settings):
    settings.processing_backend = "worker"
    queue = UnavailableQueue()
    assert create_app(settings, queue=queue).state.queue is queue


def test_unavailable_backend_builds_the_null_queue(settings):
    settings.processing_backend = "unavailable"
    queue = create_queue(settings, lambda: None)
    assert isinstance(queue, UnavailableQueue) and not queue.has_job(uuid4())
    # Jobs uploaded meanwhile stay worker jobs; the status still says processing is off.
    assert queue.processing_mode == "external"
    assert service_status(queue, DevelopmentArchiveAI()).processing == "unavailable"


def test_worker_backend_is_allowed_in_production():
    settings = Settings(
        _env_file=None,
        environment="production",
        session_secret="x" * 40,
        public_base_url="https://archive.example.org",
        processing_backend="worker",
    )
    assert isinstance(create_app(settings).state.queue, PostgresQueue)


def test_submit_acknowledges_without_io():
    identifiers = {"workspace_id": uuid4(), "document_id": uuid4(), "job_id": uuid4()}
    queue = PostgresQueue()
    assert asyncio.run(queue.submit(**identifiers)) is None
    assert asyncio.run(queue.submit(**identifiers)) is None  # Repeats are harmless.
