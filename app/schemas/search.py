from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from app.schemas.common import PageNumber, ResponseModel, Title
from app.schemas.documents import DocumentFilters


class SearchParams(DocumentFilters):
    q: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    sort_by: Literal["relevance", "created_at", "document_date"] = "relevance"
    sort_order: Literal["asc", "desc"] = "desc"


class SearchResult(ResponseModel):
    document_id: UUID
    document_title: Title
    page_number: PageNumber
    snippet: str = Field(max_length=1000, description="Plain text, never HTML highlighting.")
