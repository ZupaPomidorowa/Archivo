from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.api.contracts.common import ERRORS
from app.api.contracts.examples import CHAT_EXAMPLE, json_example
from app.api.dependencies import get_ai, require_csrf, require_workspace
from app.core.context import WorkspaceContext
from app.schemas.chat import (
    ChatReply,
    ConversationCreate,
    ConversationRead,
    MessageCreate,
    MessageRead,
)
from app.schemas.common import PaginatedResponse, PaginationParams
from app.services.chat import ChatService
from app.services.ports import ArchiveAI

router = APIRouter(
    prefix="/conversations",
    tags=["Chat"],
    dependencies=[Depends(require_workspace)],
    responses={code: ERRORS[code] for code in (401, 403, 404, 422, 500)},
)
CSRF = [Depends(require_csrf)]


def chat_service(
    request: Request,
    context: Annotated[WorkspaceContext, Depends(require_workspace)],
    ai: Annotated[ArchiveAI, Depends(get_ai)],
) -> ChatService:
    return ChatService(request.app.state.session_factory, ai, context)


Chat = Annotated[ChatService, Depends(chat_service)]
Pagination = Annotated[PaginationParams, Query()]


@router.post(
    "",
    response_model=ConversationRead,
    status_code=201,
    dependencies=CSRF,
    summary="Start an archive conversation",
)
async def create_conversation(body: ConversationCreate, service: Chat):
    """A conversation without a title takes its first question as the title."""
    return await service.create(body.title)


@router.get("", response_model=PaginatedResponse[ConversationRead], summary="List conversations")
async def list_conversations(service: Chat, params: Pagination):
    """Sort by updated_at descending, then ID ascending."""
    return await service.list(params)


@router.get("/{conversation_id}", response_model=ConversationRead, summary="Read a conversation")
async def read_conversation(conversation_id: UUID, service: Chat):
    return await service.get(conversation_id)


@router.get(
    "/{conversation_id}/messages",
    response_model=PaginatedResponse[MessageRead],
    summary="Read conversation history",
)
async def list_messages(conversation_id: UUID, service: Chat, params: Pagination):
    """Oldest first; a question precedes its answer. Citations to trashed documents are hidden."""
    return await service.messages(conversation_id, params)


@router.post(
    "/{conversation_id}/messages",
    response_model=ChatReply,
    dependencies=CSRF,
    responses={200: json_example(CHAT_EXAMPLE), 503: ERRORS[503]},
    summary="Ask a question about the archive",
)
async def send_message(conversation_id: UUID, body: MessageCreate, service: Chat):
    """Return the saved user message and assistant answer (no streaming).

    Retrieval uses only authorized, non-trashed pages of the active workspace. Citations are
    kept only if they reference one of those pages at the retrieved revision, and quotes only
    if they appear on that page. With no relevant pages the answer says so, cites nothing, and
    no AI call is made. If the AI adapter is unavailable the response is 503 and nothing is
    saved. Provider connections, retries, caching, and usage tracking live in `app/llm`.
    """
    return await service.send(conversation_id, body.content)
