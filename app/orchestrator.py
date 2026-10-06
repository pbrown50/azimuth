"""Orchestrator.

Streams the event types below to the UI. Providers are live when configured
(GenAI.mil with STARK_API_KEY, Ollama with OLLAMA_MODEL); the planner then only
picks routes that are connected AND allowed by the policy gate, and skips the
placeholder search. With nothing configured, every route is a MOCK so the UI
can still be built and tested.

Event types (one JSON object per SSE message):
  status  {text}                         progress line
  policy  {label, routes, triggers}      gate result
  plan    {steps: [{task, route}]}       planner decision
  source  {id, title, url, snippet}      one citation
  token   {text}                         streamed answer text
  error   {text}                         request refused / failed
  done    {}
"""
from __future__ import annotations

import asyncio
from typing import AsyncIterator

from . import providers
from .config import Settings
from .policy import ORDER, GateResult

CODE_WORDS = ("code", "python", "script", "debug", "function", "bug")
SIMPLE_WORDS = ("summarize", "define", "rewrite", "what is", "shorten")
FALLBACK_ORDER = ("genai_mil", "ollama", "anthropic")


def live_routes(settings: Settings | None) -> frozenset[str]:
    """Routes backed by a real, configured provider."""
    return frozenset(providers.live(settings))


def plan(query: str, gate: GateResult, live: frozenset[str] = frozenset()) -> list[dict]:
    """Rule-based planner. Gate always wins over task type; once any provider is live,
    only live routes are chosen. The draft route is None when no live route is allowed."""
    q = query.lower()

    def usable(route: str) -> bool:
        return route in gate.routes and (not live or route in live)

    if any(w in q for w in CODE_WORDS) and usable("anthropic"):
        route = "anthropic"
    elif any(w in q for w in SIMPLE_WORDS) and usable("ollama"):
        route = "ollama"
    else:
        route = next((r for r in FALLBACK_ORDER if usable(r)), None)
    if live:
        # No real search yet: don't show placeholder sources next to a real answer.
        return [{"task": "Draft answer", "route": route}]
    return [
        {"task": "Search sources", "route": "search"},
        {"task": "Draft answer", "route": route},
        {"task": "Synthesize + cite", "route": "genai_mil"},
    ]


async def search(query: str) -> list[dict]:
    await asyncio.sleep(0.4)
    return [
        {"id": 1, "title": "Army Doctrine Publication 6-0: Mission Command",
         "url": "https://armypubs.army.mil/", "snippet": "Placeholder source for UI testing."},
        {"id": 2, "title": "DoDI 5200.48 — Controlled Unclassified Information",
         "url": "https://www.esd.whs.mil/", "snippet": "Placeholder source for UI testing."},
        {"id": 3, "title": "GenAI.mil platform overview",
         "url": "https://www.genai.mil/", "snippet": "Placeholder source for UI testing."},
    ]


async def call_model(route: str, prompt: str) -> AsyncIterator[str]:
    text = (
        f"**Mock response** from the `{route}` route. This is placeholder text so "
        f"you can test streaming, citations, and layout before connecting real "
        f"APIs [1]. The policy gate ran first and limited which models this "
        f"request could use [2]. Once the providers are wired in, this area will "
        f"stream the synthesized answer with inline citations [3].\n\n"
        f"You asked: \"{prompt[:200]}\""
    )
    for word in text.split(" "):
        await asyncio.sleep(0.03)
        yield word + " "


async def run(query: str, gate: GateResult, settings: Settings | None = None,
              client_factory: providers.ClientFactory | None = None) -> AsyncIterator[dict]:
    yield {"type": "policy", "label": gate.label, "routes": gate.routes,
           "triggers": gate.triggers}

    if gate.rejected:
        yield {"type": "error", "text": (
            "Possible classified markings detected. This request was not "
            "processed. Do not enter classified information on this system; "
            "contact your security manager if a spill occurred.")}
        yield {"type": "done"}
        return

    if settings and settings.hosted and ORDER.index(gate.label) > ORDER.index(settings.hosted_max_label):
        yield {"type": "error", "text": (
            f"This site isn't approved for {gate.label.upper()} data, so the request wasn't sent "
            "anywhere. Remove the sensitive details, or use an approved system for official work.")}
        yield {"type": "done"}
        return

    connected = providers.live(settings)
    live = frozenset(connected)
    yield {"type": "status", "text": "Planning"}
    steps = plan(query, gate, live)
    route = next(s["route"] for s in steps if s["task"] == "Draft answer")
    if route is None:
        yield {"type": "error", "text": (
            f"No connected model is approved for {gate.label.upper()} data on this server, so the "
            "request wasn't sent anywhere. Remove the sensitive details or use an approved system.")}
        yield {"type": "done"}
        return
    yield {"type": "plan", "steps": steps}

    if not live:
        yield {"type": "status", "text": "Searching sources"}
        for src in await search(query):
            yield {"type": "source", **src}

    if route in connected:
        provider = connected[route]
        yield {"type": "status", "text": f"Drafting with {provider.label} ({provider.model})"}
        extra = {"client_factory": client_factory} if client_factory else {}
        try:
            async for text in providers.stream_chat(provider, query, **extra):
                yield {"type": "token", "text": text}
        except providers.ModelError as exc:
            yield {"type": "error", "text": str(exc)}
    else:
        yield {"type": "status", "text": f"Drafting with {route}"}
        async for tok in call_model(route, query):
            yield {"type": "token", "text": tok}

    yield {"type": "done"}
