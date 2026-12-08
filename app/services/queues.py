"""Factory for the `JobQueue` that `create_app` uses (`OCR_PROCESSING_BACKEND`)."""

from collections.abc import Callable

from app.services.development_queue import DevelopmentQueue
from app.services.ports import ManagedQueue, UnavailableQueue
from app.services.postgres_queue import PostgresQueue


def create_queue(settings, sessions: Callable) -> ManagedQueue:
    """The worker's PostgreSQL queue, the in-process demo queue, or `UnavailableQueue`.

    `sessions` returns the session factory; it is only called once the app has started.
    """
    match settings.processing_backend:
        case "worker":
            return PostgresQueue()  # The worker claims these jobs from PostgreSQL.
        case "development_fake":
            return DevelopmentQueue(sessions, settings)  # Refuses production itself.
        case _:
            return UnavailableQueue()
