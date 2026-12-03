"""Unit tests for app.policy.gate, the data-policy gate that labels every prompt
before any model sees it.

Properties under test:
  1. Each pattern family maps to the right label (unrestricted .. classified).
  2. Most restrictive label wins when several triggers match.
  3. Session labels are sticky: they escalate, never downgrade.
  4. The Official workspace raises the floor to "official".
  5. A scan error fails closed to CUI.
  6. Routes returned always match the label's allow-list.
Known gaps are recorded with strict xfail so they show up in every run.
"""
from __future__ import annotations

import pytest

from app import policy
from app.policy import ORDER, ROUTES, gate, regex_scan


# ---------- 1. Label for each kind of content ----------
@pytest.mark.parametrize("text", [
    "",
    "Help me write an OPORD paragraph about a road march.",
    "What is the max effective range of an M4?",
    "secret santa gift ideas for my platoon",          # lowercase: not a marking
    "My phone is 845-938-1234",                        # 10 digits split by dashes
])
def test_ordinary_text_is_unrestricted(text):
    result = gate(text, workspace="general", session_label="unrestricted")
    assert result.label == "unrestricted"
    assert result.triggers == []
    assert not result.rejected


@pytest.mark.parametrize("text, trigger", [
    ("SSN is 123-45-6789", "SSN"),
    ("DoD ID 1234567890", "DoD ID number"),
    ("email cdt.smith@westpoint.edu", "email address"),
])
def test_pii_patterns(text, trigger):
    result = gate(text, "general", "unrestricted")
    assert result.label == "pii"
    assert trigger in result.triggers
    assert result.routes == ["genai_mil", "ollama_accredited"]


@pytest.mark.parametrize("text, trigger", [
    ("CUI: training schedule", "CUI marking"),
    ("CONTROLLED//SP-PRVCY", "CUI marking"),
    ("for official use only", "legacy FOUO"),      # FOUO is case-insensitive
    ("FOUO memo attached", "legacy FOUO"),
    ("REL TO USA, GBR", "release marking"),
    ("Rally point at 18T WL 8000 1000", "MGRS grid"),
    ("SP at 251300Z NOV 26", "date-time group"),
])
def test_cui_patterns(text, trigger):
    result = gate(text, "general", "unrestricted")
    assert result.label == "cui"
    assert trigger in result.triggers
    assert result.routes == ["genai_mil"]           # CUI never leaves GenAI.mil


@pytest.mark.parametrize("text, trigger", [
    ("SECRET//NOFORN summary", "classification banner"),
    ("TOP SECRET//SI report", "classification banner"),
    ("(S) The unit will move at dawn.", "portion marking"),
    ("(TS//SI) para 2", "portion marking"),
    ("Handle as ORCON", "dissemination control"),
])
def test_classified_markings_are_rejected(text, trigger):
    result = gate(text, "general", "unrestricted")
    assert result.label == "classified"
    assert result.rejected
    assert result.routes == []                      # no model may be called
    assert trigger in result.triggers


# ---------- 2. Most restrictive wins ----------
def test_most_restrictive_label_wins_and_all_triggers_reported():
    text = "SSN 123-45-6789, grid 18T WL 8000 1000, SECRET//NOFORN"
    result = gate(text, "general", "unrestricted")
    assert result.label == "classified"
    assert {"SSN", "MGRS grid", "classification banner"} <= set(result.triggers)


# ---------- 3. Sticky session labels ----------
@pytest.mark.parametrize("session_label", ["official", "pii", "cui"])
def test_session_label_never_downgrades(session_label):
    result = gate("harmless follow-up question", "general", session_label)
    assert result.label == session_label
    assert result.routes == ROUTES[session_label]


def test_session_label_escalates_when_prompt_is_worse():
    assert gate("SSN 123-45-6789", "general", "official").label == "pii"


# ---------- 4. Workspace floor ----------
def test_official_workspace_raises_floor():
    result = gate("Draft a counseling outline.", "official", "unrestricted")
    assert result.label == "official"
    assert "official workspace" in result.triggers
    assert "anthropic" not in result.routes


def test_official_workspace_does_not_lower_a_higher_label():
    assert gate("CUI attached", "official", "unrestricted").label == "cui"


# ---------- 5. Fail closed ----------
def test_scan_error_fails_closed_to_cui(monkeypatch):
    def boom(_text):
        raise RuntimeError("regex engine failure")
    monkeypatch.setattr(policy, "regex_scan", boom)
    result = gate("anything", "general", "unrestricted")
    assert result.label == "cui"
    assert result.routes == ["genai_mil"]
    assert "scan error (fail closed)" in result.triggers


# ---------- 6. Routes always match the allow-list ----------
@pytest.mark.parametrize("label", ORDER)
def test_routes_match_allow_list_for_every_label(label):
    result = gate("plain text", "general", label)
    assert result.label == label
    assert result.routes == ROUTES[label]
    assert result.rejected == (label == "classified")


def test_regex_scan_returns_label_and_triggers():
    label, triggers = regex_scan("FOUO and 123-45-6789")
    assert label == "cui" and triggers == ["legacy FOUO", "SSN"]


# ---------- Known gaps (documented, not yet fixed) ----------
@pytest.mark.xfail(strict=True, reason="Gap: an unknown session label raises ValueError instead of failing closed")
def test_unknown_session_label_fails_closed():
    assert gate("hello", "general", "bogus").label == "cui"


@pytest.mark.xfail(strict=True, reason="Gap: a bare SECRET banner without '//' is not detected")
def test_bare_secret_banner_is_detected():
    assert gate("SECRET\nOperation summary follows", "general", "unrestricted").rejected


@pytest.mark.xfail(strict=True, reason="Gap: any 10-digit number (e.g. an unformatted phone number) is labeled PII")
def test_unformatted_phone_number_is_not_pii():
    assert gate("Call me at 8459381234", "general", "unrestricted").label == "unrestricted"
