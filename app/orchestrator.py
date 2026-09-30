"""Orchestrator (MOCK).

Streams the same event types the real pipeline will emit, so the UI can be
built and tested before any API keys exist. Replace `plan()`, `search()` and
`call_model()` with real GenAI.mil / Anthropic / Ollama calls later; the event
contract to the UI stays the same.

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

from .policy import GateResult

CODE_WORDS = ("code", "python", "script", "debug", "function", "bug")
SIMPLE_WORDS = ("summarize", "define", "rewrite", "what is", "shorten")


def plan(query: str, gate: GateResult) -> list[dict]:
    """Stand-in for the GenAI.mil planner. Gate always wins over task type."""
    q = query.lower()
    if any(w in q for w in CODE_WORDS) and "anthropic" in gate.routes:
        route = "anthropic"
    elif any(w in q for w in SIMPLE_WORDS) and "ollama" in gate.routes:
        route = "ollama"
    else:
        route = "genai_mil"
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


async def run(query: str, gate: GateResult) -> AsyncIterator[dict]:
    yield {"type": "policy", "label": gate.label, "routes": gate.routes,
           "triggers": gate.triggers}

    if gate.rejected:
        yield {"type": "error", "text": (
            "Possible classified markings detected. This request was not "
            "processed. Do not enter classified information on this system; "
            "contact your security manager if a spill occurred.")}
        yield {"type": "done"}
        return

    yield {"type": "status", "text": "Planning"}
    steps = plan(query, gate)
    yield {"type": "plan", "steps": steps}

    yield {"type": "status", "text": "Searching sources"}
    for src in await search(query):
        yield {"type": "source", **src}

    yield {"type": "status", "text": f"Drafting with {steps[1]['route']}"}
    async for tok in call_model(steps[1]["route"], query):
        yield {"type": "token", "text": tok}

    yield {"type": "done"}
