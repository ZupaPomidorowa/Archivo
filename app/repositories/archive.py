import re
from collections.abc import Sequence
from datetime import timedelta
from uuid import UUID

from sqlalchemy import delete, func, literal, select, text, update

from app.models import Document, DocumentPage, DocumentTag, Folder, ProcessingJob, Tag
from app.repositories.base import WorkspaceRepositoryBase, paginate
from app.schemas.documents import DocumentFilters, DocumentListParams, DocumentUpdate
from app.schemas.jobs import JobListParams
from app.schemas.search import SearchParams
from app.services.exceptions import Conflict, NotFound


def document_filters(query, params: DocumentFilters):
    for field, column, operation in (
        ("folder_id", Document.folder_id, "eq"),
        ("document_type", Document.document_type, "eq"),
        ("uploaded_from", Document.created_at, "ge"),
        ("uploaded_to", Document.created_at, "le"),
        ("document_date_from", Document.document_date, "ge"),
        ("document_date_to", Document.document_date, "le"),
    ):
        value = getattr(params, field)
        if value is not None:
            query = query.where(getattr(column, f"__{operation}__")(value))
    for tag_id in set(params.tag_ids):
        query = query.where(
            select(DocumentTag.document_id)
            .where(
                DocumentTag.workspace_id == Document.workspace_id,
                DocumentTag.document_id == Document.id,
                DocumentTag.tag_id == tag_id,
            )
            .exists()
        )
    return query


def prefix_search_terms(query: str):
    """Use indexed full-text prefix matching for each plain search word."""
    words = re.findall(r"\w+", query, flags=re.UNICODE)
    return func.to_tsquery("simple", " & ".join(f"{word}:*" for word in words))


class DocumentRepository(WorkspaceRepositoryBase):
    async def trash_in_folders(
        self, folder_ids: Sequence[UUID], *, restore_window: timedelta
    ) -> int:
        """Trash active documents in these folders; preserve existing trash deadlines."""
        result = await self.session.execute(
            update(Document)
            .where(
                Document.workspace_id == self.workspace_id,
                Document.folder_id.in_(folder_ids),
                Document.deleted_at.is_(None),
            )
            .values(deleted_at=func.now(), restore_until=func.now() + restore_window)
            .execution_options(synchronize_session=False)
        )
        return result.rowcount

    def query(self, *, include_trash=False):
        query = select(Document).where(Document.workspace_id == self.workspace_id)
        return query if include_trash else query.where(Document.deleted_at.is_(None))

    async def get(self, document_id: UUID, *, include_trash=False, lock=False) -> Document:
        query = self.query(include_trash=include_trash).where(Document.id == document_id)
        if lock:
            query = query.execution_options(populate_existing=True)
        document = await self.session.scalar(query.with_for_update() if lock else query)
        if document is None:
            raise NotFound()
        return document

    async def by_hash(self, content_hash: str, *, include_trash=False) -> Document | None:
        """The active document with these bytes; trash counts only when asked for."""
        return await self.session.scalar(
            self.query(include_trash=include_trash).where(Document.content_hash == content_hash)
        )

    async def delete(self, document_id: UUID) -> Document:
        """Delete a locked document and its dependent rows; return its file metadata."""
        document = await self.get(document_id, lock=True)
        await self.session.delete(document)
        await self.session.flush()
        return document

    async def create(
        self, *, document_id, filename, media_type, stored_file, folder_id=None, page_count=None
    ) -> Document:
        document = Document(
            id=document_id,
            workspace_id=self.workspace_id,
            uploaded_by=self.context.user_id,
            original_filename=filename,
            media_type=media_type,
            size_bytes=stored_file.size_bytes,
            content_hash=stored_file.content_hash,
            original_storage_key=stored_file.key,
            folder_id=folder_id,
            page_count=page_count,
        )
        self.session.add(document)
        await self.session.flush()
        return document

    async def tag_ids(self, document_ids):
        rows = await self.session.execute(
            select(DocumentTag.document_id, DocumentTag.tag_id)
            .where(
                DocumentTag.workspace_id == self.workspace_id,
                DocumentTag.document_id.in_(document_ids),
            )
            .order_by(DocumentTag.tag_id)
        )
        result = {identifier: [] for identifier in document_ids}
        for document_id, tag_id in rows:
            result[document_id].append(tag_id)
        return result

    async def corrected_ids(self, document_ids) -> set[UUID]:
        """Documents with at least one corrected page; their searchable PDF shows OCR text."""
        if not document_ids:
            return set()
        rows = await self.session.scalars(
            select(DocumentPage.document_id)
            .where(
                DocumentPage.workspace_id == self.workspace_id,
                DocumentPage.document_id.in_(document_ids),
                DocumentPage.corrected_text.is_not(None),
            )
            .distinct()
        )
        return set(rows.all())

    async def list(self, params: DocumentListParams):
        query = self.query(include_trash=True).where(
            Document.deleted_at.is_not(None) if params.in_trash else Document.deleted_at.is_(None)
        )
        query = document_filters(query, params)
        if params.status is not None:
            query = query.where(Document.status == params.status)
        if params.without_folder:
            query = query.where(Document.folder_id.is_(None))
        if params.sort_by == "name":
            column = func.lower(func.coalesce(Document.title, Document.original_filename))
        else:
            column = getattr(Document, params.sort_by)
        order = getattr(column, params.sort_order)().nulls_last()
        return await paginate(
            self.session,
            query.order_by(order, Document.id),
            limit=params.limit,
            offset=params.offset,
        )

    async def update(self, document_id: UUID, changes: DocumentUpdate) -> Document:
        document = await self.get(document_id, lock=True)
        values = changes.model_dump(exclude_unset=True, mode="json")
        if "folder_id" in changes.model_fields_set and changes.folder_id is not None:
            await FolderRepository(self.session, self.context).get(changes.folder_id)
        if "tag_ids" in changes.model_fields_set:
            for tag_id in set(changes.tag_ids):
                await TagRepository(self.session, self.context).get(tag_id)
            await self.session.execute(
                delete(DocumentTag).where(
                    DocumentTag.workspace_id == self.workspace_id,
                    DocumentTag.document_id == document_id,
                )
            )
            self.session.add_all(
                [
                    DocumentTag(
                        workspace_id=self.workspace_id, document_id=document_id, tag_id=tag_id
                    )
                    for tag_id in set(changes.tag_ids)
                ]
            )
        for name in changes.model_fields_set - {"tag_ids"}:
            target = "confirmed_metadata" if name == "metadata" else name
            setattr(
                document, target, values[name] if name == "metadata" else getattr(changes, name)
            )
        await self.session.flush()
        return document


