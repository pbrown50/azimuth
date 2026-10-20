"""Model providers: GenAI.mil and Ollama (OpenAI chat API, `/v1/chat/completions`)
and Anthropic Claude (official `anthropic` SDK, Messages API).

GenAI.mil and Ollama share one httpx streaming client. Every failure becomes a
`ModelError` whose message is safe to show any user (no config names, key, or
raw upstream text); details go to the server log, never including an API key.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable
from urllib.parse import urlsplit

import anthropic
import httpx
import httpx2  # the anthropic SDK's HTTP library (1.x)

from .config import LOOPBACK_HOSTS, Settings

log = logging.getLogger("azimuth.providers")

CONNECT_TIMEOUT_S = 10.0
MAX_LINE_CHARS = 1_000_000
MAX_ANSWER_CHARS = 60_000
MAX_JSON_BYTES = 2_000_000
MAX_ERROR_BODY_BYTES = 4096
SYSTEM_PROMPT = (
    "You are Azimuth, an assistant for U.S. Army cadets and soldiers. Answer clearly and "
    "concisely in Markdown. If you are not sure, say so. Do not invent sources, citations, "
    "regulations, or quotes."
)

ClientFactory = Callable[[], httpx.AsyncClient]


class ModelError(Exception):
    """A model call failed; the message is safe to show users."""


@dataclass(frozen=True)
class Provider:
    route: str                 # policy route name, e.g. "genai_mil"
    label: str                 # shown to users, e.g. "GenAI.mil"
    base_url: str
    model: str
    api_key: str | None = field(default=None, repr=False)
    deadline_s: int = 120      # whole stream, so a slow drip can't hold a worker
    read_timeout_s: float = 60.0   # longest wait for the next bytes
    unreachable_hint: str = ""
    admin_hint: str = ""       # server log only
    kind: str = "openai"       # "openai" (httpx client) or "anthropic" (SDK)
    # GenAI.mil's gateway drops the system message, so its instructions ride in the user turn.
    system_in_user: bool = False
    effort: str | None = None  # Anthropic output_config.effort


def genai_mil(settings: Settings) -> Provider:
    return Provider(
        route="genai_mil", label="GenAI.mil", base_url=settings.genai_mil_base_url,
        model=settings.genai_mil_model, api_key=settings.genai_mil_api_key, system_in_user=True,
        # Long answers can take over a minute before the first token through the gateway.
        read_timeout_s=120.0, deadline_s=240,
        unreachable_hint="It may only be reachable from approved networks.",
        admin_hint="check STARK_API_KEY / GENAI_MIL_MODEL",
    )


def ollama(settings: Settings) -> Provider:
    return Provider(
        route="ollama", label="Ollama", base_url=settings.ollama_base_url,
        # A cold start loads several GB into memory before the first token (60s+ on a laptop).
        model=settings.ollama_model or "", deadline_s=300, read_timeout_s=180.0,
        unreachable_hint="Make sure Ollama is running on the server.",
        admin_hint=f"is Ollama running? try `ollama pull {settings.ollama_model}` / check OLLAMA_MODEL",
    )


def claude(settings: Settings) -> Provider:
    return Provider(
        route="anthropic", label="Claude", base_url="https://api.anthropic.com",
        model=settings.anthropic_model, api_key=settings.anthropic_api_key, kind="anthropic",
        effort=settings.anthropic_effort, deadline_s=300, read_timeout_s=120.0,
        unreachable_hint="Check the server's internet connection.",
        admin_hint="check ANTHROPIC_API_KEY / ANTHROPIC_MODEL",
    )


def live(settings: Settings | None) -> dict[str, Provider]:
    """Configured providers, keyed by policy route."""
    if settings is None:
        return {}
    found = {}
    if settings.genai_mil_enabled:
        found["genai_mil"] = genai_mil(settings)
    if settings.ollama_enabled:
        found["ollama"] = ollama(settings)
    if settings.anthropic_enabled:
        found["anthropic"] = claude(settings)
    return found


def _client_for(p: Provider) -> ClientFactory:
    # httpx doesn't follow redirects by default, so a bearer key can't be forwarded elsewhere;
    # trust_env=False ignores HTTP(S)_PROXY so prompts go only to the configured host.
    return lambda: httpx.AsyncClient(timeout=httpx.Timeout(p.read_timeout_s, connect=CONNECT_TIMEOUT_S),
                                     trust_env=False)


class _Deadline:
    """Bounds the whole response. Each read gets only the time left, so a stalled stream
    can't outlive the deadline (the wait wraps our own read, never a consumer's yield)."""

    def __init__(self, p: Provider):
        self.label = p.label
        self.loop = asyncio.get_running_loop()
        self.end = self.loop.time() + p.deadline_s

    async def read(self, awaitable: Any) -> Any:
        remaining = self.end - self.loop.time()
        if remaining <= 0:
            if asyncio.iscoroutine(awaitable):
                awaitable.close()
            raise ModelError(f"{self.label} took too long to respond. Try again.")
        try:
            return await asyncio.wait_for(awaitable, remaining)
        except asyncio.TimeoutError as exc:
            raise ModelError(f"{self.label} took too long to respond. Try again.") from exc

    async def lines(self, resp: httpx.Response) -> AsyncIterator[str]:
        source = resp.aiter_lines().__aiter__()
        while True:
            try:
                yield await self.read(source.__anext__())
            except StopAsyncIteration:
                return


def _status_message(p: Provider, status: int, reason: str) -> str:
    lowered = reason.lower()
    if status == 401 and "locked" in lowered:
        return (f"{p.label} has locked Azimuth's API key. The key's owner needs to unlock it "
                "(the unlock link is in the server log).")
    if status == 403 and "model" in lowered:
        return f"Azimuth's {p.label} account doesn't have access to the configured model. Ask the site admin."
    if status in (401, 403):
        return f"{p.label} rejected Azimuth's credentials. Ask the site admin to check the API key."
    if status == 404:
        return f"{p.label} doesn't have the configured model. Ask the site admin to check it."
    if status == 429:
        return f"{p.label} rate limit reached. Wait a minute and try again."
    if status >= 500:
        return f"{p.label} is having problems right now (HTTP {status}). Try again shortly."
    return f"{p.label} refused the request (HTTP {status})."


async def _error_reason(resp: httpx.Response, api_key: str | None) -> str:
    """The provider's own explanation from an error response, for the server log only."""
    data = bytearray()
    async for chunk in resp.aiter_bytes():
        data += chunk
        if len(data) >= MAX_ERROR_BODY_BYTES:
            break
    raw = bytes(data[:MAX_ERROR_BODY_BYTES]).decode("utf-8", errors="replace")
    try:
        error = json.loads(raw).get("error") or {}
        if isinstance(error, str):
            reason = error
        else:
            reason = " ".join(str(error.get(k, "")) for k in ("message", "unlock_url") if error.get(k))
    except (ValueError, AttributeError):
        reason = ""
    if not reason and raw.strip():
        # Gateways often answer with plain text or an HTML page instead of JSON.
        text = " ".join(re.sub(r"<[^>]+>", " ", raw).split())
        reason = f"body: {text[:200]}"
    if api_key:
        reason = reason.replace(api_key, "[key]")
    return reason[:300]


