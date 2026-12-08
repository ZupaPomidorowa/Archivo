"""The OCR models a user can choose from, and each user's saved choice.

Only models that run on the server itself are listed (no language models). `enabled_ids` is the
user's saved selection; None means they never chose, so every available model is on. A job keeps
a copy of the selection made when it was uploaded (`ProcessingJob.ocr_models`; empty = no limit),
so changing the setting later never affects documents already in the queue.
"""

from dataclasses import dataclass

from sqlalchemy import select

from app.models import User
from app.services.exceptions import InvalidUploadOptions
from app.services.llm_models import LLM_BY_ID
from app.services.secrets import SecretBox


@dataclass(frozen=True)
class OcrModel:
    id: str
    name: str
    summary: str  # What it is, and what it is best used for.
    tags: tuple[str, ...] = ()  # Short labels shown under the description.
    handwriting: bool = False


CATALOG = (
    OcrModel(
        "tesseract",
        "Tesseract",
        "Classic open-source OCR engine, run through ocrmypdf. Straightens and rotates pages and "
        "produces a searchable PDF. Best for printed documents, scans and PDFs in several "
        "languages.",
        ("Printed documents", "Scans and PDFs", "Several languages"),
    ),
    OcrModel(
        "trocr",
        "TrOCR",
        "Neural model that reads handwriting line by line. Best for handwritten notes and "
        "letters with clean, evenly spaced writing. English only.",
        ("Handwritten notes", "Letters", "Clean writing"),
        handwriting=True,
    ),
    OcrModel(
        "doctr",
        "docTR",
        "Neural text detector and reader for whole pages. Best for printed documents with "
        "complex layouts, photographed pages and forms in Latin-script languages.",
        ("Complex layouts", "Photographed pages", "Forms"),
    ),
    OcrModel(
        "easyocr",
        "EasyOCR",
        "Neural reader that copes with uneven photos. Best for pictures of signs, labels, "
        "receipts and other short printed text in many languages.",
        ("Photos", "Signs and labels", "Receipts"),
    ),
)
BY_ID = {model.id: model for model in CATALOG}
# Stored in a job's `ocr_models` when only LLM models were picked (empty means no limit).
LLM_ONLY = "llm_only"


def unavailable_reason(model: OcrModel, settings) -> str | None:
    """Why this server cannot run the model, or None when it can."""
    if model.id != "tesseract" and model.id not in settings.installed_models:
        return "Not set up on this server. An administrator must install it."
    return None


def available_ids(settings) -> list[str]:
    return [model.id for model in CATALOG if unavailable_reason(model, settings) is None]


