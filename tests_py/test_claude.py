"""Claude (Anthropic SDK) provider + routing. A fake SDK client stands in; no key or network."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from app import orchestrator, providers
from app.config import Settings, _anthropic_effort, load_settings
from app.policy import gate

from conftest import make_client, register
from test_genai_mil import KEY, FakeGenAI, answers, collect, sse

CLAUDE_KEY = "sk-ant-test-not-real"


def settings(**overrides) -> Settings:
    base = dict(database_url="sqlite://", app_url="http://testserver", cookie_secure=False,
                anthropic_api_key=CLAUDE_KEY)
    return Settings(**{**base, **overrides})


class FakeClaude:
    """Minimal stand-in for anthropic.AsyncAnthropic: records requests, streams canned text."""

    def __init__(self, texts=("Hello", " from Claude."), stop_reason="end_turn", raise_exc=None, stall=False,
                 stall_on_connect=False, drop_after_first=False):
        self.texts, self.stop_reason, self.raise_exc, self.stall = texts, stop_reason, raise_exc, stall
        self.stall_on_connect, self.drop_after_first = stall_on_connect, drop_after_first
        self.requests: list[dict] = []
        self.beta = SimpleNamespace(messages=self)

    def factory(self, provider):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def stream(self, **kwargs):
        self.requests.append(kwargs)
        return _FakeStream(self)


class _FakeStream:
    def __init__(self, fake: FakeClaude):
        self.fake = fake

    async def __aenter__(self):
        if self.fake.stall_on_connect:
            await asyncio.sleep(30)   # the request itself hangs (e.g. retries) before any token
        if self.fake.raise_exc:
            raise self.fake.raise_exc
        return self

    async def __aexit__(self, *exc):
        return False

    @property
    def text_stream(self):
        async def gen():
            for text in self.fake.texts:
                yield text
                if self.fake.drop_after_first:
                    raise httpx2.ReadError("connection reset")
            if self.fake.stall:
                await asyncio.sleep(30)
        return gen()

    async def get_final_message(self):
        return SimpleNamespace(stop_reason=self.fake.stop_reason, stop_details=None)


def api_error(cls, status: int, message: str = "error"):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls(message, response=httpx2.Response(status, request=request), body=None)


def claude_run(query, s, fake, workspace="personal", genai=None):
    result = gate(query, workspace, "unrestricted")
    return collect(orchestrator.run(query, result, s, genai.factory if genai else None, fake.factory))


def answer(events):
    return "".join(e["text"] for e in events if e["type"] == "token")


# --- settings ---------------------------------------------------------------------

def test_claude_turns_on_with_api_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert not load_settings().anthropic_enabled
    monkeypatch.setenv("ANTHROPIC_API_KEY", CLAUDE_KEY)
    s = load_settings()
    assert s.anthropic_enabled and s.anthropic_model == "claude-sonnet-5-5" and s.anthropic_effort == "low"
    assert CLAUDE_KEY not in repr(s)


def test_effort_is_validated():
    assert _anthropic_effort("LOW") == "low"
    with pytest.raises(ValueError):
        _anthropic_effort("turbo")


# --- client -------------------------------------------------------------------------

def test_request_shape_and_streaming():
    fake = FakeClaude()
    texts = collect(providers.stream_chat(providers.claude(settings()), "What is BLUF?", anthropic_factory=fake.factory))
    assert "".join(texts) == "Hello from Claude."
    [req] = fake.requests
    assert req["model"] == "claude-sonnet-5-5" and req["max_tokens"] == providers.ANTHROPIC_MAX_TOKENS
    assert req["system"] == providers.SYSTEM_PROMPT
    assert req["messages"] == [{"role": "user", "content": "What is BLUF?"}]
    assert req["output_config"] == {"effort": "low"}
    assert req["fallbacks"] == "default" and req["betas"] == ["server-side-fallback-2026-07-01"]
    assert "thinking" not in req  # current Claude models think adaptively by default


def test_configured_model_and_effort_are_used():
    fake = FakeClaude()
    s = settings(anthropic_model="claude-opus-5-5", anthropic_effort="medium")
    collect(providers.stream_chat(providers.claude(s), "hi", anthropic_factory=fake.factory))
    assert fake.requests[0]["model"] == "claude-opus-5-5" and fake.requests[0]["output_config"] == {"effort": "medium"}


@pytest.mark.parametrize("stop_reason, message", [("refusal", "declined"), ("max_tokens", "cut off")])
def test_refusal_and_truncation_are_reported(stop_reason, message):
    fake = FakeClaude(stop_reason=stop_reason)
    with pytest.raises(providers.ModelError, match=message):
        collect(providers.stream_chat(providers.claude(settings()), "hi", anthropic_factory=fake.factory))


@pytest.mark.parametrize("exc, expected", [
    (api_error(anthropic.AuthenticationError, 401), "rejected Azimuth's credentials"),
    (api_error(anthropic.PermissionDeniedError, 403), "rejected Azimuth's credentials"),
    (api_error(anthropic.NotFoundError, 404), "doesn't have the configured model"),
    (api_error(anthropic.RateLimitError, 429), "rate limit"),
    (api_error(anthropic.InternalServerError, 529, "Overloaded"), "busy right now"),
    (api_error(anthropic.InternalServerError, 500), "having problems"),
    (anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com")), "Couldn't reach Claude"),
    (anthropic.APITimeoutError(request=httpx2.Request("POST", "https://api.anthropic.com")), "took too long"),
])
def test_sdk_errors_become_readable_messages(exc, expected):
    fake = FakeClaude(raise_exc=exc)
    with pytest.raises(providers.ModelError, match=expected):
        collect(providers.stream_chat(providers.claude(settings()), "hi", anthropic_factory=fake.factory))


def test_api_key_never_logged(caplog):
    caplog.set_level(logging.DEBUG)
    fake = FakeClaude(raise_exc=api_error(anthropic.AuthenticationError, 401, "invalid x-api-key"))
    with pytest.raises(providers.ModelError):
        collect(providers.stream_chat(providers.claude(settings()), "hi", anthropic_factory=fake.factory))
    assert CLAUDE_KEY not in caplog.text and "invalid x-api-key" in caplog.text


def test_stalled_claude_stream_hits_the_deadline():
    quick = dataclasses.replace(providers.claude(settings()), deadline_s=0.3)
    with pytest.raises(providers.ModelError, match="took too long"):
        collect(providers.stream_chat(quick, "hi", anthropic_factory=FakeClaude(stall=True).factory))


# --- routing -------------------------------------------------------------------------

def test_code_questions_go_to_claude_when_genai_is_also_live():
    fake, genai = FakeClaude(), FakeGenAI(body=sse("From", " GenAI"))
    events = claude_run("Debug this Python function", settings(genai_mil_api_key=KEY), fake, genai=genai)
    assert answer(events) == "Hello from Claude." and answers(genai) == []


def test_other_questions_still_go_to_genai_locally():
    fake, genai = FakeClaude(), FakeGenAI(body=sse("From", " GenAI"))
    events = claude_run("Explain mission command", settings(genai_mil_api_key=KEY), fake, genai=genai)
    # Claude may be asked to plan (this fake returns no plan, so routing falls back), but not to answer.
    answering = [r for r in fake.requests if "task planner" not in (r.get("system") or "")]
    assert answer(events) == "From GenAI" and answering == []


@pytest.mark.parametrize("query, workspace", [
    ("Debug this Python script for the roster", "official"),
    ("Write Python to email jdoe@westpoint.edu", "personal"),
])
def test_sensitive_chats_never_go_to_claude(query, workspace):
    fake, genai = FakeClaude(), FakeGenAI(body=sse("From", " GenAI"))
    events = claude_run(query, settings(genai_mil_api_key=KEY), fake, workspace, genai=genai)
    assert fake.requests == [] and answer(events) == "From GenAI"


def test_hosted_site_answers_unrestricted_chats_with_claude():
    fake = FakeClaude()
    s = settings(hosted=True, genai_mil_api_key=KEY)  # GenAI.mil key present but not allowed hosted
    events = claude_run("Explain the five-paragraph OPORD", s, fake)
    assert answer(events) == "Hello from Claude."


@pytest.mark.parametrize("query, workspace", [
    ("Draft the training memo", "official"), ("Email jdoe@westpoint.edu", "personal"),
])
def test_hosted_site_refuses_sensitive_chats_before_claude(query, workspace):
    fake = FakeClaude()
    events = claude_run(query, settings(hosted=True), fake, workspace)
    assert fake.requests == [] and "isn't approved" in [e["text"] for e in events if e["type"] == "error"][0]


# --- end to end ------------------------------------------------------------------------

def test_api_chat_with_claude(tmp_path, outbox):
    client = make_client(tmp_path, anthropic_api_key=CLAUDE_KEY)
    fake = FakeClaude(texts=("Roger", " that."))
    client.app.state.anthropic_client_factory = fake.factory
    register(client, outbox)
    r = client.post("/api/chat", json={"session_id": "conv-claude-1", "message": "Explain the OPORD"})
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    assert answer(events) == "Roger that." and fake.requests[0]["messages"][0]["content"] == "Explain the OPORD"



# --- cheaper model + second review fixes --------------------------------------------------

def test_haiku_requests_omit_effort_and_fallbacks():
    fake = FakeClaude()
    s = settings(anthropic_model="claude-haiku-4-5")
    collect(providers.stream_chat(providers.claude(s), "hi", anthropic_factory=fake.factory))
    req = fake.requests[0]
    assert req["model"] == "claude-haiku-4-5"
    assert not {"output_config", "fallbacks", "betas"} & set(req)


def test_deadline_covers_the_initial_request():
    quick = dataclasses.replace(providers.claude(settings()), deadline_s=0.3)
    with pytest.raises(providers.ModelError, match="took too long"):
        collect(providers.stream_chat(quick, "hi", anthropic_factory=FakeClaude(stall_on_connect=True).factory))


def test_connection_dropped_mid_answer_is_readable():
    fake = FakeClaude(texts=("partial", " more"), drop_after_first=True)
    with pytest.raises(providers.ModelError, match="dropped before the answer finished"):
        collect(providers.stream_chat(providers.claude(settings()), "hi", anthropic_factory=fake.factory))


def test_real_client_ignores_proxy_env_and_retries_once():
    client = providers._anthropic_client(providers.claude(settings()))
    try:
        assert client.max_retries == 1 and client._client.trust_env is False
    finally:
        asyncio.run(client.close())
