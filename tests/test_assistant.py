"""Which model answers chat and makes suggestions: server, user's own key, fake, or none."""

import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.llm import assistant
from app.llm.archive_chat import LLMArchiveAI
from app.llm.assistant import (
    ArchiveAIChain,
    JobAssistant,
    NoUserModel,
    UserKeyArchiveAI,
    UserModel,
    create_archive_ai,
    create_job_assistant,
    openrouter_llm,
)
from app.services.development_ai import DevelopmentArchiveAI
from app.services.exceptions import IntegrationUnavailable
from app.services.ports import AIAnswer

ANSWER = AIAnswer(text="ok", citations=())
SECRET = "sk-or-v1-" + "a" * 40


def run(coroutine):
    return asyncio.run(coroutine)


def settings_for(**values):
    return Settings(_env_file=None, environment="test", **values)


class Link:
    def __init__(self, outcome):
        self.outcome, self.calls = outcome, 0

    async def answer(self, context, question, sources):
        self.calls += 1
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def test_first_applicable_link_answers():
    skipped, answering, unused = Link(NoUserModel()), Link(ANSWER), Link(ANSWER)
    chain = ArchiveAIChain([skipped, answering, unused])
    assert run(chain.answer(None, "q", ())) is ANSWER
    assert (skipped.calls, answering.calls, unused.calls) == (1, 1, 0)


def test_a_failing_link_does_not_fall_through_to_the_next():
    # A real provider error is a 503 for the user, never a silent switch to the fake.
    fake = Link(ANSWER)
    chain = ArchiveAIChain([Link(IntegrationUnavailable()), fake])
    with pytest.raises(IntegrationUnavailable):
        run(chain.answer(None, "q", ()))
    assert fake.calls == 0


def test_no_applicable_link_is_unavailable():
    with pytest.raises(IntegrationUnavailable):
        run(ArchiveAIChain([Link(NoUserModel())]).answer(None, "q", ()))
    with pytest.raises(IntegrationUnavailable):
        run(ArchiveAIChain([]).answer(None, "q", ()))


def test_server_model_is_enforced_for_everyone():
    settings = settings_for(
        ai_backend="openai_compatible", llm_base_url="http://llm.invalid/v1", llm_model="m"
    )
    chain = create_archive_ai(settings, lambda: None)
    (link,) = chain.links
    assert isinstance(link, LLMArchiveAI)
    assert run(chain.source_for(uuid4())) == ("server", None)
    assert chain.service_status == "configured"


@pytest.mark.parametrize(
    ("backend", "kinds", "status"),
    [
        ("development_fake", [UserKeyArchiveAI, DevelopmentArchiveAI], "development_fake"),
        ("unavailable", [UserKeyArchiveAI], "unavailable"),
    ],
)
def test_without_a_server_model_users_own_keys_come_first(backend, kinds, status):
    chain = create_archive_ai(settings_for(ai_backend=backend), lambda: None)
    assert [type(link) for link in chain.links] == kinds
    assert chain.service_status == status


def test_source_reflects_the_user(monkeypatch):
    model = UserModel("or_gpt4o_mini", "GPT-4o mini", "openai/gpt-4o-mini", SECRET)
    users = {"with": model}

    async def fake_user_model(sessions, settings, user_id):
        return users.get(user_id)

    monkeypatch.setattr(assistant, "user_model", fake_user_model)
    chain = create_archive_ai(settings_for(ai_backend="development_fake"), lambda: None)
    assert run(chain.source_for("with")) == ("own_key", "GPT-4o mini")
    assert run(chain.source_for("without")) == ("development_fake", None)
    bare = create_archive_ai(settings_for(), lambda: None)
    assert run(bare.source_for("without")) == ("none", None)


def test_user_without_key_raises_no_user_model(monkeypatch):
    async def none(sessions, settings, user_id):
        return None

    monkeypatch.setattr(assistant, "user_model", none)
    with pytest.raises(NoUserModel):
        run(
            UserKeyArchiveAI(settings_for(), lambda: None).answer(
                SimpleNamespace(user_id=uuid4(), workspace_id=uuid4()), "q", ()
            )
        )


def test_user_model_never_shows_its_key():
    model = UserModel("or_gpt4o", "GPT-4o", "openai/gpt-4o", SECRET)
    assert SECRET not in repr(model)


def test_openrouter_llm_uses_the_users_key_and_model():
    settings = settings_for(openrouter_base_url="https://openrouter.example/api/v1")
    llm = openrouter_llm(settings, UserModel("or_gpt4o", "GPT-4o", "openai/gpt-4o", SECRET))
    provider = llm.inner.inner  # RetryingLLM(TimeoutLLM(provider))
    assert provider.model == "openai/gpt-4o" and provider.report_cost
    assert provider.url == "https://openrouter.example/api/v1/chat/completions"
    assert provider.client.headers["authorization"] == f"Bearer {SECRET}"


def test_job_assistant_order(monkeypatch):
    model = UserModel("or_gpt4o_mini", "GPT-4o mini", "openai/gpt-4o-mini", SECRET)

    async def fake_user_model(sessions, settings, user_id):
        return model if user_id == "owner" else None

    monkeypatch.setattr(assistant, "user_model", fake_user_model)
    server, fallback = object(), object()
    job = SimpleNamespace(created_by="owner", llm_usage=[])
    stranger = SimpleNamespace(created_by="stranger", llm_usage=[])
    assert run(JobAssistant(settings_for(), None, server=server).for_job(job)) is server
    own = run(JobAssistant(settings_for(), None, server=None, fallback=fallback).for_job(job))
    assert own.purpose == "metadata" and own.sink is job.llm_usage
    assert (
        run(JobAssistant(settings_for(), None, server=None, fallback=fallback).for_job(stranger))
        is fallback
    )
    assert run(JobAssistant(settings_for(), None, server=None).for_job(stranger)) is None


def test_create_job_assistant_follows_the_backend():
    assert create_job_assistant(settings_for(), None).server is None
    assert create_job_assistant(settings_for(), None).fallback is None
    assert create_job_assistant(settings_for(ai_backend="development_fake"), None).fallback
    served = create_job_assistant(
        settings_for(
            ai_backend="openai_compatible", llm_base_url="http://x.invalid/v1", llm_model="m"
        ),
        None,
    )
    assert served.server is not None