class OcrModelService:
    def __init__(self, sessions, settings):
        self.sessions, self.settings = sessions, settings

    async def enabled_ids(self, user_id) -> list[str]:
        """The user's saved models that this server can still run (all of them if never saved)."""
        async with self.sessions() as session:
            saved = await session.scalar(select(User.ocr_models).where(User.id == user_id))
        available = available_ids(self.settings)
        return available if saved is None else [name for name in available if name in saved]

    async def preprocess(self, user_id) -> bool:
        """Whether the user wants uploads preprocessed automatically (on unless switched off)."""
        async with self.sessions() as session:
            return bool(await session.scalar(select(User.ocr_preprocess).where(User.id == user_id)))

    async def languages(self, user_id) -> list[str]:
        """The user's saved languages that this server still supports (English if never saved)."""
        async with self.sessions() as session:
            saved = await session.scalar(select(User.ocr_languages).where(User.id == user_id))
        supported = list(self.settings.supported_ocr_languages)
        if saved is None:
            return ["eng"] if "eng" in supported else supported[:1]
        return [code for code in supported if code in saved]

    async def job_languages(self, user_id) -> list[str]:
        """The list stored on a new job: empty (every language) unless the user chose fewer."""
        chosen = await self.languages(user_id)
        return [] if set(chosen) == set(self.settings.supported_ocr_languages) else chosen

    async def has_key(self, user_id) -> bool:
        async with self.sessions() as session:
            return bool(await session.scalar(select(User.openrouter_key).where(User.id == user_id)))

    async def set_key(self, user_id, api_key: str) -> None:
        token = SecretBox(self.settings).encrypt(api_key)
        async with self.sessions.begin() as session:
            user = await session.get(User, user_id, with_for_update=True)
            user.openrouter_key = token

    async def clear_key(self, user_id) -> None:
        async with self.sessions.begin() as session:
            user = await session.get(User, user_id, with_for_update=True)
            user.openrouter_key = None

    async def llm_models(self, user_id) -> list[str]:
        """The LLM models the user picked, in catalog order."""
        async with self.sessions() as session:
            saved = await session.scalar(select(User.ocr_llm_models).where(User.id == user_id))
        return [model_id for model_id in LLM_BY_ID if model_id in (saved or [])]

    async def job_llm_models(self, user_id) -> list[str]:
        """The LLM models a new job may use: the user's picks, and none without a saved key."""
        return await self.llm_models(user_id) if await self.has_key(user_id) else []

    async def auto_llm_model(self, user_id) -> str | None:
        """The model the "llm" mode uses: the saved one if still picked, else the first pick."""
        async with self.sessions() as session:
            saved = await session.scalar(select(User.auto_llm_model).where(User.id == user_id))
        picked = await self.llm_models(user_id)
        return saved if saved in picked else (picked[0] if picked else None)

    async def for_upload(self, user_id, requested, mode="auto") -> tuple[list[str], list[str]]:
        """(`ocr_models`, `llm_models`) for a new job.

        With no `requested` ids, the account's saved choice. Otherwise the ids picked for this
        upload: local models must be available here and LLM models need a saved key
        (`InvalidUploadOptions` otherwise). Picking only LLM models stores `LLM_ONLY`, because an
        empty list means "no limit" to the worker."""
        requested = list(dict.fromkeys(requested))
        if mode == "llm":
            return [LLM_ONLY], [await self._llm_for_mode(user_id, requested)]
        if mode == "mix":
            # A local model reads, then the Auto-LLM model corrects: the local part follows the
            # same rules as any upload, and exactly one LLM model is kept for the correction.
            llm_model = await self._llm_for_mode(user_id, requested)
            local_only = [model_id for model_id in requested if model_id in BY_ID]
            limit, _ = await self.for_upload(user_id, local_only, "auto")
            return limit, [llm_model]
        if not requested:
            return await self.job_models(user_id), await self.job_llm_models(user_id)
        local = [model_id for model_id in requested if model_id in BY_ID]
        llm = [model_id for model_id in requested if model_id in LLM_BY_ID]
        available = available_ids(self.settings)
        if len(local) + len(llm) != len(requested) or not set(local) <= set(available):
            raise InvalidUploadOptions()
        if llm and not await self.has_key(user_id):
            raise InvalidUploadOptions()
        limit = [] if set(local) == set(available) else (local or [LLM_ONLY])
        return limit, llm

    async def _llm_for_mode(self, user_id, requested) -> str:
        """The one LLM model an "llm" job uses; `InvalidUploadOptions` if there is none."""
        if not await self.has_key(user_id) or not set(requested) <= (set(BY_ID) | set(LLM_BY_ID)):
            raise InvalidUploadOptions()
        picks = [model_id for model_id in requested if model_id in LLM_BY_ID]
        if not requested:
            picks = await self.llm_models(user_id)
        auto = await self.auto_llm_model(user_id)
        model = auto if auto in picks else (picks[0] if picks else None)
        if model is None:
            raise InvalidUploadOptions()
        return model

    async def save(
        self,
        user_id,
        chosen,
        preprocess=None,
        languages=None,
        llm_models=None,
        auto_llm_model=None,
    ) -> list[str]:
        chosen = list(dict.fromkeys(chosen))
        if not chosen or not set(chosen) <= set(available_ids(self.settings)):
            raise InvalidUploadOptions()
        if languages is not None:
            languages = list(dict.fromkeys(languages))
            if not languages or not set(languages) <= set(self.settings.supported_ocr_languages):
                raise InvalidUploadOptions()
        if llm_models is not None:
            llm_models = list(dict.fromkeys(llm_models))
            if not set(llm_models) <= set(LLM_BY_ID):
                raise InvalidUploadOptions()
        async with self.sessions.begin() as session:
            user = await session.get(User, user_id, with_for_update=True)
            if auto_llm_model is not None and auto_llm_model not in (
                llm_models if llm_models is not None else user.ocr_llm_models
            ):
                raise InvalidUploadOptions()
            user.ocr_models = chosen
            if auto_llm_model is not None:
                user.auto_llm_model = auto_llm_model
            if llm_models is not None:
                user.ocr_llm_models = llm_models
            if preprocess is not None:
                user.ocr_preprocess = preprocess
            if languages is not None:
                user.ocr_languages = languages
        return chosen

    async def job_models(self, user_id) -> list[str]:
        """The list stored on a new job: empty (no limit) unless the user chose a subset."""
        enabled = await self.enabled_ids(user_id)
        return [] if set(enabled) == set(available_ids(self.settings)) else enabled
