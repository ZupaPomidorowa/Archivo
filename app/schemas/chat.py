from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, StringConstraints, computed_field, model_validator

from app.schemas.common import PageNumber, RequestModel, ResponseModel, Timestamp, Title


class ConversationCreate(RequestModel):
    title: Title | None = None


class ConversationRead(ResponseModel):
    id: UUID
    workspace_id: UUID
    title: Title | None = None
    created_at: Timestamp
    updated_at: Timestamp


class Citation(ResponseModel):
    document_id: UUID
    document_title: Title
    page_number: PageNumber
    quote: str | None = Field(default=None, max_length=2000)

    @computed_field(
        description="API reference; the UI opens its viewer using the document/page IDs."
    )
    @property
    def source_url(self) -> str:
        return f"/api/v1/documents/{self.document_id}/pages/{self.page_number}"


class MessageCreate(RequestModel):
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]


class MessageRead(ResponseModel):
    id: UUID
    conversation_id: UUID
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=64000)
    created_at: Timestamp
    citations: list[Citation] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def user_messages_have_no_citations(self) -> Self:
        if self.role == "user" and self.citations:
            raise ValueError("Only assistant messages may include citations.")
        return self


class ChatReply(ResponseModel):
    user_message: MessageRead
    assistant_message: MessageRead

    @model_validator(mode="after")
    def validate_message_pair(self) -> Self:
        if self.user_message.role != "user" or self.assistant_message.role != "assistant":
            raise ValueError("Chat replies require one user message and one assistant message.")
        if self.user_message.conversation_id != self.assistant_message.conversation_id:
            raise ValueError("Both messages must belong to the same conversation.")
        return self