DIAGNOSTIC_HEADERS = ("content-type", "server", "x-request-id", "via", "retry-after")


def _response_details(resp: httpx.Response) -> str:
    """Headers that show which hop answered (e.g. an edge gateway vs. the API), for logs only."""
    found = [f"{h}={resp.headers[h][:80]}" for h in DIAGNOSTIC_HEADERS if h in resp.headers]
    return ", ".join(found) or "no diagnostic headers"


def _texts(p: Provider, payload: Any) -> tuple[list[str], bool]:
    """Answer text from a streamed chunk (`delta`) or full response (`message`), and
    whether a choice reported it finished."""
    if not isinstance(payload, dict):
        raise ValueError("payload is not an object")
    if payload.get("error"):
        log.warning("%s returned an error object: %.200s", p.label, json.dumps(payload["error"]))
        raise ModelError(f"{p.label} couldn't answer that request.")
    texts, finished = [], False
    for choice in payload.get("choices") or []:
        if not isinstance(choice, dict):
            raise ValueError("choice is not an object")
        part = choice.get("delta") or choice.get("message") or {}
        content = part.get("content") if isinstance(part, dict) else None
        if isinstance(content, str) and content:
            texts.append(content)
        finished = finished or bool(choice.get("finish_reason"))
    return texts, finished


