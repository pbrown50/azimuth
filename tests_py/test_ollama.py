"""Ollama provider + multi-provider routing. All traffic goes to fake transports."""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import time

import httpx
import pytest

from app import orchestrator, providers
from app.config import Settings, _ollama_url, load_settings
from app.policy import gate

from conftest import make_client, register
from test_genai_mil import KEY, FakeGenAI, answers, collect, sse

MODEL = "qwen2.5:7b"


def settings(**overrides) -> Settings:
    base = dict(database_url="sqlite://", app_url="http://testserver", cookie_secure=False,
                ollama_model=MODEL)
    return Settings(**{**base, **overrides})


def both(**overrides) -> Settings:
    return settings(genai_mil_api_key=KEY, **overrides)


class Router:
    """One fake per host, so tests can see which provider each chat went to."""

    def __init__(self):
        self.genai, self.ollama = FakeGenAI(body=sse("From", " GenAI")), FakeGenAI(body=sse("From", " Ollama"))

    def handler(self, request: httpx.Request) -> httpx.Response:
        fake = self.ollama if request.url.host == "127.0.0.1" else self.genai
        return fake.handler(request)

    def factory(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


def run(query: str, s: Settings, router: Router, workspace: str = "personal") -> list[dict]:
    return collect(orchestrator.run(query, gate(query, workspace, "unrestricted"), s, router.factory))


def answer(events: list[dict]) -> str:
    return "".join(e["text"] for e in events if e["type"] == "token")


# --- settings ---------------------------------------------------------------------

def test_ollama_is_opt_in_by_model(monkeypatch):
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    assert not load_settings().ollama_enabled
    monkeypatch.setenv("OLLAMA_MODEL", MODEL)
    s = load_settings()
    assert s.ollama_enabled and s.ollama_base_url == "http://127.0.0.1:11434/v1"


@pytest.mark.parametrize("url", ["http://10.0.0.5:11434/v1", "http://ollama.example/v1",
                                 "https://u:p@ollama.example/v1", "ftp://127.0.0.1/v1"])
def test_unsafe_ollama_urls_are_rejected(url):
    with pytest.raises(ValueError):
        _ollama_url(url)


def test_ollama_allows_localhost_http_and_remote_https():
    assert _ollama_url("http://localhost:11434/v1") == "http://localhost:11434/v1"
    assert _ollama_url("https://ollama.example/v1") == "https://ollama.example/v1"


# --- client -------------------------------------------------------------------------

def test_ollama_request_has_no_auth_header_and_streams():
    fake = FakeGenAI(body=sse("Local", " answer."))
    texts = collect(providers.stream_chat(providers.ollama(settings()), "hi", fake.factory))
    assert "".join(texts) == "Local answer."
    [req] = fake.requests
    assert str(req.url) == "http://127.0.0.1:11434/v1/chat/completions"
    assert "authorization" not in req.headers
    assert json.loads(req.content)["model"] == MODEL


def test_missing_model_says_so_and_logs_pull_hint(caplog):
    caplog.set_level(logging.WARNING)
    body = json.dumps({"error": {"message": f'model "{MODEL}" not found, try pulling it first'}}).encode()
    fake = FakeGenAI(status=404, body=body, content_type="application/json")
    with pytest.raises(providers.ModelError, match="Ollama doesn't have the configured model"):
        collect(providers.stream_chat(providers.ollama(settings()), "hi", fake.factory))
    assert f"ollama pull {MODEL}" in caplog.text


def test_ollama_not_running_is_explained():
    fake = FakeGenAI(raise_exc=httpx.ConnectError("refused"))
    with pytest.raises(providers.ModelError, match="Make sure Ollama is running"):
        collect(providers.stream_chat(providers.ollama(settings()), "hi", fake.factory))


def test_plain_http_to_a_remote_host_is_refused_even_if_constructed_directly():
    fake = FakeGenAI()
    remote = providers.ollama(settings(ollama_base_url="http://10.0.0.5:11434/v1"))
    with pytest.raises(providers.ModelError, match="isn't configured correctly"):
        collect(providers.stream_chat(remote, "hi", fake.factory))
    assert fake.requests == []


# --- routing with both providers ----------------------------------------------------------

def test_simple_unrestricted_questions_go_to_ollama():
    router = Router()
    events = run("Summarize the purpose of an AAR", both(), router)
    assert answer(events) == "From Ollama" and answers(router.genai) == []
    plan = next(e for e in events if e["type"] == "plan")
    assert plan["steps"] == [{"task": "Draft answer", "route": "ollama"}]


def test_other_questions_go_to_genai():
    router = Router()
    events = run("Explain the military decision-making process", both(), router)
    assert answer(events) == "From GenAI" and len(router.ollama.requests) == 0


@pytest.mark.parametrize("query, workspace", [
    ("Summarize this memo", "official"),                        # official workspace
    ("Summarize: contact jdoe@westpoint.edu", "personal"),      # PII (email)
    ("Summarize the CUI annex", "personal"),                    # CUI marking
])
def test_sensitive_chats_never_go_to_local_ollama(query, workspace):
    router = Router()
    events = run(query, both(), router, workspace)
    assert answer(events) == "From GenAI" and router.ollama.requests == []


# --- Ollama only (no GenAI.mil key) ----------------------------------------------------------

def test_ollama_only_answers_unrestricted_chats():
    router = Router()
    events = run("Explain the military decision-making process", settings(), router)
    assert answer(events) == "From Ollama"


@pytest.mark.parametrize("query, workspace", [
    ("Draft a memo", "official"), ("Email jdoe@westpoint.edu about PT", "personal"),
    ("CUI summary for grid 18TWL1234567890", "personal"),
])
def test_ollama_only_refuses_sensitive_chats_without_sending(query, workspace):
    router = Router()
    events = run(query, settings(), router, workspace)
    errors = [e["text"] for e in events if e["type"] == "error"]
    assert errors and "No connected model is approved" in errors[0]
    assert router.ollama.requests == [] and router.genai.requests == []
    assert not any(e["type"] in ("plan", "token") for e in events)


def test_classified_still_rejected_before_any_provider():
    router = Router()
    events = run("SECRET//NOFORN summary", both(), router)
    assert "classified" in events[-2]["text"] and router.ollama.requests == router.genai.requests == []


# --- end to end ----------------------------------------------------------------------------

def test_api_chat_with_ollama(tmp_path, outbox):
    client = make_client(tmp_path, ollama_model=MODEL)
    fake = FakeGenAI(body=sse("Hooah", "."))
    client.app.state.genai_client_factory = fake.factory
    register(client, outbox)
    r = client.post("/api/chat", json={"session_id": "conv-ollama-1", "message": "Define METT-TC"})
    events = [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")]
    assert answer(events) == "Hooah." and str(fake.requests[0].url).startswith("http://127.0.0.1:11434/")


def test_ollama_waits_longer_for_cold_starts_than_genai():
    from test_genai_mil import settings as genai_settings
    assert providers.ollama(settings()).read_timeout_s >= 180 > providers.genai_mil(genai_settings()).read_timeout_s


# --- hardening (second security review) ---------------------------------------------------

class _StalledStream(httpx.AsyncByteStream):
    """Sends one chunk, then goes quiet far longer than the deadline."""

    async def __aiter__(self):
        yield b'data: {"choices": [{"delta": {"content": "partial"}}]}\n\n'
        await asyncio.sleep(30)
        yield b"data: [DONE]\n\n"


def test_stalled_stream_is_cut_off_at_the_deadline_not_after_read_timeout():
    def handler(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_StalledStream())

    quick = dataclasses.replace(providers.ollama(settings()), deadline_s=0.3)
    start = time.monotonic()
    with pytest.raises(providers.ModelError, match="took too long"):
        collect(providers.stream_chat(quick, "hi", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))))
    assert time.monotonic() - start < 5


def test_corrupt_compressed_body_gives_a_readable_error():
    def handler(request):
        return httpx.Response(200, content=b"definitely not gzip",
                              headers={"content-type": "application/json", "content-encoding": "gzip"})

    with pytest.raises(providers.ModelError, match="couldn't read"):
        collect(providers.stream_chat(providers.ollama(settings()), "hi",
                                      lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))))


def test_provider_clients_ignore_proxy_environment():
    client = providers._client_for(providers.ollama(settings()))()
    try:
        assert client._trust_env is False
    finally:
        asyncio.run(client.aclose())
