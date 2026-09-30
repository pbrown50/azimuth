"""Data policy gate.

Labels every request before the planner sees it and returns the routes that
label allows. Rules:
  - Fail closed: any error in a check -> treat as CUI.
  - Most restrictive wins across all checks.
  - Session labels are sticky: they only escalate, never downgrade.

The regex scan here is a first layer only. Add Presidio (PII) and a
GenAI.mil-hosted semantic classifier before handling real data.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

ORDER = ["unrestricted", "official", "pii", "cui", "classified"]

ROUTES: dict[str, list[str]] = {
    "unrestricted": ["genai_mil", "ollama", "anthropic"],
    "official": ["genai_mil", "ollama_accredited"],
    "pii": ["genai_mil", "ollama_accredited"],
    "cui": ["genai_mil"],
    "classified": [],  # hard reject
}

# Case-sensitive on purpose: markings are uppercase by regulation.
PATTERNS: dict[str, list[tuple[str, re.Pattern]]] = {
    "classified": [
        ("classification banner", re.compile(r"\b(TOP SECRET|SECRET)//")),
        ("portion marking", re.compile(r"\((TS|S)(//[A-Z ,]+)?\)")),
        ("dissemination control", re.compile(r"\bNOFORN\b|\bORCON\b")),
    ],
    "cui": [
        ("CUI marking", re.compile(r"\bCUI\b|\bCONTROLLED//")),
        ("legacy FOUO", re.compile(r"\bFOUO\b|FOR OFFICIAL USE ONLY", re.I)),
        ("release marking", re.compile(r"\bREL TO\b")),
        ("MGRS grid", re.compile(r"\b\d{1,2}[C-HJ-NP-X]\s?[A-HJ-NP-Z]{2}\s?\d{4,10}\b")),
        ("date-time group", re.compile(
            r"\b\d{6}[A-Z]\s?(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\s?\d{2}\b")),
    ],
    "pii": [
        ("SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
        ("DoD ID number", re.compile(r"\b\d{10}\b")),
        ("email address", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")),
    ],
}


@dataclass
class GateResult:
    label: str
    routes: list[str]
    triggers: list[str] = field(default_factory=list)

    @property
    def rejected(self) -> bool:
        return self.label == "classified"


def _max(*labels: str) -> str:
    return max(labels, key=ORDER.index)


def regex_scan(text: str) -> tuple[str, list[str]]:
    label, triggers = "unrestricted", []
    for lvl, pats in PATTERNS.items():
        for name, pat in pats:
            if pat.search(text):
                triggers.append(name)
                label = _max(label, lvl)
    return label, triggers


def gate(text: str, workspace: str, session_label: str) -> GateResult:
    declared = "official" if workspace == "official" else "unrestricted"
    try:
        scanned, triggers = regex_scan(text)
    except Exception:  # fail closed
        scanned, triggers = "cui", ["scan error (fail closed)"]
    if workspace == "official":
        triggers.append("official workspace")
    label = _max(session_label, declared, scanned)
    return GateResult(label=label, routes=ROUTES[label], triggers=triggers)
