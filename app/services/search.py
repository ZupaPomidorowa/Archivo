"""Full-text search over effective page text (corrections win over OCR output)."""

from app.repositories.archive import PageRepository
from app.schemas.common import PaginatedResponse
from app.schemas.search import SearchResult

SNIPPET_LIMIT = 1000


class SearchService:
    def __init__(self, session, context):
        self.pages = PageRepository(session, context)

    async def search(self, params) -> PaginatedResponse[SearchResult]:
        page = await self.pages.search_results(params)
        return PaginatedResponse[SearchResult](
            items=[
                SearchResult(
                    document_id=row["document_id"],
                    document_title=row["document_title"],
                    page_number=row["page_number"],
                    snippet=" ".join(row["snippet"].split())[:SNIPPET_LIMIT],
                )
                for row in page.items
            ],
            total=page.total,
            limit=page.limit,
            offset=page.offset,
        )
