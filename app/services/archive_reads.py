from app.repositories.archive import DocumentRepository, JobRepository, PageRepository
from app.schemas.common import PaginatedResponse
from app.schemas.documents import DocumentRead
from app.schemas.jobs import JobRead, ProcessingError
from app.schemas.pages import PageRead


def document_response(document, tags, *, corrected=False):
    # Explicitly project renamed/computed fields; Base.metadata is not document metadata.
    computed = {"metadata", "tag_ids", "searchable_pdf_available", "searchable_pdf_outdated"}
    fields = {
        name: getattr(document, name) for name in DocumentRead.model_fields if name not in computed
    }
    available = document.searchable_pdf_storage_key is not None
    return DocumentRead(
        **fields,
        metadata=document.confirmed_metadata,
        tag_ids=tags,
        searchable_pdf_available=available,
        searchable_pdf_outdated=available and corrected,
    )


def job_response(job):
    fields = {
        name: getattr(job, name)
        for name in JobRead.model_fields
        if name not in {"error", "can_resubmit"}
    }
    error = (
        ProcessingError(code=job.error_code, message=job.error_message) if job.error_code else None
    )
    can_resubmit = (
        (job.status == "queued" and job.submitted_at is None)
        or (job.status == "failed" and job.error_code == "queue_unavailable")
        or (job.processing_mode == "development_fake" and job.status in {"queued", "processing"})
    )
    return JobRead(**fields, error=error, can_resubmit=can_resubmit)


class ArchiveReadService:
    def __init__(self, session, context):
        self.documents = DocumentRepository(session, context)
        self.jobs = JobRepository(session, context)
        self.pages = PageRepository(session, context)

    async def document(self, document_id):
        document = await self.documents.get(document_id)
        tags = await self.documents.tag_ids([document_id])
        corrected = await self.documents.corrected_ids([document_id])
        return document_response(document, tags[document_id], corrected=document_id in corrected)

    async def list_documents(self, params):
        page = await self.documents.list(params)
        ids = [doc.id for doc in page.items]
        tags = await self.documents.tag_ids(ids)
        corrected = await self.documents.corrected_ids(ids)
        return PaginatedResponse[DocumentRead](
            items=[
                document_response(doc, tags[doc.id], corrected=doc.id in corrected)
                for doc in page.items
            ],
            total=page.total,
            limit=page.limit,
            offset=page.offset,
        )

    async def job(self, job_id):
        return job_response(await self.jobs.get(job_id))

    async def list_jobs(self, params):
        page = await self.jobs.list(params)
        return PaginatedResponse[JobRead](
            items=[job_response(job) for job in page.items],
            total=page.total,
            limit=page.limit,
            offset=page.offset,
        )

    async def page(self, document_id, page_number):
        return PageRead.model_validate(await self.pages.get(document_id, page_number))

    async def list_pages(self, document_id, params):
        # Checks the document first: an unknown or trashed document is 404, not an empty list.
        page = await self.pages.list(document_id, limit=params.limit, offset=params.offset)
        return PaginatedResponse[PageRead](
            items=[PageRead.model_validate(item) for item in page.items],
            total=page.total,
            limit=page.limit,
            offset=page.offset,
        )