def build_messages(prompt: str, system: str | None = None, system_in_user: bool = False) -> list[dict]:
    instructions = system or SYSTEM_PROMPT
    if system_in_user:
        return [{"role": "user", "content": f"{instructions}\n\n---\n\n{prompt}"}]
    return [{"role": "system", "content": instructions}, {"role": "user", "content": prompt}]


def _endpoint(p: Provider) -> str:
    """HTTPS, or plain HTTP only to this machine and only without a key."""
    parts = urlsplit(p.base_url)
    local_http = parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS and not p.api_key
    if (parts.scheme != "https" and not local_http) or not parts.hostname or parts.username or parts.password:
        # load_settings() validates too; this guards Settings built directly.
        raise ModelError(f"{p.label} isn't configured correctly. Ask the site admin to check it.")
    return p.base_url.rstrip("/") + "/chat/completions"


async def _read_json(p: Provider, resp: httpx.Response, deadline: _Deadline) -> Any:
    data = bytearray()
    source = resp.aiter_bytes().__aiter__()
    while True:
        try:
            chunk = await deadline.read(source.__anext__())
        except StopAsyncIteration:
            break
        data += chunk
        if len(data) > MAX_JSON_BYTES:
            raise ModelError(f"{p.label} sent a response that was too large.")
    return json.loads(bytes(data).decode("utf-8"))


async def _stream(p: Provider, prompt: str, client_factory: ClientFactory,
                  system: str | None = None, json_mode: bool = False) -> AsyncIterator[str]:
    url = _endpoint(p)
    body = {"model": p.model, "messages": build_messages(prompt, system, p.system_in_user), "stream": True}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    headers = {"Accept": "text/event-stream"}
    if p.api_key:
        headers["Authorization"] = f"Bearer {p.api_key}"
    async with client_factory() as client:
        async with client.stream("POST", url, json=body, headers=headers) as resp:
            if resp.status_code != 200:
                reason = await _error_reason(resp, p.api_key)
                log.warning("%s HTTP %s (model %s; %s): %s [%s]", p.label, resp.status_code, p.model,
                            p.admin_hint, reason or "no reason given", _response_details(resp))
                raise ModelError(_status_message(p, resp.status_code, reason))
            deadline = _Deadline(p)
            if "text/event-stream" not in resp.headers.get("content-type", ""):
                # Some gateways ignore stream=true and return one JSON response.
                texts, _ = _texts(p, await _read_json(p, resp, deadline))
                for text in texts:
                    yield text
                return
            produced, finished = 0, False
            async for line in deadline.lines(resp):
                if len(line) > MAX_LINE_CHARS:
                    raise ModelError(f"{p.label} sent a response that was too large.")
                if not line.startswith("data:"):
                    continue
                data = line[len("data:"):].strip()
                if data == "[DONE]":
                    return
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue  # keep-alives and comments
                texts, done = _texts(p, chunk)
                finished = finished or done
                for text in texts:
                    produced += len(text)
                    if produced > MAX_ANSWER_CHARS:
                        raise ModelError("The answer was too long and was cut off.")
                    yield text
            if not finished:
                raise ModelError(f"The connection to {p.label} dropped before the answer finished.")


# --- Anthropic (official SDK) --------------------------------------------------------

ANTHROPIC_MAX_TOKENS = 16000
# Server-side refusal fallback: if Claude's safety classifiers decline, Anthropic re-runs the
# request on its recommended fallback model in the same call.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
AnthropicFactory = Callable[[Provider], Any]


def _anthropic_client(p: Provider) -> anthropic.AsyncAnthropic:
    timeout = anthropic.Timeout(p.read_timeout_s, connect=CONNECT_TIMEOUT_S)
    return anthropic.AsyncAnthropic(
        # One retry keeps worst-case time inside the deadline; trust_env=False ignores
        # HTTP(S)_PROXY so prompts go only to api.anthropic.com (same as the other providers).
        api_key=p.api_key, max_retries=1, timeout=timeout,
        http_client=anthropic.DefaultAsyncHttpxClient(timeout=timeout, trust_env=False),
    )


def _claude_options(p: Provider) -> dict:
    """Effort and the server-side refusal fallback exist on current Claude 5.x models, not Haiku 4.5
    (which rejects `effort` and doesn't run the classifiers the fallback is for)."""
    if p.model.startswith("claude-haiku"):
        return {}
    return {"output_config": {"effort": p.effort or "low"}, "betas": [FALLBACK_BETA], "fallbacks": "default"}


