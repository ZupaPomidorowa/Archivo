"""Which language model answers chat questions and makes metadata suggestions.

Order (Chain of Responsibility, first that applies wins):

1. **The server's model** (`OCR_AI_BACKEND=anthropic|openai_compatible`): set by the
   administrator and enforced for everyone; users' own keys are then used for OCR only.
2. **The user's own OpenRouter key** from Settings, with their Auto-LLM model (or their first
   picked model). Calls are billed to that key; OpenRouter reports what they cost.
3. **The labelled development fake** (`OCR_AI_BACKEND=development_fake`), for demos.
4. Nothing: chat returns 503 and documents get no suggestions.

A user's key is decrypted only in memory for the call and is never logged or returned.
"""

import hashlib
import logging
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select

from app.llm.archive_chat import LLMArchiveAI
from app.llm.base import LLMProvider
from app.llm.cache import CachingLLM
from app.llm.decorators import RetryingLLM, TimeoutLLM, UsageLoggingLLM, UsageRecordingLLM
from app.llm.factory import create_llm
from app.llm.openai_compatible import OpenAICompatibleProvider
from app.models import User
from app.services.development_ai import DevelopmentArchiveAI
from app.services.exceptions import IntegrationUnavailable
from app.services.llm_models import LLM_BY_ID
from app.services.ocr_models import OcrModelService
from app.services.ports import AIAnswer, Source
from app.services.secrets import SecretBox

logger = logging.getLogger("ocr.llm")

SERVER_BACKENDS = {"anthropic", "openai_compatible"}
MAX_USER_ADAPTERS = 32


class NoUserModel(IntegrationUnavailable):
    """The user has no usable OpenRouter key and model; the next link in the chain may answer."""


@dataclass(frozen=True)
class UserModel:
    model_id: str
    name: str
    slug: str
    key: str  # Decrypted, in memory only.

    def __repr__(self) -> str:  # Never show the key.
        return f"UserModel({self.model_id!r})"


async def user_model(sessions, settings, user_id: UUID | None) -> UserModel | None:
    """The user's key and the model used for suggestions and chat, or None."""
    if user_id is None:
        return None
    service = OcrModelService(sessions, settings)
    model_id = await service.auto_llm_model(user_id)
    model = LLM_BY_ID.get(model_id) if model_id else None
    if model is None:
        return None
    async with sessions() as session:
        token = await session.scalar(select(User.openrouter_key).where(User.id == user_id))
    key = SecretBox(settings).decrypt(token) if token else None
    if not key:
        if token:
            logger.warning("openrouter_key_unreadable user_id=%s", user_id)
        return None
    return UserModel(model.id, model.name, model.slug, key)


def openrouter_llm(settings, model: UserModel) -> LLMProvider:
    """OpenRouter with the user's key; cost comes from OpenRouter, so no price table."""
    provider = OpenAICompatibleProvider(
        base_url=settings.openrouter_base_url,
        model=model.slug,
        api_key=model.key,
        report_cost=True,
    )
    return RetryingLLM(TimeoutLLM(provider, settings.llm_timeout_seconds))


class UserKeyArchiveAI:
    """Chat through the asking user's own OpenRouter key (`ArchiveAI` port).

    Raises `NoUserModel` when the user has none. Adapters are kept per user, model, and key (a
    small LRU), so repeated questions hit the answer cache like with a server model.
    """

    service_status = None  # Depends on each user's key.

    def __init__(self, settings, sessions: Callable):
        # `sessions` is a callable returning the session factory: the app creates it at startup.
        self.settings, self._sessions = settings, sessions
        self._adapters: OrderedDict[tuple, LLMArchiveAI] = OrderedDict()

    async def model_for(self, user_id) -> UserModel | None:
        return await user_model(self._sessions(), self.settings, user_id)

    async def source_for(self, user_id):
        model = await self.model_for(user_id)
        return None if model is None else ("own_key", model.name)

    def _adapter(self, user_id, model: UserModel) -> LLMArchiveAI:
        fingerprint = hashlib.sha256(model.key.encode()).hexdigest()[:16]
        key = (user_id, model.model_id, fingerprint)
        adapter = self._adapters.get(key)
        if adapter is None:
            llm = UsageLoggingLLM(
                CachingLLM(
                    openrouter_llm(self.settings, model),
                    max_entries=self.settings.ai_cache_size,
                    ttl_seconds=self.settings.ai_cache_ttl_seconds,
                )
            )
            adapter = self._adapters[key] = LLMArchiveAI(llm)
        self._adapters.move_to_end(key)
        while len(self._adapters) > MAX_USER_ADAPTERS:
            self._adapters.popitem(last=False)
        return adapter

    async def answer(self, context, question, sources) -> AIAnswer:
        user_id = getattr(context, "user_id", None)
        model = await self.model_for(user_id)
        if model is None:
            raise NoUserModel()
        return await self._adapter(user_id, model).answer(context, question, sources)


class ArchiveAIChain:
    """Chain of Responsibility: try each `ArchiveAI` link in order. A link that does not apply
    raises `NoUserModel` (when answering) or returns None (`source_for`), and the next one is
    asked. The chain is itself an `ArchiveAI`, so callers never look at the links."""

    def __init__(self, links):
        self.links = list(links)

    async def answer(self, context, question, sources) -> AIAnswer:
        for link in self.links:
            try:
                return await link.answer(context, question, sources)
            except NoUserModel:
                continue
        raise IntegrationUnavailable()

    async def source_for(self, user_id) -> tuple[Source, str | None]:
        """What would answer this user, and the model's name when it is their own."""
        for link in self.links:
            source = await link.source_for(user_id)
            if source is not None:
                return source
        return "none", None

    @property
    def service_status(self) -> str:
        """The first server-wide link; "unavailable" when only users' own keys may answer."""
        return next(
            (link.service_status for link in self.links if link.service_status), "unavailable"
        )


def create_archive_ai(settings, sessions: Callable) -> ArchiveAIChain:
    """The chat adapter chain for `create_app` (see the module docstring for the order)."""
    if settings.ai_backend in SERVER_BACKENDS:
        return ArchiveAIChain([LLMArchiveAI(create_llm(settings))])
    links = [UserKeyArchiveAI(settings, sessions)]
    if settings.ai_backend == "development_fake":
        links.append(DevelopmentArchiveAI())
    return ArchiveAIChain(links)


class JobAssistant:
    """The language model for a job's metadata suggestions, in the same order as chat.

    Calls through the uploader's key are recorded on the job (purpose "metadata"), so the
    worker stores their cost with the job's other LLM usage.
    """

    def __init__(self, settings, sessions, *, server: LLMProvider | None, fallback=None):
        self.settings, self.sessions = settings, sessions
        self.server, self.fallback = server, fallback

    async def for_job(self, job) -> LLMProvider | None:
        if self.server is not None:
            return self.server
        model = await user_model(self.sessions, self.settings, job.created_by)
        if model is not None:
            llm = UsageLoggingLLM(openrouter_llm(self.settings, model))
            return UsageRecordingLLM(llm, job.llm_usage, purpose="metadata")
        return self.fallback


def create_job_assistant(settings, sessions) -> JobAssistant:
    if settings.ai_backend in SERVER_BACKENDS:
        return JobAssistant(settings, sessions, server=create_llm(settings))
    fallback = create_llm(settings) if settings.ai_backend == "development_fake" else None
    return JobAssistant(settings, sessions, server=None, fallback=fallback)
