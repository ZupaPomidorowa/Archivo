from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.contracts.common import ERRORS
from app.api.dependencies import get_storage, require_csrf, require_workspace
from app.core.context import WorkspaceContext
from app.core.database import get_session
from app.schemas.common import PaginatedResponse, PaginationParams
from app.schemas.folders import FolderCreate, FolderRead, FolderTrashed, FolderUpdate
from app.schemas.search import SearchParams, SearchResult
from app.schemas.tags import TagCreate, TagRead, TagUpdate
from app.schemas.trash import TrashEmptied
from app.schemas.usage import WorkspaceUsage
from app.services.organization import FolderService, TagService
from app.services.search import SearchService
from app.services.storage import FileStorage
from app.services.trash import TrashPurgeService
from app.services.usage import UsageService

router = APIRouter(
    dependencies=[Depends(require_workspace)],
    responses={code: ERRORS[code] for code in (401, 403, 404, 422, 500)},
)
Context = Annotated[WorkspaceContext, Depends(require_workspace)]
Session = Annotated[AsyncSession, Depends(get_session)]
Storage = Annotated[FileStorage, Depends(get_storage)]
Pagination = Annotated[PaginationParams, Query()]
CSRF = [Depends(require_csrf)]


def folders(request: Request, context: Context) -> FolderService:
    return FolderService(request.app.state.session_factory, context)


def tags(request: Request, context: Context) -> TagService:
    return TagService(request.app.state.session_factory, context)


Folders = Annotated[FolderService, Depends(folders)]
Tags = Annotated[TagService, Depends(tags)]


@router.get(
    "/folders",
    response_model=PaginatedResponse[FolderRead],
    tags=["Organization"],
    summary="List folders",
)
async def list_folders(service: Folders, params: Pagination):
    """Folders are flat. Sorted by name ascending, then ID."""
    return await service.list(params)


@router.post(
    "/folders",
    response_model=FolderRead,
    status_code=201,
    dependencies=CSRF,
    tags=["Organization"],
    responses={409: ERRORS[409]},
    summary="Create a folder",
)
async def create_folder(body: FolderCreate, service: Folders):
    """Names are unique per workspace ignoring case and surrounding spaces (409 otherwise).

    `color` is one of the palette names (default olive).
    """
    return await service.create(body.name, body.color, body.parent_id)


@router.patch(
    "/folders/{folder_id}",
    response_model=FolderRead,
    dependencies=CSRF,
    tags=["Organization"],
    responses={409: ERRORS[409]},
    summary="Rename, recolor, or move a folder",
)
async def update_folder(folder_id: UUID, body: FolderUpdate, service: Folders):
    """Send any of `name`, `color`, `parent_id`; omitted fields stay unchanged.

    `parent_id: null` moves the folder to the top level. Moving it into itself or one of its
    subfolders returns 409 invalid_move. Names must be unique among siblings (409).
    """
    return await service.update(folder_id, body)


@router.delete(
    "/folders/{folder_id}",
    status_code=204,
    response_class=Response,
    dependencies=CSRF,
    tags=["Organization"],
    summary="Delete a folder",
)
async def delete_folder(folder_id: UUID, service: Folders):
    """Remove the folder and its subfolders; their documents stay in the archive, at the top
    level."""
    await service.delete(folder_id)


@router.post(
    "/folders/{folder_id}/trash",
    response_model=FolderTrashed,
    dependencies=CSRF,
    tags=["Organization"],
    summary="Trash a folder with its documents",
)
async def trash_folder(folder_id: UUID, service: Folders):
    """Move every document in the folder and its subfolders to trash (restorable for 30 days,
    returning at the top level), then remove the folder and its subfolders."""
    return await service.trash(folder_id)


@router.get(
    "/document-types",
    response_model=list[str],
    tags=["Organization"],
    summary="List document types in use",
)
async def document_types(service: Folders):
    """Distinct document types of non-trashed documents, alphabetically (for filters)."""
    return await service.document_types()


@router.get(
    "/tags", response_model=PaginatedResponse[TagRead], tags=["Organization"], summary="List tags"
)
async def list_tags(service: Tags, params: Pagination):
    """Sorted by name ascending, then ID."""
    return await service.list(params)


@router.post(
    "/tags",
    response_model=TagRead,
    status_code=201,
    dependencies=CSRF,
    tags=["Organization"],
    responses={409: ERRORS[409]},
    summary="Create a tag",
)
async def create_tag(body: TagCreate, service: Tags):
    return await service.create(body.name)


@router.patch(
    "/tags/{tag_id}",
    response_model=TagRead,
    dependencies=CSRF,
    tags=["Organization"],
    responses={409: ERRORS[409]},
    summary="Rename a tag",
)
async def update_tag(tag_id: UUID, body: TagUpdate, service: Tags):
    return await service.rename(tag_id, body.name)


@router.delete(
    "/tags/{tag_id}",
    status_code=204,
    response_class=Response,
    dependencies=CSRF,
    tags=["Organization"],
    summary="Delete a tag",
)
async def delete_tag(tag_id: UUID, service: Tags):
    """Remove the tag and its assignments; documents stay."""
    await service.delete(tag_id)


@router.get(
    "/search",
    response_model=PaginatedResponse[SearchResult],
    tags=["Search"],
    summary="Search document page contents",
)
async def search(context: Context, session: Session, params: Annotated[SearchParams, Query()]):
    """Search effective page text (corrections win) in the active workspace, excluding trash.

    All words must occur on the page. Matching is case-insensitive per word, without stemming
    or diacritic folding, in every OCR language ("simple" configuration). One result per page;
    total counts matching pages. Date ranges are inclusive; all selected tags must match.
    Ties sort by document ID then page number; null document dates sort last. Snippets are
    plain text.
    """
    return await SearchService(session, context).search(params)


@router.delete(
    "/trash",
    response_model=TrashEmptied,
    dependencies=CSRF,
    tags=["Trash"],
    summary="Empty the trash",
)
async def empty_trash(request: Request, context: Context, storage: Storage):
    """Permanently delete every trashed document of the workspace, with its files."""
    service = TrashPurgeService(request.app.state.session_factory, storage)
    return TrashEmptied(deleted=await service.delete_forever(context))


@router.delete(
    "/trash/{document_id}",
    status_code=204,
    response_class=Response,
    dependencies=CSRF,
    tags=["Trash"],
    responses={409: ERRORS[409]},
    summary="Delete a trashed document forever",
)
async def delete_forever(document_id: UUID, request: Request, context: Context, storage: Storage):
    """Only documents already in trash (409 not_in_trash otherwise). This cannot be undone."""
    service = TrashPurgeService(request.app.state.session_factory, storage)
    await service.delete_forever(context, document_id)


@router.get("/usage", response_model=WorkspaceUsage, tags=["Usage"], summary="Archive and AI usage")
async def usage(request: Request, context: Context, session: Session):
    """Documents, pages, stored bytes, this month's chat answers with token/cost totals (null
    until a provider reports them), and whether processing and AI services are configured."""
    return await UsageService(session, context).summary(
        request.app.state.queue, request.app.state.ai
    )