class NamedRepository(WorkspaceRepositoryBase):
    model = Folder

    async def get(self, identifier):
        item = await self.session.scalar(
            select(self.model).where(
                self.model.workspace_id == self.workspace_id, self.model.id == identifier
            )
        )
        if item is None:
            raise NotFound()
        return item

    async def list(self, *, limit=20, offset=0):
        return await paginate(
            self.session,
            select(self.model)
            .where(self.model.workspace_id == self.workspace_id)
            .order_by(self.model.name, self.model.id),
            limit=limit,
            offset=offset,
        )

    async def create(self, name: str):
        item = self.model(workspace_id=self.workspace_id, name=name.strip())
        self.session.add(item)
        await self.session.flush()
        return item

    async def rename(self, identifier, name: str):
        item = await self.get(identifier)
        item.name = name.strip()
        await self.session.flush()
        return item

    async def delete(self, identifier):
        await self.session.delete(await self.get(identifier))
        await self.session.flush()


class FolderRepository(NamedRepository):
    model = Folder

    async def create(self, name: str, color: str = "olive", parent_id=None):
        item = Folder(
            workspace_id=self.workspace_id, name=name.strip(), color=color, parent_id=parent_id
        )
        self.session.add(item)
        await self.session.flush()
        return item

    async def update(self, identifier, *, name=None, color=None, parent=False, parent_id=None):
        """`parent=True` applies `parent_id` (None moves to the top level)."""
        item = await self.get(identifier)
        if name is not None:
            item.name = name.strip()
        if color is not None:
            item.color = color
        if parent:
            item.parent_id = parent_id
        await self.session.flush()
        return item

    async def lock_tree(self):
        """Serialize folder moves/trash in this workspace so concurrent moves can't form a loop."""
        await self.session.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(str(self.workspace_id), 0)))
        )

    async def subtree_ids(self, folder_id) -> list:
        """The folder and all its descendants."""
        tree = (
            select(Folder.id)
            .where(Folder.workspace_id == self.workspace_id, Folder.id == folder_id)
            .cte("subtree", recursive=True)
        )
        tree = tree.union_all(
            select(Folder.id).where(
                Folder.workspace_id == self.workspace_id, Folder.parent_id == tree.c.id
            )
        )
        return list((await self.session.scalars(select(tree.c.id))).all())

    async def child_counts(self, folder_ids) -> dict:
        if not folder_ids:
            return {}
        rows = await self.session.execute(
            select(Folder.parent_id, func.count())
            .where(Folder.workspace_id == self.workspace_id, Folder.parent_id.in_(folder_ids))
            .group_by(Folder.parent_id)
        )
        return dict(rows.all())

    async def stats(self, folder_ids) -> dict:
        """{folder_id: (document_count, last_added_at)} for documents not in trash."""
        if not folder_ids:
            return {}
        rows = await self.session.execute(
            select(Document.folder_id, func.count(), func.max(Document.created_at))
            .where(
                Document.workspace_id == self.workspace_id,
                Document.folder_id.in_(folder_ids),
                Document.deleted_at.is_(None),
            )
            .group_by(Document.folder_id)
        )
        return {folder_id: (count, latest) for folder_id, count, latest in rows}

    async def document_types(self) -> list[str]:
        rows = await self.session.scalars(
            select(Document.document_type)
            .where(
                Document.workspace_id == self.workspace_id,
                Document.deleted_at.is_(None),
                Document.document_type.is_not(None),
            )
            .distinct()
            .order_by(Document.document_type)
        )
        return list(rows.all())


