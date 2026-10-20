"""Hosted deploys refuse chats above HOSTED_MAX_LABEL before any model is called."""
from __future__ import annotations

import pytest

from app import orchestrator
from app.config import Settings, _hosted_max_label, load_settings
from app.policy import gate

from test_genai_mil import KEY, FakeGenAI, answers, collect


def hosted(**overrides) -> Settings:
    base = dict(database_url="sqlite://", app_url="http://testserver", cookie_secure=False,
                genai_mil_api_key=KEY, hosted=True, genai_mil_allow_hosted=True)
    return Settings(**{**base, **overrides})


def run(query: str, s: Settings, fake: FakeGenAI, workspace: str = "personal") -> list[dict]:
    return collect(orchestrator.run(query, gate(query, workspace, "unrestricted"), s, fake.factory))


def test_unrestricted_chats_reach_genai_on_the_hosted_site():
    fake = FakeGenAI()
    events = run("Explain troop leading procedures", hosted(), fake)
    assert len(answers(fake)) == 1 and not any(e["type"] == "error" for e in events)


@pytest.mark.parametrize("query, workspace, label", [
    ("Draft the weekly training memo", "official", "OFFICIAL"),
    ("Email jdoe@westpoint.edu the roster", "personal", "PII"),
    ("SSN 123-45-6789 for the packet", "personal", "PII"),
    ("CUI summary for grid 18TWL1234567890", "personal", "CUI"),
])
def test_sensitive_chats_are_refused_on_the_hosted_site_without_sending(query, workspace, label):
    fake = FakeGenAI()
    events = run(query, hosted(), fake, workspace)
    errors = [e["text"] for e in events if e["type"] == "error"]
    assert errors and f"isn't approved for {label} data" in errors[0]
    assert fake.requests == [] and not any(e["type"] in ("plan", "token") for e in events)


def test_local_runs_ignore_the_hosted_limit():
    fake = FakeGenAI()
    run("Email jdoe@westpoint.edu the roster", hosted(hosted=False), fake)
    assert len(answers(fake)) == 1


def test_limit_can_be_raised_explicitly():
    fake = FakeGenAI()
    run("Draft the weekly training memo", hosted(hosted_max_label="official"), fake, "official")
    assert len(answers(fake)) == 1


def test_hosted_max_label_env(monkeypatch):
    monkeypatch.delenv("HOSTED_MAX_LABEL", raising=False)
    assert load_settings().hosted_max_label == "unrestricted"
    monkeypatch.setenv("HOSTED_MAX_LABEL", "PII")
    assert load_settings().hosted_max_label == "pii"
    with pytest.raises(ValueError):
        _hosted_max_label("classified")
