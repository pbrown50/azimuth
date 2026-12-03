"""Unit tests for app.auth.normalize_email and app.auth.check_domain, which
together limit Azimuth accounts to approved (westpoint.edu / army.mil) addresses.

Both are pure functions of their inputs (check_domain reads only
settings.allowed_email_domains), so they are tested directly with no database,
network, or HTTP client.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.auth import check_domain, normalize_email

ALLOWED = ["westpoint.edu", "army.mil"]


def settings(domains=ALLOWED):
    return SimpleNamespace(allowed_email_domains=domains)


# ---------- normalize_email ----------
@pytest.mark.parametrize("raw, expected", [
    ("cdt@westpoint.edu", "cdt@westpoint.edu"),
    ("  CDT.Smith@WestPoint.EDU  ", "cdt.smith@westpoint.edu"),
    ("john.doe.mil@army.mil\n", "john.doe.mil@army.mil"),
    ("a+tag@mail.mil", "a+tag@mail.mil"),
])
def test_normalize_email_trims_and_lowercases(raw, expected):
    assert normalize_email(raw) == expected


@pytest.mark.parametrize("raw", [
    "", "   ", "no-at-sign", "@westpoint.edu", "cdt@", "cdt@westpoint",
    "two@@westpoint.edu", "cdt @westpoint.edu", "cdt@west point.edu",
])
def test_normalize_email_rejects_malformed(raw):
    with pytest.raises(HTTPException) as exc:
        normalize_email(raw)
    assert exc.value.status_code == 422


def test_normalize_email_length_boundary():
    domain = "@westpoint.edu"                        # 14 characters
    ok = "a" * (254 - len(domain)) + domain           # exactly 254
    assert normalize_email(ok) == ok
    with pytest.raises(HTTPException):
        normalize_email("a" + ok)                     # 255 -> rejected


# ---------- check_domain ----------
@pytest.mark.parametrize("email", [
    "cdt@westpoint.edu",
    "soldier@army.mil",
    "staff@usma.westpoint.edu",                       # subdomain allowed
    "user@mail.army.mil",
])
def test_check_domain_accepts_allowed_and_subdomains(email):
    assert check_domain(settings(), email) is None


@pytest.mark.parametrize("email", [
    "cdt@gmail.com",
    "cdt@evilwestpoint.edu",                          # suffix without a dot
    "cdt@westpoint.edu.attacker.com",                 # allowed name as prefix
    "cdt@navy.mil",
    "cdt@mil",
])
def test_check_domain_rejects_others(email):
    with pytest.raises(HTTPException) as exc:
        check_domain(settings(), email)
    assert exc.value.status_code == 422
    assert exc.value.detail["code"] == "domain"
    assert "@westpoint.edu" in exc.value.detail["message"]


def test_check_domain_uses_last_at_sign():
    # rsplit on the last "@" means the domain is what follows it
    with pytest.raises(HTTPException):
        check_domain(settings(), "westpoint.edu@gmail.com")


def test_empty_allow_list_permits_any_domain():
    assert check_domain(settings([]), "anyone@example.com") is None


def test_pipeline_normalize_then_check():
    email = normalize_email("  Cadet@USMA.WestPoint.EDU ")
    check_domain(settings(), email)                   # does not raise
    assert email == "cadet@usma.westpoint.edu"