class TagRepository(NamedRepository):
    model = Tag


class PageRepository(WorkspaceRepositoryBase):
    def query(self):
        return (
            select(DocumentPage)
            .join(
                Document,
                (Document.id == DocumentPage.document_id)
                & (Document.workspace_id == DocumentPage.workspace_id),
            )
            .where(DocumentPage.workspace_id == self.workspace_id, Document.deleted_at.is_(None))
        )

    async def get(self, document_id, page_number, *, lock=False):
        query = self.query().where(
            DocumentPage.document_id == document_id, DocumentPage.page_number == page_number
        )
        if lock:
            query = query.execution_options(populate_existing=True)
        page = await self.session.scalar(query.with_for_update(of=DocumentPage) if lock else query)
        if page is None:
            raise NotFound()
        return page

    async def list(self, document_id, *, limit=20, offset=0):
        await DocumentRepository(self.session, self.context).get(document_id)
        return await paginate(
            self.session,
            self.query()
            .where(DocumentPage.document_id == document_id)
            .order_by(DocumentPage.page_number),
            limit=limit,
            offset=offset,
        )

    async def save_ocr(self, document_id, page_number, *, text, language=None, confidence=None):
        await DocumentRepository(self.session, self.context).get(document_id, lock=True)
        page = await self.session.scalar(
            self.query()
            .execution_options(populate_existing=True)
            .where(DocumentPage.document_id == document_id, DocumentPage.page_number == page_number)
        )
        if page is None:
            page = DocumentPage(
                workspace_id=self.workspace_id, document_id=document_id, page_number=page_number
            )
            self.session.add(page)
        else:
            page.revision += 1
        page.ocr_text, page.language, page.confidence = text, language, confidence
        page.ocr_model = None
        # A new OCR result must never overwrite manual corrections.
        await self.session.flush()
        return page

    async def correct(self, document_id, page_number, *, text, revision):
        page = await self.get(document_id, page_number, lock=True)
        if page.revision != revision:
            raise Conflict()
        page.corrected_text = text
        page.revision += 1
        await self.session.flush()
        return page

    async def search_results(self, params: SearchParams):
        """One row per matching page with a plain-text snippet (no highlight markup)."""
        terms = prefix_search_terms(params.q)
        effective = func.coalesce(DocumentPage.corrected_text, DocumentPage.ocr_text)
        snippet = func.ts_headline(
            "simple",
            effective,
            terms,
            literal(
                'StartSel="", StopSel="", MaxWords=30, MinWords=12, '
                'MaxFragments=2, FragmentDelimiter=" … "'
            ),
        )
        query = (
            select(
                DocumentPage.document_id,
                DocumentPage.page_number,
                func.coalesce(Document.title, Document.original_filename).label("document_title"),
                snippet.label("snippet"),
            )
            .join_from(
                DocumentPage,
                Document,
                (Document.id == DocumentPage.document_id)
                & (Document.workspace_id == DocumentPage.workspace_id),
            )
            .where(
                DocumentPage.workspace_id == self.workspace_id,
                Document.deleted_at.is_(None),
                DocumentPage.search_vector.op("@@")(terms),
            )
        )
        query = document_filters(query, params)
        sort = (
            func.ts_rank(DocumentPage.search_vector, terms)
            if params.sort_by == "relevance"
            else getattr(Document, params.sort_by)
        )
        return await paginate(
            self.session,
            query.order_by(
                getattr(sort, params.sort_order)().nulls_last(),
                DocumentPage.document_id,
                DocumentPage.page_number,
            ),
            limit=params.limit,
            offset=params.offset,
            mappings=True,
        )

    async def retrieve(self, words, *, limit=8):
        """Best pages matching any of the words, for chat context. Words must be plain \\w+."""
        if not words:
            return []
        terms = func.to_tsquery("simple", " | ".join(words))
        rows = await self.session.execute(
            self.query()
            .add_columns(func.ts_rank_cd(DocumentPage.search_vector, terms).label("rank"))
            .where(DocumentPage.search_vector.op("@@")(terms))
            .order_by(text("rank DESC"), DocumentPage.document_id, DocumentPage.page_number)
            .limit(limit)
        )
        return [row[0] for row in rows]

    async def search(self, params: SearchParams):
        terms = prefix_search_terms(params.q)
        query = self.query().where(DocumentPage.search_vector.op("@@")(terms))
        query = document_filters(query, params)
        sort = (
            func.ts_rank(DocumentPage.search_vector, terms)
            if params.sort_by == "relevance"
            else getattr(Document, params.sort_by)
        )
        return await paginate(
            self.session,
            query.order_by(
                getattr(sort, params.sort_order)().nulls_last(),
                DocumentPage.document_id,
                DocumentPage.page_number,
            ),
            limit=params.limit,
            offset=params.offset,
        )


