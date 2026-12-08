import re
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.api.contracts.common import ERRORS
from app.api.dependencies import require_csrf, require_user
from app.schemas.ocr import (
    LlmModelRead,
    OcrModelRead,
    OcrModelsRead,
    OcrModelsUpdate,
    OpenRouterKeyUpdate,
    OpenRouterStatus,
)
from app.services.auth import Principal
from app.services.exceptions import InvalidUploadOptions
from app.services.llm_models import LLM_CATALOG
from app.services.ocr_models import CATALOG, OcrModelService, unavailable_reason

KEY_FORMAT = re.compile(r"[A-Za-z0-9_\-.~+/=]{16,256}")

router = APIRouter(
    tags=["OCR models"],
    responses={code: ERRORS[code] for code in (401, 403, 422)},
)


async def read_models(service: OcrModelService, settings, user_id) -> OcrModelsRead:
    enabled = await service.enabled_ids(user_id)
    chosen_llm = set(await service.llm_models(user_id))
    items = []
    for model in CATALOG:
        reason = unavailable_reason(model, settings)
        items.append(
            OcrModelRead(
                id=model.id,
                name=model.name,
                summary=model.summary,
                tags=list(model.tags),
                handwriting=model.handwriting,
                available=reason is None,
                unavailable_reason=reason,
                enabled=model.id in enabled,
            )
        )
    return OcrModelsRead(
        items=items,
        preprocess=await service.preprocess(user_id),
        languages=await service.languages(user_id),
        llm_models=[
            LlmModelRead(id=m.id, name=m.name, summary=m.summary, enabled=m.id in chosen_llm)
            for m in LLM_CATALOG
        ],
        openrouter_configured=await service.has_key(user_id),
        auto_llm_model=await service.auto_llm_model(user_id),
    )


@router.get("/ocr/models", response_model=OcrModelsRead, summary="List OCR models")
async def list_models(request: Request, principal: Annotated[Principal, Depends(require_user)]):
    """Models that run on the server, language models, and the signed-in user's choices."""
    state = request.app.state
    service = OcrModelService(state.session_factory, state.settings)
    return await read_models(service, state.settings, principal.user.id)


@router.put(
    "/ocr/models",
    response_model=OcrModelsRead,
    dependencies=[Depends(require_csrf)],
    summary="Choose the OCR models to use",
)
async def save_models(
    request: Request,
    body: OcrModelsUpdate,
    principal: Annotated[Principal, Depends(require_user)],
):
    """Save the models new uploads may use; at least one local model, and each must be available."""
    state = request.app.state
    service = OcrModelService(state.session_factory, state.settings)
    user_id = principal.user.id
    await service.save(
        user_id,
        body.enabled,
        body.preprocess,
        body.languages,
        body.llm_models,
        body.auto_llm_model,
    )
    return await read_models(service, state.settings, user_id)


openrouter = APIRouter(
    tags=["AI provider"],
    responses={code: ERRORS[code] for code in (401, 403, 422)},
)


async def key_status(state, user_id) -> OpenRouterStatus:
    """Whether a key is saved, and what answers this user's chat and suggestions."""
    service = OcrModelService(state.session_factory, state.settings)
    source, model = await state.ai.source_for(user_id) or ("none", None)
    return OpenRouterStatus(
        configured=await service.has_key(user_id), assistant=source, assistant_model=model
    )


@openrouter.get("/ai/openrouter", response_model=OpenRouterStatus, summary="OpenRouter key status")
async def openrouter_status(
    request: Request, principal: Annotated[Principal, Depends(require_user)]
):
    """Whether the signed-in user has saved an OpenRouter key, and what answers their chat
    questions and makes their metadata suggestions. The key is never returned."""
    return await key_status(request.app.state, principal.user.id)


@openrouter.put(
    "/ai/openrouter",
    response_model=OpenRouterStatus,
    dependencies=[Depends(require_csrf)],
    summary="Save or replace the OpenRouter key",
)
async def save_openrouter_key(
    request: Request,
    body: OpenRouterKeyUpdate,
    principal: Annotated[Principal, Depends(require_user)],
):
    """Store the key encrypted. It can be replaced or removed, never read back."""
    key = body.api_key.get_secret_value().strip()
    if not KEY_FORMAT.fullmatch(key):
        raise InvalidUploadOptions()
    state = request.app.state
    service = OcrModelService(state.session_factory, state.settings)
    await service.set_key(principal.user.id, key)
    return await key_status(state, principal.user.id)


@openrouter.delete(
    "/ai/openrouter",
    response_model=OpenRouterStatus,
    dependencies=[Depends(require_csrf)],
    summary="Remove the OpenRouter key",
)
async def delete_openrouter_key(
    request: Request, principal: Annotated[Principal, Depends(require_user)]
):
    state = request.app.state
    service = OcrModelService(state.session_factory, state.settings)
    await service.clear_key(principal.user.id)
    return await key_status(state, principal.user.id)
