from fastapi import APIRouter, Request, Response

from app import __version__
from app.schemas.system import (
    DemoLimits,
    HealthResponse,
    ReadinessResponse,
    ServiceInfo,
    UploadOptions,
)
from app.services.readiness import check_readiness

health_router = APIRouter(tags=["Health"])
api_router = APIRouter(tags=["Service"])


@health_router.get("/health", response_model=HealthResponse, summary="Check server liveness")
async def health() -> HealthResponse:
    """Return success while the HTTP server is running, independently of dependencies."""
    return HealthResponse()


@health_router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={503: {"model": ReadinessResponse, "description": "A dependency is unavailable"}},
    summary="Check database and file storage availability",
)
async def ready(request: Request, response: Response) -> ReadinessResponse:
    settings = request.app.state.settings
    result = await check_readiness(
        request.app.state.database_engine,
        settings.storage_path,
        settings.readiness_timeout_seconds,
    )
    response.headers["Cache-Control"] = "no-store"
    if result.status != "ready":
        response.status_code = 503
    return result


@api_router.get("/info", response_model=ServiceInfo, summary="Get service information")
async def info(request: Request) -> ServiceInfo:
    """Public limits the upload form needs before sending files; no account data."""
    settings = request.app.state.settings
    return ServiceInfo(
        name=settings.app_name,
        version=__version__,
        uploads=UploadOptions(
            max_upload_bytes=settings.max_upload_bytes,
            max_document_pages=settings.max_document_pages,
            supported_ocr_languages=settings.supported_ocr_languages,
        ),
        demo=DemoLimits(
            max_accounts=settings.temporary_account_limit,
            account_lifetime_seconds=settings.temporary_account_lifetime_seconds,
        )
        if settings.temporary_account_limit or settings.temporary_account_lifetime_seconds
        else None,
    )
