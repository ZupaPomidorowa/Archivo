from sqlalchemy import case, select

from app.models import ChatMessage, Conversation, Document, MessageCitation
from app.repositories.archive import PageRepository
from app.repositories.base import WorkspaceRepositoryBase, paginate
from app.services.exceptions import NotFound


class ConversationRepository(WorkspaceRepositoryBase):
    async def get(self, conversation_id):
        conversation = await self.session.scalar(
            select(Conversation).where(
                Conversation.workspace_id == self.workspace_id, Conversation.id == conversation_id
            )
        )
        if conversation is None:
            raise NotFound()
        return conversation

    async def create(self, title=None):
        conversation = Conversation(
            workspace_id=self.workspace_id, created_by=self.context.user_id, title=title
        )
        self.session.add(conversation)
        await self.session.flush()
        return conversation

    async def list(self, *, limit=20, offset=0):
        return await paginate(
            self.session,
            select(Conversation)
            .where(Conversation.workspace_id == self.workspace_id)
            .order_by(Conversation.updated_at.desc(), Conversation.id),
            limit=limit,
            offset=offset,
        )

    async def messages(self, conversation_id, *, limit=20, offset=0):
        await self.get(conversation_id)
        return await paginate(
            self.session,
            select(ChatMessage)
            .where(
                ChatMessage.workspace_id == self.workspace_id,
                ChatMessage.conversation_id == conversation_id,
            )
            # A question and its answer share one transaction timestamp: user message first.
            .order_by(
                ChatMessage.created_at,
                case((ChatMessage.role == "user", 0), else_=1),
                ChatMessage.id,
            ),
            limit=limit,
            offset=offset,
        )

    async def add_message(self, conversation_id, *, role, content, usage=None):
        await self.get(conversation_id)
        message = ChatMessage(
            workspace_id=self.workspace_id,
            conversation_id=conversation_id,
            role=role,
            content=content,
        )
        if usage is not None:  # AIUsage: provider, model, tokens, cost.
            message.provider = usage.provider[:100]
            message.model = usage.model[:200]
            message.input_tokens = usage.input_tokens
            message.output_tokens = usage.output_tokens
            message.cost_usd = usage.cost_usd
        self.session.add(message)
        await self.session.flush()
        return message

    async def add_citation(
        self, message_id, *, position, document_id, page_number, document_title, quote=None
    ):
        message = await self.session.scalar(
            select(ChatMessage).where(
                ChatMessage.workspace_id == self.workspace_id,
                ChatMessage.id == message_id,
                ChatMessage.role == "assistant",
            )
        )
        if message is None:
            raise NotFound()
        await PageRepository(self.session, self.context).get(document_id, page_number)
        citation = MessageCitation(
            workspace_id=self.workspace_id,
            message_id=message_id,
            position=position,
            document_id=document_id,
            page_number=page_number,
            document_title=document_title,
            quote=quote,
        )
        self.session.add(citation)
        await self.session.flush()
        return citation

    async def citations(self, message_id):
        # Hide references and quotes once their document enters trash.
        return list(
            (
                await self.session.scalars(
                    select(MessageCitation)
                    .join(
                        Document,
                        (Document.id == MessageCitation.document_id)
                        & (Document.workspace_id == MessageCitation.workspace_id),
                    )
                    .where(
                        MessageCitation.workspace_id == self.workspace_id,
                        MessageCitation.message_id == message_id,
                        Document.deleted_at.is_(None),
                    )
                    .order_by(MessageCitation.position)
                )
            ).all()
        )
