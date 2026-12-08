from typing import Annotated, Literal

from pydantic import Field, SecretStr

from app.schemas.common import LanguageCode, RequestModel, ResponseModel

ModelId = Annotated[str, Field(min_length=1, max_length=32, pattern=r"^[a-z0-9_]+$")]


class OcrModelRead(ResponseModel):
    id: str
    name: str
    summary: str
    tags: list[str]
    handwriting: bool = Field(description="Reads handwriting rather than print.")
    available: bool = Field(description="This server can run the model.")
    unavailable_reason: str | None = None
    enabled: bool = Field(description="The signed-in user has it switched on.")


class LlmModelRead(ResponseModel):
    id: str
    name: str
    summary: str
    enabled: bool = Field(description="The signed-in user picked it for OCR.")


class OcrModelsRead(ResponseModel):
    items: list[OcrModelRead]
    llm_models: list[LlmModelRead] = Field(
        description="Language models reachable through the user's OpenRouter key."
    )
    openrouter_configured: bool = Field(description="The user has saved an OpenRouter key.")
    auto_llm_model: str | None = Field(
        description="The LLM model the Auto-LLM upload mode uses; null when none is picked."
    )
    languages: list[str] = Field(description="Languages the user wants recognized.")
    preprocess: bool = Field(
        description="Uploads are straightened and turned upright automatically before reading."
    )


class OcrModelsUpdate(RequestModel):
    enabled: list[ModelId] = Field(min_length=1, max_length=8)
    languages: list[LanguageCode] | None = Field(
        default=None, min_length=1, max_length=8, description="Omit to keep the current choice."
    )
    auto_llm_model: ModelId | None = Field(
        default=None, description="One of the picked LLM models; omit to keep the current choice."
    )
    llm_models: list[ModelId] | None = Field(
        default=None, max_length=16, description="Omit to keep the current choice."
    )
    preprocess: bool | None = Field(default=None, description="Omit to keep the current choice.")


class OpenRouterStatus(ResponseModel):
    configured: bool = Field(description="A key is saved. The key itself is never returned.")
    assistant: Literal["server", "own_key", "development_fake", "none"] = Field(
        default="none",
        description=(
            "What answers this user's chat questions and makes their metadata suggestions: the "
            "server's model (set by the administrator; the key is then used for OCR only), "
            "their own key, the development fake, or nothing."
        ),
    )
    assistant_model: str | None = Field(
        default=None, description="The model's name when the user's own key is used."
    )


class OpenRouterKeyUpdate(RequestModel):
    # Printable ASCII without spaces, like the keys OpenRouter issues (sk-or-v1-...).
    api_key: SecretStr = Field(min_length=16, max_length=256)
