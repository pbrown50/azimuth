"""GenAI.mil integration tests. All traffic goes to a fake transport; no real key or network."""
from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest

import dataclasses

from app import orchestrator, providers
from app.config import Settings, _genai_mil_url, load_settings
from app.policy import gate

from conftest import make_client, register

KEY = "test-key-not-real"
CID = "conv-genai-1"


def settings(**overrides) -> Settings:
    base = dict(database_url="sqlite://", app_url="http://testserver", cookie_secure=False,
                genai_mil_api_key=KEY, genai_mil_base_url="https://api.genai.mil/v1")
    return Settings(**{**base, **overrides})


def gm(**overrides) -> providers.Provider:
    return providers.genai_mil(settings(**overrides))


def sse(*pieces: str, error: str | None = None) -> bytes:
    lines = [f"data: {json.dumps({'choices': [{'delta': {'content': p}}]})}" for p in pieces]
    if error:
        lines.append(f"data: {json.dumps({'error': {'message': error}})}")
    lines.append("data: [DONE]")
    return ("\n\n".join(lines) + "\n\n").encode()


class FakeGenAI:
    """Records requests and replies with a canned response."""

    def __init__(self, status: int = 200, body: bytes = sse("Hello", ", cadet."),
                 content_type: str = "text/event-stream", raise_exc: Exception | None = None):
        self.requests: list[httpx.Request] = []
        self.status, self.body, self.content_type, self.raise_exc = status, body, content_type, raise_exc

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.raise_exc:
            raise self.raise_exc
        return httpx.Response(self.status, content=self.body, headers={"content-type": self.content_type})

    def factory(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


def is_planning(request: httpx.Request) -> bool:
    """True for GenAI.mil's planning call (it carries the planner system prompt)."""
    messages = json.loads(request.content).get("messages") or [{}]
    return "task planner" in str(messages[0].get("content", ""))


def answers(fake: "FakeGenAI") -> list[httpx.Request]:
    """Requests that produce answers or steps, i.e. everything except planning."""
    return [r for r in fake.requests if not is_planning(r)]


def collect(agen) -> list:
    async def run():
        return [item async for item in agen]
    return asyncio.run(run())


# --- settings -----------------------------------------------------------------

def test_load_settings_reads_genai_env(monkeypatch):
    monkeypatch.setenv("STARK_API_KEY", KEY)
    monkeypatch.setenv("GENAI_MIL_MODEL", "gemini-2.5-pro")
    monkeypatch.delenv("RENDER", raising=False)
    s = load_settings()
    assert s.genai_mil_enabled and s.genai_mil_model == "gemini-2.5-pro"
    assert s.genai_mil_base_url == "https://api.genai.mil/v1"


def test_hosted_deploy_stays_off_without_explicit_approval(monkeypatch):
    monkeypatch.setenv("STARK_API_KEY", KEY)
    monkeypatch.setenv("RENDER", "true")
    monkeypatch.delenv("GENAI_MIL_ALLOW_HOSTED", raising=False)
    assert not load_settings().genai_mil_enabled
    monkeypatch.setenv("GENAI_MIL_ALLOW_HOSTED", "true")
    assert load_settings().genai_mil_enabled


def test_no_key_means_disabled():
    assert not settings(genai_mil_api_key=None).genai_mil_enabled


# --- client -------------------------------------------------------------------

def test_stream_chat_sends_openai_request_and_yields_text():
    fake = FakeGenAI()
    texts = collect(providers.stream_chat(gm(), "What is mission command?", fake.factory))
    assert "".join(texts) == "Hello, cadet."
    [req] = fake.requests
    assert str(req.url) == "https://api.genai.mil/v1/chat/completions"
    assert req.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(req.content)
    assert body["model"] == "gemini-2.5-flash" and body["stream"] is True
    # GenAI.mil drops system messages, so Azimuth's instructions lead the user turn.
    [message] = body["messages"]
    assert message["role"] == "user" and message["content"].startswith(providers.SYSTEM_PROMPT)
    assert message["content"].endswith("What is mission command?")
    assert "response_format" not in body


def test_non_streaming_json_reply_is_accepted():
    reply = json.dumps({"choices": [{"message": {"content": "Full answer."}}]}).encode()
    fake = FakeGenAI(body=reply, content_type="application/json")
    assert collect(providers.stream_chat(gm(), "hi", fake.factory)) == ["Full answer."]


@pytest.mark.parametrize("status, expected", [
    (401, "rejected Azimuth's credentials"), (403, "rejected Azimuth's credentials"),
    (404, "doesn't have the configured model"),
    (429, "rate limit"), (503, "HTTP 503"), (400, "refused the request \\(HTTP 400\\)"),
])
def test_http_errors_become_readable_messages(status, expected):
    fake = FakeGenAI(status=status, body=b'{"error": "nope"}', content_type="application/json")
    with pytest.raises(providers.ModelError, match=expected):
        collect(providers.stream_chat(gm(), "hi", fake.factory))


@pytest.mark.parametrize("exc, expected", [
    (httpx.ConnectError("no route"), "Couldn't reach GenAI.mil"),
    (httpx.ReadTimeout("slow"), "took too long"),
])
def test_network_failures_become_readable_messages(exc, expected):
    with pytest.raises(providers.ModelError, match=expected):
        collect(providers.stream_chat(gm(), "hi", FakeGenAI(raise_exc=exc).factory))


def test_error_inside_stream_is_reported():
    fake = FakeGenAI(body=sse("Partial", error="content filter triggered"))
    with pytest.raises(providers.ModelError, match="couldn't answer"):
        collect(providers.stream_chat(gm(), "hi", fake.factory))


def test_api_key_never_logged(caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(providers.ModelError):
        collect(providers.stream_chat(gm(), "hi", FakeGenAI(status=401, body=b"{}").factory))
    assert KEY not in caplog.text


# --- orchestrator ---------------------------------------------------------------

def events_for(query: str, s: Settings | None, fake: FakeGenAI | None = None, label: str = "unrestricted"):
    result = gate(query, "personal", label)
    return collect(orchestrator.run(query, result, s, fake.factory if fake else None))


def test_live_run_streams_real_answer_without_placeholder_sources():
    fake = FakeGenAI()
    events = events_for("Explain troop leading procedures", settings(), fake)
    types = [e["type"] for e in events]
    assert "source" not in types and types[-1] == "done"
    plan = next(e for e in events if e["type"] == "plan")
    assert plan["steps"] == [{"task": "Draft answer", "route": "genai_mil"}]
    assert "".join(e["text"] for e in events if e["type"] == "token") == "Hello, cadet."


def test_code_questions_use_genai_when_anthropic_not_connected():
    events = events_for("Write a Python script to sort a list", settings(), FakeGenAI())
    plan = next(e for e in events if e["type"] == "plan")
    assert plan["steps"][0]["route"] == "genai_mil"


def test_cui_chats_still_route_to_genai():
    fake = FakeGenAI()
    events = events_for("CUI summary for grid 18TWL1234567890", settings(), fake)
    assert next(e for e in events if e["type"] == "policy")["label"] == "cui"
    assert len(answers(fake)) == 1


def test_classified_markings_never_reach_genai():
    fake = FakeGenAI()
    events = events_for("SECRET//NOFORN operations order", settings(), fake)
    assert any(e["type"] == "error" for e in events) and fake.requests == []


def test_model_error_becomes_error_event():
    events = events_for("hi", settings(), FakeGenAI(status=401, body=b"{}"))
    assert [e["type"] for e in events][-2:] == ["error", "done"]
    assert "rejected Azimuth's credentials" in events[-2]["text"]


def test_without_key_the_mock_pipeline_is_unchanged():
    events = events_for("Explain troop leading procedures", settings(genai_mil_api_key=None))
    plan = next(e for e in events if e["type"] == "plan")
    assert len(plan["steps"]) == 3 and any(e["type"] == "source" for e in events)
    assert "Mock response" in "".join(e["text"] for e in events if e["type"] == "token")


# --- end to end through /api/chat ------------------------------------------------

def test_api_chat_streams_genai_answer(tmp_path, outbox):
    client = make_client(tmp_path, genai_mil_api_key=KEY)
    fake = FakeGenAI(body=sse("Roger", " that."))
    client.app.state.genai_client_factory = fake.factory
    register(client, outbox)
    r = client.post("/api/chat", json={"session_id": CID, "message": "Radio check"})
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    assert "".join(e["text"] for e in events if e["type"] == "token") == "Roger that."
    assert json.loads(fake.requests[0].content)["messages"][-1]["content"].endswith("Radio check")


# --- hardening (security review) ---------------------------------------------------

def test_secrets_are_hidden_from_repr():
    s = settings(resend_api_key="re_secret", gmail_client_secret="gm_secret", gmail_refresh_token="gm_refresh")
    text = repr(s)
    assert KEY not in text and "re_secret" not in text and "gm_secret" not in text and "gm_refresh" not in text


@pytest.mark.parametrize("url", ["http://api.genai.mil/v1", "https://user:pw@api.genai.mil/v1",
                                 "https://evil.example/v1", "https://genai.mil.evil.example/v1", "ftp://x"])
def test_unsafe_base_urls_are_rejected(url):
    with pytest.raises(ValueError):
        _genai_mil_url(url, allow_other_host=False)


def test_base_url_allows_genai_subdomains_and_explicit_override():
    assert _genai_mil_url(None, False) == "https://api.genai.mil/v1"
    assert _genai_mil_url("https://gw.api.genai.mil/v1", False).startswith("https://gw.api.genai.mil")
    assert _genai_mil_url("https://proxy.example/v1", True) == "https://proxy.example/v1"


def test_bad_url_in_settings_never_sends_the_key():
    fake = FakeGenAI()
    with pytest.raises(providers.ModelError, match="isn't configured correctly"):
        collect(providers.stream_chat(gm(genai_mil_base_url="http://api.genai.mil/v1"), "hi", fake.factory))
    assert fake.requests == []


def test_azimuth_hosted_flag_also_guards(monkeypatch):
    monkeypatch.setenv("STARK_API_KEY", KEY)
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setenv("AZIMUTH_HOSTED", "true")
    assert not load_settings().genai_mil_enabled


def test_stream_cut_off_without_finish_is_an_error():
    chunk = json.dumps({"choices": [{"delta": {"content": "Half an ans"}}]})
    fake = FakeGenAI(body=f"data: {chunk}\n\n".encode())
    with pytest.raises(providers.ModelError, match="dropped before the answer finished"):
        collect(providers.stream_chat(gm(), "hi", fake.factory))


def test_finish_reason_without_done_marker_is_complete():
    chunk = json.dumps({"choices": [{"delta": {"content": "Done."}, "finish_reason": "stop"}]})
    fake = FakeGenAI(body=f"data: {chunk}\n\n".encode())
    assert collect(providers.stream_chat(gm(), "hi", fake.factory)) == ["Done."]


@pytest.mark.parametrize("body, content_type", [
    (b'["not", "an", "object"]', "application/json"),
    (b'{"choices": ["not-a-dict"]}', "application/json"),
    (b"\xff\xfe not utf-8", "application/json"),
    (b'data: ["list"]\n\n', "text/event-stream"),
])
def test_malformed_responses_give_a_readable_error(body, content_type):
    with pytest.raises(providers.ModelError, match="couldn't read"):
        collect(providers.stream_chat(gm(), "hi", FakeGenAI(body=body, content_type=content_type).factory))


def test_oversized_answers_are_cut_off(monkeypatch):
    monkeypatch.setattr(providers, "MAX_ANSWER_CHARS", 10)
    with pytest.raises(providers.ModelError, match="too long"):
        collect(providers.stream_chat(gm(), "hi", FakeGenAI(body=sse("x" * 6, "y" * 6)).factory))


def test_slow_streams_hit_the_overall_deadline():
    expired = dataclasses.replace(gm(), deadline_s=-1)  # already expired at the first line
    with pytest.raises(providers.ModelError, match="took too long"):
        collect(providers.stream_chat(expired, "hi", FakeGenAI().factory))


def test_locked_key_is_explained_and_reason_logged(caplog):
    caplog.set_level(logging.WARNING)
    body = json.dumps({"error": {"type": "unauthorized", "message": f"API key locked ({KEY})",
                                 "unlock_url": "https://genai.mil/stark/user-ui/unlock/abc"}}).encode()
    fake = FakeGenAI(status=401, body=body, content_type="application/json")
    with pytest.raises(providers.ModelError, match="locked Azimuth's API key"):
        collect(providers.stream_chat(gm(), "hi", fake.factory))
    assert "unlock/abc" in caplog.text and KEY not in caplog.text


def test_model_without_team_access_is_explained():
    body = json.dumps({"error": {"message": "Your team does not have access to this model."}}).encode()
    fake = FakeGenAI(status=403, body=body, content_type="application/json")
    with pytest.raises(providers.ModelError, match="doesn't have access to the configured model"):
        collect(providers.stream_chat(gm(), "hi", fake.factory))


def test_user_messages_hide_config_names():
    events = events_for("hi", settings(), FakeGenAI(status=401, body=b"{}"))
    assert "STARK_API_KEY" not in events[-2]["text"] and ".env" not in events[-2]["text"]


def test_gateway_errors_without_json_are_logged_with_body_and_headers(caplog):
    caplog.set_level(logging.WARNING)
    body = b"<html><body><h1>503 Service Unavailable</h1>upstream connect error</body></html>"
    fake = FakeGenAI(status=503, body=body, content_type="text/html")
    with pytest.raises(providers.ModelError, match="HTTP 503"):
        collect(providers.stream_chat(gm(), "hi", fake.factory))
    assert "body: 503 Service Unavailable upstream connect error" in caplog.text
    assert "content-type=text/html" in caplog.text and KEY not in caplog.text
