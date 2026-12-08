import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api.routers.archive import router as archive_router
from app.api.routers.auth import router as auth_router
from app.api.routers.chat import router as chat_router
from app.api.routers.documents import router as document_router
from app.api.routers.ocr import openrouter as openrouter_router
from app.api.routers.ocr import router as ocr_router
from app.api.routers.system import api_router, health_router
from app.core.config import PROJECT_ROOT, Settings
from app.core.database import create_database_engine, create_session_factory
from app.core.errors import register_exception_handlers
from app.core.openapi import configure_openapi
from app.llm.assistant import create_archive_ai
from app.middleware.auth_context import AuthContextMiddleware
from app.middleware.request_context import RequestContextMiddleware
from app.middleware.upload_limits import UploadLimitMiddleware
from app.schemas.errors import ErrorResponse
from app.services.auth import AuthService
from app.services.development_ai import DevelopmentArchiveAI
from app.services.mail import ResetMailer, create_mailer
from app.services.ports import ArchiveAI, JobQueue
from app.services.queues import create_queue
from app.services.storage import FileStorage, LocalFileStorage
from app.services.throttling import AuthThrottle
from app.services.trash import TrashPurgeService, purge_periodically

logger = logging.getLogger("ocr.lifecycle")
FRONTEND_PATH = PROJECT_ROOT / "frontend"


class RevalidatedStaticFiles(StaticFiles):
    """Make browsers revalidate frontend assets so an update never mixes old and new modules."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def create_app(
    settings: Settings | None = None,
    *,
    storage: FileStorage | None = None,
    queue: JobQueue | None = None,
    ai: ArchiveAI | None = None,
    mailer: ResetMailer | None = None,
) -> FastAPI:
    """Build the application without opening database connections at import time."""
    settings = settings if settings is not None else Settings()
    if settings.environment == "production" and (
        settings.processing_backend == "development_fake"
        or (queue is not None and queue.processing_mode == "development_fake")
    ):
        raise ValueError("Development fake processing is disabled in production.")
    if settings.environment == "production" and isinstance(ai, DevelopmentArchiveAI):
        raise ValueError("The development fake AI is disabled in production.")
    logging.basicConfig(
        level=settings.log_level,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = create_database_engine(settings)
        app.state.database_engine = engine
        app.state.session_factory = create_session_factory(engine)
        app.state.auth = AuthService(app.state.session_factory, settings, app.state.mailer)
        app.state.throttle = AuthThrottle(
            app.state.session_factory, settings.session_secret.get_secret_value()
        )
        purge_task = None
        # Only a queue the app built itself is started and closed here (the demo queue).
        owned_queue = app.state.queue if queue is None else None
        try:
            if owned_queue is not None:
                await owned_queue.start()
            try:
                await asyncio.to_thread(settings.storage_path.mkdir, parents=True, exist_ok=True)
            except OSError:
                # Keep liveness/docs accessible; readiness will explain the unavailable storage.
                logger.warning("storage_initialization_failed")
            if settings.trash_purge_interval_seconds > 0:
                purge = TrashPurgeService(app.state.session_factory, app.state.storage)
                purge_task = asyncio.create_task(
                    purge_periodically(purge, settings.trash_purge_interval_seconds)
                )
            yield
        finally:
            if purge_task is not None:
                purge_task.cancel()
                await asyncio.gather(purge_task, return_exceptions=True)
            if owned_queue is not None:
                await owned_queue.close()
            await engine.dispose()

    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        description="API for a searchable archive of scanned documents.",
        lifespan=lifespan,
        responses={
            422: {"model": ErrorResponse, "description": "Request validation failed"},
            500: {"model": ErrorResponse, "description": "Unexpected server error"},
        },
    )
    app.state.settings = settings
    app.state.storage = storage if storage is not None else LocalFileStorage(settings.storage_path)
    app.state.queue = (
        queue if queue is not None else create_queue(settings, lambda: app.state.session_factory)
    )
    if ai is None:
        # Server model, else each user's own OpenRouter key, else the development fake.
        ai = create_archive_ai(settings, lambda: app.state.session_factory)
    app.state.ai = ai
    app.state.mailer = mailer if mailer is not None else create_mailer(settings)
    register_exception_handlers(app)
    app.add_middleware(UploadLimitMiddleware)
    app.add_middleware(AuthContextMiddleware)
    app.add_middleware(RequestContextMiddleware)

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Content-Type", "Authorization", "X-CSRF-Token", "X-Workspace-ID"],
            expose_headers=["X-Request-ID", "Location"],
        )

    app.include_router(health_router)
    versioned_router = APIRouter(prefix="/api/v1")
    versioned_router.include_router(api_router)
    versioned_router.include_router(auth_router)
    versioned_router.include_router(document_router)
    versioned_router.include_router(archive_router)
    versioned_router.include_router(chat_router)
    versioned_router.include_router(ocr_router)
    versioned_router.include_router(openrouter_router)
    app.include_router(versioned_router)

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(FRONTEND_PATH / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/static", RevalidatedStaticFiles(directory=FRONTEND_PATH), name="static")
    configure_openapi(app)
    return app
