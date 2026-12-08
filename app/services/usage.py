"""Workspace statistics for the Settings page: archive size, AI usage, and service status."""

from sqlalchemy import func, select

from app.models import ChatMessage, Document, DocumentPage, LlmUsage
from app.schemas.usage import AIUsage, ServiceStatus, WorkspaceUsage


def service_status(queue, ai) -> ServiceStatus:
    processing = queue.processing_mode if queue.available else "unavailable"
    return ServiceStatus(processing=processing, ai=ai.service_status or "unavailable")


class UsageService:
    def __init__(self, session, context):
        self.session, self.workspace_id = session, context.workspace_id

    async def summary(self, queue, ai) -> WorkspaceUsage:
        in_workspace = Document.workspace_id == self.workspace_id
        documents = await self.session.execute(
            select(
                func.count().filter(Document.deleted_at.is_(None)),
                func.count().filter(Document.deleted_at.is_not(None)),
                # Trashed files are still stored until purged, so they count towards storage.
                func.coalesce(func.sum(Document.size_bytes), 0),
            ).where(in_workspace)
        )
        active, trashed, storage = documents.one()
        pages = await self.session.scalar(
            select(func.count())
            .select_from(DocumentPage)
            .join(
                Document,
                (Document.id == DocumentPage.document_id)
                & (Document.workspace_id == DocumentPage.workspace_id),
            )
            .where(in_workspace, Document.deleted_at.is_(None))
        )
        month_start = func.date_trunc("month", func.now())
        ai_row = (
            await self.session.execute(
                select(
                    func.date_trunc("month", func.now()),
                    func.count(),
                    func.sum(ChatMessage.input_tokens),
                    func.sum(ChatMessage.output_tokens),
                    func.sum(ChatMessage.cost_usd),
                ).where(
                    ChatMessage.workspace_id == self.workspace_id,
                    ChatMessage.role == "assistant",
                    ChatMessage.created_at >= month_start,
                )
            )
        ).one()
        period_start, answers, input_tokens, output_tokens, cost = ai_row
        # Pages read by language models through users' own keys count towards the same figures.
        ocr_calls, ocr_in, ocr_out, ocr_cost = (
            await self.session.execute(
                select(
                    func.count(),
                    func.sum(LlmUsage.input_tokens),
                    func.sum(LlmUsage.output_tokens),
                    func.sum(LlmUsage.cost_usd),
                ).where(
                    LlmUsage.workspace_id == self.workspace_id,
                    LlmUsage.created_at >= month_start,
                )
            )
        ).one()

        def add(first, second):
            return None if first is None and second is None else (first or 0) + (second or 0)

        return WorkspaceUsage(
            documents=active,
            documents_in_trash=trashed,
            pages=pages,
            storage_bytes=storage,
            ai_this_month=AIUsage(
                period_start=period_start,
                answers=answers,
                ocr_requests=ocr_calls,
                input_tokens=add(input_tokens, ocr_in),
                output_tokens=add(output_tokens, ocr_out),
                cost_usd=add(cost, ocr_cost),
            ),
            services=service_status(queue, ai),
        )
