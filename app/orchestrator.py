"""Orchestrator.

Streams the event types below to the UI. Providers are live when configured
(GenAI.mil with STARK_API_KEY, Ollama with OLLAMA_MODEL, Claude with
ANTHROPIC_API_KEY). Only routes that are connected AND allowed by the policy
gate are used.

When two or more models are allowed for a chat, a lead model plans it
(app/planner.py): Claude for Unrestricted chats (fast), else GenAI.mil. One
step -> that model answers directly; several -> the assigned models run the
steps (independent ones in parallel) and the lead combines the results.
Otherwise a rule-based planner picks one route. With nothing configured, every
route is a MOCK so the UI can still be built and tested.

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
import logging
from typing import AsyncIterator

from . import planner, providers
from .config import Settings
from .policy import ORDER, GateResult

CODE_WORDS = ("code", "python", "script", "debug", "function", "bug")
SIMPLE_WORDS = ("summarize", "define", "rewrite", "what is", "shorten")
FALLBACK_ORDER = ("genai_mil", "ollama", "anthropic")
log = logging.getLogger("azimuth.orchestrator")
PLANNED_DEADLINE_S = 480   # whole multi-step chat; each step also has its provider's own deadline
TOO_SLOW = "This request took too long to finish. Try a simpler or shorter request."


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


async def _collect(provider: providers.Provider, prompt: str, extra: dict, system: str | None = None,
                   json_mode: bool = False) -> str:
    """A provider's whole answer (for planning and intermediate steps)."""
    stream = providers.stream_chat(provider, prompt, system=system, json_mode=json_mode, **extra)
    return "".join([text async for text in stream])


async def _answer(provider: providers.Provider, prompt: str, extra: dict,
                  system: str | None = None) -> AsyncIterator[dict]:
    """Stream one provider's answer to the user as token events."""
    yield {"type": "status", "text": f"Drafting with {provider.label} ({provider.model})"}
    try:
        async for text in providers.stream_chat(provider, prompt, system=system, **extra):
            yield {"type": "token", "text": text}
    except providers.ModelError as exc:
        yield {"type": "error", "text": str(exc)}


async def _planned(query: str, gate: GateResult, connected: dict[str, providers.Provider],
                   allowed: list[str], lead_route: str, extra: dict) -> AsyncIterator[dict]:
    """The lead model (Claude for Unrestricted chats, else GenAI.mil) plans the chat, the assigned
    models run the steps, and the lead combines their results."""
    lead = connected[lead_route]
    yield {"type": "status", "text": f"Planning with {lead.label}"}
    try:
        reply = await _collect(lead, query, extra, planner.planner_system(allowed), json_mode=True)
        steps = planner.parse_plan(reply, allowed, lead_route)
    except (providers.ModelError, planner.PlanError) as exc:
        # Planning is an optimization: fall back to rule-based routing rather than failing.
        log.warning("%s planning failed (%s); using rule-based routing", lead.label, exc)
        route = plan(query, gate, frozenset(connected))[0]["route"] or lead_route
        yield {"type": "plan", "steps": [{"task": "Draft answer", "route": route}]}
        async for event in _answer(connected[route], query, extra):
            yield event
        return

    if len(steps) == 1:  # one model can handle it: answer directly, no combining pass
        yield {"type": "plan", "steps": [{"task": steps[0].task, "route": steps[0].route}]}
        async for event in _answer(connected[steps[0].route], query, extra):
            yield event
        return

    yield {"type": "plan", "steps": [{"task": s.task, "route": s.route} for s in steps]
           + [{"task": "Combine answer", "route": lead_route}]}
    results: dict[int, str] = {}
    loop = asyncio.get_running_loop()
    end = loop.time() + PLANNED_DEADLINE_S
    for wave in planner.waves(steps):
        names = ", ".join(f"{s.task} ({connected[s.route].label})" for s in wave)
        ids = " & ".join(str(s.id) for s in wave)
        yield {"type": "status", "text": f"Step {ids} of {len(steps)}: {names}"}
        remaining = end - loop.time()
        if remaining <= 0:
            yield {"type": "error", "text": TOO_SLOW}
            return
        try:  # waits on our own gather (never across a yield), so the timeout is safe here
            outcomes = await asyncio.wait_for(asyncio.gather(
                *(_collect(connected[s.route], planner.step_prompt(query, s, results), extra) for s in wave),
                return_exceptions=True,
            ), remaining)
        except asyncio.TimeoutError:
            log.warning("Planned chat hit the %ss overall deadline", PLANNED_DEADLINE_S)
            yield {"type": "error", "text": TOO_SLOW}
            return
        for step, outcome in zip(wave, outcomes):
            if isinstance(outcome, providers.ModelError):
                log.warning("Step %s (%s) failed: %s", step.id, step.route, outcome)
                results[step.id] = "(This step failed; no result is available.)"
            elif isinstance(outcome, BaseException):
                raise outcome
            else:
                results[step.id] = outcome
    if loop.time() >= end:
        yield {"type": "error", "text": TOO_SLOW}
        return
    yield {"type": "status", "text": f"Combining the results with {lead.label}"}
    try:
        async for text in providers.stream_chat(lead, planner.synthesis_prompt(query, steps, results),
                                                system=planner.SYNTHESIS_SYSTEM, **extra):
            yield {"type": "token", "text": text}
    except providers.ModelError as exc:
        yield {"type": "error", "text": str(exc)}


async def run(query: str, gate: GateResult, settings: Settings | None = None,
              client_factory: providers.ClientFactory | None = None,
              anthropic_factory: providers.AnthropicFactory | None = None) -> AsyncIterator[dict]:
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
    extra = {k: v for k, v in (("client_factory", client_factory),
                               ("anthropic_factory", anthropic_factory)) if v}
    allowed = [r for r in gate.routes if r in connected]
    lead = planner.lead_route(allowed)
    if lead:
        async for event in _planned(query, gate, connected, allowed, lead, extra):
            yield event
        yield {"type": "done"}
        return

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
        async for event in _answer(connected[route], query, extra):
            yield event
    else:
        yield {"type": "status", "text": f"Drafting with {route}"}
        async for tok in call_model(route, query):
            yield {"type": "token", "text": tok}

    yield {"type": "done"}
