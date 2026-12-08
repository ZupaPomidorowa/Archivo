"""Archive chat: retrieve authorized pages, ask the AI adapter, keep only verified citations."""

import re
import unicodedata

from sqlalchemy import func, select, update

from app.models import Conversation, MessageCitation
from app.repositories.accounts import WorkspaceRepository
from app.repositories.archive import DocumentRepository, PageRepository
from app.repositories.chat import ConversationRepository
from app.schemas.chat import ChatReply, Citation, ConversationRead, MessageRead
from app.schemas.common import PaginatedResponse
from app.services.exceptions import NotFound
from app.services.ports import AIAnswer, SourcePage

MAX_SOURCES = 8
MAX_SOURCE_CHARS = 4000
MAX_QUOTE_CHARS = 300
MAX_TERMS = 12
NO_SOURCES_ANSWER = (
    "I couldn't find anything in your documents that answers this. Try other words, or check "
    "that the relevant documents have finished processing and are not in trash."
)
# Common words that would otherwise match almost every page (English, German, Polish).
STOPWORDS = frozenset(
    """a about after all also am an and any are as at be been but by can could did do does for
    from had has have how i if in into is it its me my no not of on or our so than that the their
    them then there these they this to up us was we were what when where which who why will with
    would you your der die das und ist ein eine nicht mit von zu den dem des im auf für wie was
    wer wann ich du sie es wir ihr i w z na do nie się to jest że jak co czy ile kiedy o od po
    dla""".split()
)


def question_terms(question: str) -> list[str]:
    """Distinct lowercase words (letters/digits only, so they are safe inside to_tsquery)."""
    words = re.findall(r"\w+", unicodedata.normalize("NFC", question.lower()))
    terms = []
    for word in words:
        word = word.strip("_")
        if len(word) < 2 or word in STOPWORDS or word in terms:
            continue
        terms.append(word)
    return terms[:MAX_TERMS]


def normalize(value: str) -> str:
    return " ".join(value.split()).casefold()


def message_read(message, citations=()):
    return MessageRead(
        id=message.id,
        conversation_id=message.conversation_id,
        role=message.role,
        content=message.content,
        created_at=message.created_at,
        citations=[
            Citation(
                document_id=citation.document_id,
                document_title=citation.document_title,
                page_number=citation.page_number,
                quote=citation.quote,
            )
            for citation in citations
        ],
    )


class ChatService:
    def __init__(self, sessions, ai, context):
        self.sessions, self.ai, self.context = sessions, ai, context

    async def _require_access(self, session):
        await WorkspaceRepository(session).require_access(
            self.context.user_id, self.context.workspace_id
        )

    async def create(self, title=None) -> ConversationRead:
        async with self.sessions.begin() as session:
            await self._require_access(session)
            conversation = await ConversationRepository(session, self.context).create(title)
            await session.refresh(conversation)
            return ConversationRead.model_validate(conversation)

    async def list(self, params):
        async with self.sessions() as session:
            page = await ConversationRepository(session, self.context).list(
                limit=params.limit, offset=params.offset
            )
            return PaginatedResponse[ConversationRead](
                items=[ConversationRead.model_validate(item) for item in page.items],
                total=page.total,
                limit=page.limit,
                offset=page.offset,
            )

    async def get(self, conversation_id) -> ConversationRead:
        async with self.sessions() as session:
            conversation = await ConversationRepository(session, self.context).get(conversation_id)
            return ConversationRead.model_validate(conversation)

    async def messages(self, conversation_id, params):
        async with self.sessions() as session:
            repository = ConversationRepository(session, self.context)
            page = await repository.messages(
                conversation_id, limit=params.limit, offset=params.offset
            )
            citations = {
                message.id: await repository.citations(message.id)
                for message in page.items
                if message.role == "assistant"
            }
            return PaginatedResponse[MessageRead](
                items=[message_read(m, citations.get(m.id, ())) for m in page.items],
                total=page.total,
                limit=page.limit,
                offset=page.offset,
            )

    async def _retrieve(self, conversation_id, question):
        """Authorized, non-trashed pages of this workspace only, with titles for citations."""
        async with self.sessions() as session:
            await self._require_access(session)
            await ConversationRepository(session, self.context).get(conversation_id)
            pages = await PageRepository(session, self.context).retrieve(
                question_terms(question), limit=MAX_SOURCES
            )
            titles = {}
            for page in pages:
                if page.document_id not in titles:
                    document = await DocumentRepository(session, self.context).get(page.document_id)
                    titles[page.document_id] = document.title or document.original_filename
            sources = tuple(
                SourcePage(
                    document_id=page.document_id,
                    page_number=page.page_number,
                    revision=page.revision,
                    text=page.effective_text[:MAX_SOURCE_CHARS],
                    title=titles[page.document_id],
                )
                for page in pages
                if page.effective_text.strip()
            )
            return sources, titles

    def _verified_citations(self, answer: AIAnswer, sources, titles):
        """Keep citations that point at a provided source revision; drop everything else."""
        allowed = {(s.document_id, s.page_number, s.revision): s for s in sources}
        verified, seen = [], set()
        for citation in answer.citations:
            key = (citation.document_id, citation.page_number, citation.revision)
            source = allowed.get(key)
            if source is None or key[:2] in seen:
                continue
            seen.add(key[:2])
            quote = " ".join((citation.text or "").split())[:MAX_QUOTE_CHARS] or None
            # A quote is shown only if it really appears on the cited page.
            if quote and normalize(quote) not in normalize(source.text):
                quote = None
            verified.append((source, titles[source.document_id], quote))
        return verified[:50]

    async def send(self, conversation_id, content) -> ChatReply:
        sources, titles = await self._retrieve(conversation_id, content)
        if sources:
            # The AI call runs outside any transaction; nothing is saved if it fails.
            answer = await self.ai.answer(self.context, content, sources)
            citations = self._verified_citations(answer, sources, titles)
            text = answer.text.strip()[:64000] or NO_SOURCES_ANSWER
            usage = answer.usage
        else:
            citations, text, usage = [], NO_SOURCES_ANSWER, None

        async with self.sessions.begin() as session:
            await self._require_access(session)
            repository = ConversationRepository(session, self.context)
            conversation = await repository.get(conversation_id)
            user = await repository.add_message(conversation_id, role="user", content=content)
            assistant = await repository.add_message(
                conversation_id, role="assistant", content=text, usage=usage
            )
            position = 0
            for source, title, quote in citations:
                try:
                    await repository.add_citation(
                        assistant.id,
                        position=position + 1,
                        document_id=source.document_id,
                        page_number=source.page_number,
                        document_title=title[:255],
                        quote=quote,
                    )
                    position += 1
                except NotFound:
                    continue  # Trashed or purged since retrieval: never cite it.
            values = {"updated_at": func.now()}
            if conversation.title is None:
                values["title"] = " ".join(content.split())[:80]
            await session.execute(
                update(Conversation)
                .where(
                    Conversation.workspace_id == self.context.workspace_id,
                    Conversation.id == conversation_id,
                )
                .values(**values)
                .execution_options(synchronize_session=False)
            )
            await session.flush()
            saved = (
                await session.scalars(
                    select(MessageCitation)
                    .where(
                        MessageCitation.workspace_id == self.context.workspace_id,
                        MessageCitation.message_id == assistant.id,
                    )
                    .order_by(MessageCitation.position)
                )
            ).all()
            for message in (user, assistant):
                await session.refresh(message, ["created_at"])
            return ChatReply(
                user_message=message_read(user),
                assistant_message=message_read(assistant, saved),
            )