async def _stream_anthropic(p: Provider, prompt: str, factory: AnthropicFactory,
                            system: str | None = None) -> AsyncIterator[str]:
    deadline = _Deadline(p)
    produced = 0
    async with factory(p) as client, contextlib.AsyncExitStack() as stack:
        manager = client.beta.messages.stream(
            model=p.model,
            max_tokens=ANTHROPIC_MAX_TOKENS,
            system=system or SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
            **_claude_options(p),
        )
        # Entering the manager sends the request (with SDK retries), so it counts against the deadline.
        stream = await deadline.read(stack.enter_async_context(manager))
        source = stream.text_stream.__aiter__()
        while True:
            try:
                text = await deadline.read(source.__anext__())
            except StopAsyncIteration:
                break
            produced += len(text)
            if produced > MAX_ANSWER_CHARS:
                raise ModelError("The answer was too long and was cut off.")
            yield text
        final = await deadline.read(stream.get_final_message())
    if final.stop_reason == "refusal":
        log.info("Claude declined a request (category %s)", getattr(final.stop_details, "category", None))
        raise ModelError("Claude declined to answer this request.")
    if final.stop_reason in ("max_tokens", "model_context_window_exceeded"):
        raise ModelError("The answer was too long and was cut off.")


async def _stream_anthropic_safe(p: Provider, prompt: str, factory: AnthropicFactory | None,
                                 system: str | None = None) -> AsyncIterator[str]:
    try:
        async for text in _stream_anthropic(p, prompt, factory or _anthropic_client, system):
            yield text
    except ModelError:
        raise
    except anthropic.APITimeoutError as exc:
        raise ModelError(f"{p.label} took too long to respond. Try again.") from exc
    except anthropic.APIConnectionError as exc:
        log.warning("%s unreachable: %s", p.label, type(exc).__name__)
        raise ModelError(f"Couldn't reach {p.label}. {p.unreachable_hint}".strip()) from exc
    except anthropic.APIStatusError as exc:
        log.warning("%s HTTP %s (model %s; %s): %.200s [request-id=%s]", p.label, exc.status_code, p.model,
                    p.admin_hint, exc.message, getattr(exc, "request_id", None))
        if exc.status_code == 529:
            raise ModelError(f"{p.label} is busy right now. Try again in a minute.") from exc
        raise ModelError(_status_message(p, exc.status_code, "")) from exc
    except httpx2.HTTPError as exc:
        # Mid-stream transport errors aren't wrapped by the SDK's stream iterator.
        log.warning("%s connection dropped mid-answer: %s", p.label, type(exc).__name__)
        raise ModelError(f"The connection to {p.label} dropped before the answer finished.") from exc
    except (ValueError, TypeError, AttributeError) as exc:
        log.warning("%s sent an unreadable response: %s", p.label, type(exc).__name__)
        raise ModelError(f"{p.label} sent a response Azimuth couldn't read.") from exc


async def stream_chat(p: Provider, prompt: str, client_factory: ClientFactory | None = None,
                      anthropic_factory: AnthropicFactory | None = None,
                      system: str | None = None, json_mode: bool = False) -> AsyncIterator[str]:
    """Yield answer text from a provider as it arrives. `system` overrides the default prompt;
    `json_mode` asks OpenAI-compatible providers for a JSON object (ignored for Claude)."""
    if p.kind == "anthropic":
        async for text in _stream_anthropic_safe(p, prompt, anthropic_factory, system):
            yield text
        return
    client_factory = client_factory or _client_for(p)
    try:
        async for text in _stream(p, prompt, client_factory, system, json_mode):
            yield text
    except ModelError:
        raise
    except httpx.TimeoutException as exc:
        raise ModelError(f"{p.label} took too long to respond. Try again.") from exc
    except httpx.DecodingError as exc:
        log.warning("%s sent an undecodable body: %s", p.label, type(exc).__name__)
        raise ModelError(f"{p.label} sent a response Azimuth couldn't read.") from exc
    except httpx.RequestError as exc:
        log.warning("%s unreachable: %s", p.label, type(exc).__name__)
        raise ModelError(f"Couldn't reach {p.label}. {p.unreachable_hint}".strip()) from exc
    except (ValueError, TypeError, AttributeError, UnicodeDecodeError) as exc:
        log.warning("%s sent an unreadable response: %s", p.label, type(exc).__name__)
        raise ModelError(f"{p.label} sent a response Azimuth couldn't read.") from exc
