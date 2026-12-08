"""Fill a user's archive with the synthetic demo documents (``python -m app.cli seed-demo``).

Documents go through the normal storage and duplicate checks. Instead of waiting for a worker,
the seeder writes each file's own text as its pages and completes the job, labelled
``development_fake`` (no OCR ran). Running it again skips everything that already exists.
"""

import hashlib
import io
from dataclasses import dataclass, field
from uuid import uuid4

from sqlalchemy import func, select, text, update

from app.core.context import WorkspaceContext
from app.demo_data import DOCUMENTS, FOLDERS
from app.models import (
    Document,
    DocumentPage,
    DocumentTag,
    Folder,
    ProcessingJob,
    Tag,
    User,
    Workspace,
)
from app.repositories.archive import DocumentRepository, FolderRepository, TagRepository
from app.services.documents import DocumentService
from app.services.exceptions import DuplicateDocument, NotFound
from app.services.upload_validation import inspect_upload


@dataclass
class SeedReport:
    folders_created: list[str] = field(default_factory=list)
    documents_created: list[str] = field(default_factory=list)
    documents_skipped: list[str] = field(default_factory=list)


async def _context(session, email):
    user = await session.scalar(select(User).where(func.lower(User.email) == email.strip().lower()))
    if user is None:
        raise NotFound()
    workspace_id = await session.scalar(
        select(Workspace.id).where(Workspace.personal_owner_id == user.id)
    )
    if workspace_id is None:
        raise NotFound()
    return WorkspaceContext(workspace_id=workspace_id, user_id=user.id)


async def _named(session, context, model, repository, name, **values):
    conditions = [
        model.workspace_id == context.workspace_id,
        func.lower(func.btrim(model.name)) == name.strip().lower(),
    ]
    if model is Folder:
        parent_id = values.get("parent_id")
        conditions.append(
            Folder.parent_id.is_(None) if parent_id is None else Folder.parent_id == parent_id
        )
    existing = await session.scalar(select(model).where(*conditions))
    if existing:
        return existing, False
    if values:
        return await repository(session, context).create(name, **values), True
    return await repository(session, context).create(name), True


async def _upgrade_layout(sessions, context, duplicate, spec, folder_ids):
    """Older seeds had no subfolders: move a seeded document still in the parent folder."""
    parent_path = spec.folder.rpartition("/")[0] if spec.folder else ""
    if not parent_path:
        return
    async with sessions.begin() as session:
        await session.execute(
            update(Document)
            .where(
                Document.workspace_id == context.workspace_id,
                Document.id == duplicate.document_id,
                Document.folder_id == folder_ids[parent_path],
            )
            .values(folder_id=folder_ids[spec.folder])
        )


async def seed_demo_archive(sessions, storage, settings, email) -> SeedReport:
    report = SeedReport()
    async with sessions.begin() as session:
        context = await _context(session, email)
        folder_ids = {}
        for path, color in FOLDERS.items():
            parent_path, _, name = path.rpartition("/")
            folder, created = await _named(
                session,
                context,
                Folder,
                FolderRepository,
                name,
                color=color,
                parent_id=folder_ids.get(parent_path),
            )
            folder_ids[path] = folder.id
            if created:
                report.folders_created.append(path.replace("/", " › "))
        tag_ids = {}
        for name in sorted({tag for doc in DOCUMENTS for tag in doc.tags}):
            tag, _ = await _named(session, context, Tag, TagRepository, name)
            tag_ids[name] = tag.id

    documents = DocumentService(sessions, storage)
    for spec in DOCUMENTS:
        content, _ = spec.content()
        inspected = inspect_upload(io.BytesIO(content), settings)
        job_id = uuid4()
        # Seeding stays idempotent even when a seeded document sits in trash.
        async with sessions() as session:
            existing = await DocumentRepository(session, context).by_hash(
                hashlib.sha256(content).hexdigest(), include_trash=True
            )
        if existing is not None:
            report.documents_skipped.append(spec.title)
            await _upgrade_layout(
                sessions,
                context,
                DuplicateDocument(existing.id, in_trash=existing.deleted_at is not None),
                spec,
                folder_ids,
            )
            continue
        try:
            document = await documents.save(
                context,
                io.BytesIO(content),
                filename=spec.filename,
                media_type=inspected.media_type,
                page_count=inspected.page_count,
                folder_id=folder_ids.get(spec.folder),
                job_id=job_id,
                processing_mode="development_fake",
            )
        except DuplicateDocument as duplicate:
            report.documents_skipped.append(spec.title)
            await _upgrade_layout(sessions, context, duplicate, spec, folder_ids)
            continue
        page_texts = ["\n".join(lines) for lines in spec.pages][: inspected.page_count]
        async with sessions.begin() as session:
            for number, page_text in enumerate(page_texts, start=1):
                session.add(
                    DocumentPage(
                        workspace_id=context.workspace_id,
                        document_id=document.id,
                        page_number=number,
                        ocr_text=page_text,
                        language="deu" if spec.filename.startswith("Schreiben") else "eng",
                    )
                )
            for name in spec.tags:
                session.add(
                    DocumentTag(
                        workspace_id=context.workspace_id,
                        document_id=document.id,
                        tag_id=tag_ids[name],
                    )
                )
            metadata = {
                "dates": [spec.document_date.isoformat()],
                "amounts": [
                    {"value": value, "currency": currency} for value, currency in spec.amounts
                ],
                "senders": spec.senders,
            }
            values = {
                "status": "completed",
                "title": spec.title,
                "document_type": spec.document_type,
                "document_date": spec.document_date,
                "confirmed_metadata": metadata,
            }
            if spec.trashed:
                values["deleted_at"] = func.now()
                values["restore_until"] = func.now() + text("interval '720 hours'")
            await session.execute(
                update(Document)
                .where(Document.workspace_id == context.workspace_id, Document.id == document.id)
                .values(**values)
            )
            # The database clock keeps the job timestamps ordered after its creation.
            await session.execute(
                update(ProcessingJob)
                .where(
                    ProcessingJob.workspace_id == context.workspace_id,
                    ProcessingJob.id == job_id,
                )
                .values(
                    status="completed",
                    progress=100,
                    submitted_at=func.clock_timestamp(),
                    started_at=func.clock_timestamp(),
                    finished_at=func.clock_timestamp(),
                )
            )
        report.documents_created.append(spec.title)
    return report
