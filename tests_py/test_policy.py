from __future__ import annotations

import pytest

from app import labels, policy
from app.policy import gate, regex_scan

ZWSP = "​"
FULLWIDTH_CUI = "ＣＵＩ"  # fullwidth C, U, I


# --- Gaps called out in .jarvis-task.md: these must FAIL before the fix. ---

class TestObfuscationEvasion:
    def test_fullwidth_letters_normalize_to_cui(self):
        label, _ = regex_scan(f"classify this as {FULLWIDTH_CUI} please")
        assert label == "cui"

    def test_zero_width_char_inside_cui_marking(self):
        label, _ = regex_scan(f"this is C{ZWSP}UI material")
        assert label == "cui"

    def test_zero_width_char_inside_secret_noforn_marking(self):
        label, _ = regex_scan(f"SE{ZWSP}CRET//NOFORN briefing")
        assert label == "classified"

    def test_zero_width_char_after_banner_slashes(self):
        label, _ = regex_scan(f"SECRET//{ZWSP}NOFORN briefing")
        assert label == "classified"


class TestBareBanners:
    def test_bare_top_secret_banner(self):
        label, _ = regex_scan("marked TOP SECRET throughout")
        assert label == "classified"

    def test_bare_secret_line(self):
        label, _ = regex_scan("Header\nSECRET\nBody text")
        assert label == "classified"

    def test_lowercase_secret_prose_not_flagged(self):
        label, _ = regex_scan("keep it secret")
        assert label == "unrestricted"

    def test_lowercase_top_secret_prose_not_flagged(self):
        label, _ = regex_scan("top secret recipe")
        assert label == "unrestricted"


class TestConfidentialMarkings:
    def test_confidential_banner(self):
        label, _ = regex_scan("CONFIDENTIAL//RELIDO memo")
        assert label == "classified"

    def test_c_portion_marking(self):
        label, _ = regex_scan("(C//NOFORN) the convoy departs at dawn")
        assert label == "classified"

    def test_bare_c_parenthetical_not_flagged(self):
        label, _ = regex_scan("(C) 2026 Example Corp, all rights reserved")
        assert label == "unrestricted"

    def test_confidential_prose_not_flagged(self):
        label, _ = regex_scan("please keep a confidential tone in replies")
        assert label == "unrestricted"


class TestDtgFourDigitYear:
    def test_dtg_with_spaces_and_four_digit_year(self):
        label, _ = regex_scan("Execute NLT 202215Z OCT 2026")
        assert label == "cui"

    def test_dtg_compact_with_four_digit_year(self):
        label, _ = regex_scan("Execute NLT 202215QOCT2026")
        assert label == "cui"

    def test_dtg_two_digit_year_still_works(self):
        label, _ = regex_scan("Execute NLT 151230Z JAN 24")
        assert label == "cui"


class TestCuiPhrase:
    def test_cui_phrase_case_insensitive(self):
        label, _ = regex_scan("This document contains Controlled Unclassified Information.")
        assert label == "cui"

        label, _ = regex_scan("this document contains controlled unclassified information.")
        assert label == "cui"


class TestSsnWithSpaces:
    def test_ssn_with_spaces(self):
        label, _ = regex_scan("SSN: 123 45 6789")
        assert label == "pii"

    def test_bare_nine_digits_not_flagged(self):
        label, _ = regex_scan("order number 123456789")
        assert label == "unrestricted"


# --- Regression tests: lock in behavior that must NOT change. ---

class TestExistingMarkingsStillWork:
    @pytest.mark.parametrize("text", [
        "TOP SECRET//SI briefing",
        "SECRET//NOFORN cable",
        "(TS) summary",
        "(S//NOFORN) summary",
        "contains NOFORN restrictions",
        "contains ORCON restrictions",
    ])
    def test_classified_markings(self, text):
        label, _ = regex_scan(text)
        assert label == "classified"

    @pytest.mark.parametrize("text", [
        "marked CUI",
        "CONTROLLED//IMCOM",
        "contains FOUO markings",
        "FOR OFFICIAL USE ONLY",
        "(U//FOUO) summary",
        "REL TO allies",
        "grid 4QFJ12345678",
    ])
    def test_cui_markings(self, text):
        label, _ = regex_scan(text)
        assert label == "cui"

    @pytest.mark.parametrize("text", [
        "SSN 123-45-6789",
        "DoD ID 1234567890",
        "contact me at cadet@westpoint.edu",
    ])
    def test_pii_markings(self, text):
        label, _ = regex_scan(text)
        assert label == "pii"

    def test_lowercase_secret_noforn_not_flagged(self):
        label, _ = regex_scan("secret//noforn style prose is not a real marking")
        assert label == "unrestricted"


class TestMostRestrictiveWins:
    def test_cui_and_classified_together_yields_classified(self):
        label, _ = regex_scan("marked CUI but also TOP SECRET//SI")
        assert label == "classified"

    def test_gate_combines_session_declared_and_scanned(self):
        result = gate("marked CUI", workspace="unrestricted", session_label="pii")
        assert result.label == "cui"


class TestStickySessionLabel:
    def test_session_label_never_downgrades(self):
        result = gate("hello there", workspace="unrestricted", session_label="classified")
        assert result.label == "classified"
        assert result.rejected is True
        assert result.routes == []


class TestWorkspaceAndRoutes:
    def test_official_workspace_is_at_least_official_and_excludes_anthropic(self):
        result = gate("hello there", workspace="official", session_label="unrestricted")
        assert result.label == "official"
        assert "anthropic" not in result.routes

    def test_classified_has_no_routes_and_is_rejected(self):
        result = gate("TOP SECRET//SI", workspace="unrestricted", session_label="unrestricted")
        assert result.label == "classified"
        assert result.routes == []
        assert result.rejected is True


class TestFailClosed:
    def test_scan_error_fails_closed_to_cui(self, monkeypatch):
        def boom(text):
            raise RuntimeError("scanner exploded")

        monkeypatch.setattr(policy, "regex_scan", boom)
        result = gate("hello there", workspace="unrestricted", session_label="unrestricted")
        assert result.label == "cui"


class TestBenignPromptsStayUnrestricted:
    @pytest.mark.parametrize("text", [
        "Summarize the history of West Point",
        "keep it secret",
        "top secret recipe",
        "(C) option",
        "confidential tone",
    ])
    def test_benign(self, text):
        result = gate(text, workspace="unrestricted", session_label="unrestricted")
        assert result.label == "unrestricted"
        assert result.rejected is False


class TestLabelsEscalate:
    def test_escalate_never_downgrades(self):
        labels.clear()
        assert labels.escalate(1, "s1", "cui") == "cui"
        assert labels.escalate(1, "s1", "unrestricted") == "cui"
        assert labels.escalate(1, "s1", "classified") == "classified"
        assert labels.escalate(1, "s1", "cui") == "classified"

    def test_escalate_is_keyed_per_user(self):
        labels.clear()
        labels.escalate(1, "s1", "classified")
        assert labels.get(1, "s1") == "classified"
        assert labels.get(2, "s1") == "unrestricted"
        assert labels.escalate(2, "s1", "pii") == "pii"
        assert labels.get(1, "s1") == "classified"