class JobRepository(WorkspaceRepositoryBase):
    def query(self):
        return (
            select(ProcessingJob)
            .join(
                Document,
                (Document.id == ProcessingJob.document_id)
                & (Document.workspace_id == ProcessingJob.workspace_id),
            )
            .where(ProcessingJob.workspace_id == self.workspace_id, Document.deleted_at.is_(None))
        )

    async def get(self, job_id, *, lock=False):
        query = self.query().where(ProcessingJob.id == job_id)
        if lock:
            query = query.with_for_update(of=ProcessingJob).execution_options(
                populate_existing=True
            )
        job = await self.session.scalar(query)
        if job is None:
            raise NotFound()
        return job

    async def create(
        self,
        document_id,
        *,
        ocr_languages=(),
        job_id=None,
        processing_mode="external",
        ocr_mode="auto",
        ocr_models=(),
        ocr_preprocess=True,
        llm_models=(),
        created_by=None,
    ):
        await DocumentRepository(self.session, self.context).get(document_id, lock=True)
        job = ProcessingJob(
            workspace_id=self.workspace_id,
            document_id=document_id,
            ocr_languages=list(ocr_languages),
            processing_mode=processing_mode,
            ocr_mode=ocr_mode,
            ocr_models=list(ocr_models),
            ocr_preprocess=ocr_preprocess,
            llm_models=list(llm_models),
            created_by=created_by,
        )
        if job_id is not None:
            job.id = job_id
        self.session.add(job)
        await self.session.flush()
        return job

    async def list(self, params: JobListParams):
        query = self.query()
        if params.document_id is not None:
            await DocumentRepository(self.session, self.context).get(params.document_id)
            query = query.where(ProcessingJob.document_id == params.document_id)
        if params.status is not None:
            query = query.where(ProcessingJob.status == params.status)
        return await paginate(
            self.session,
            query.order_by(
                getattr(ProcessingJob.created_at, params.sort_order)(), ProcessingJob.id
            ),
            limit=params.limit,
            offset=params.offset,
        )
