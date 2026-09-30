"""Sticky per-conversation sensitivity labels set by the policy gate.

Keyed by (user id, session id) so one user can never read or influence
another's label. In memory: after a restart, saved conversations fall back to
the label stored in the database (see main.chat). PII/CUI conversations are
never saved, so their label lives only here for the life of the process.
"""
from __future__ import annotations

import threading

from .policy import _max

# Labels whose conversations the public deployment must not persist.
NOT_STORED = frozenset({"pii", "cui", "classified"})

_labels: dict[tuple[int, str], str] = {}
_lock = threading.Lock()


def get(user_id: int, session_id: str) -> str:
    with _lock:
        return _labels.get((user_id, session_id), "unrestricted")


def escalate(user_id: int, session_id: str, label: str) -> str:
    """Raises the stored label to at least `label` and returns the result."""
    with _lock:
        key = (user_id, session_id)
        _labels[key] = _max(_labels.get(key, "unrestricted"), label)
        return _labels[key]


def clear() -> None:
    with _lock:
        _labels.clear()
