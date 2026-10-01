from __future__ import annotations

import base64
import email as email_lib
from email import policy

import httpx
import pytest

from app import emailer
from app.config import Settings

MSG = emailer.verification_email("cdt@westpoint.edu", "Cadet Smith", "http://testserver/verify#token=abc")


def make_settings(**overrides) -> Settings:
    return Settings(database_url="sqlite:///:memory:", app_url="http://testserver",
                    cookie_secure=False, **overrides)


GMAIL = dict(gmail_client_id="cid", gmail_client_secret="csecret", gmail_refresh_token="rtoken",
             email_from="Azimuth <sender@gmail.com>")


class FakeGoogle:
    """Records calls and answers like Google's token and Gmail send endpoints."""

    def __init__(self, token_status: int = 200, send_status: int = 200):
        self.token_status, self.send_status = token_status, send_status
        self.token_calls: list[dict] = []
        self.send_calls: list[dict] = []

    def post(self, url, data=None, json=None, headers=None, timeout=None):
        request = httpx.Request("POST", url)
        if url == emailer.GOOGLE_TOKEN_URL:
            self.token_calls.append(data)
            body = {"access_token": "atoken", "expires_in": 3599} if self.token_status == 200 \
                else {"error": "invalid_grant"}
            return httpx.Response(self.token_status, json=body, request=request)
        if url == emailer.GMAIL_SEND_URL:
            self.send_calls.append({"json": json, "headers": headers})
            return httpx.Response(self.send_status, json={"id": "m1"}, request=request)
        raise AssertionError(f"unexpected URL {url}")


@pytest.fixture
def google(monkeypatch) -> FakeGoogle:
    fake = FakeGoogle()
    monkeypatch.setattr(emailer.httpx, "post", fake.post)
    emailer._gmail_token_cache.clear()
    return fake


def decode_raw(raw: str) -> email_lib.message.EmailMessage:
    return email_lib.message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)


def test_backend_selection_prefers_gmail_then_resend_then_console():
    assert make_settings().email_backend == "console"
    assert make_settings(resend_api_key="re_x").email_backend == "resend"
    assert make_settings(resend_api_key="re_x", **GMAIL).email_backend == "gmail"
    partial = dict(GMAIL, gmail_refresh_token=None)
    assert make_settings(**partial).email_backend == "console"


def test_gmail_send_refreshes_token_and_posts_mime(google):
    assert emailer.send(make_settings(**GMAIL), MSG) is True

    assert google.token_calls == [{"client_id": "cid", "client_secret": "csecret",
                                   "refresh_token": "rtoken", "grant_type": "refresh_token"}]
    (call,) = google.send_calls
    assert call["headers"]["Authorization"] == "Bearer atoken"
    mime = decode_raw(call["json"]["raw"])
    assert mime["To"] == "cdt@westpoint.edu"
    assert mime["From"] == "Azimuth <sender@gmail.com>"
    assert mime["Subject"] == "Confirm your Azimuth account"
    assert "verify#token=abc" in mime.get_body(("plain",)).get_content()
    assert "Confirm email" in mime.get_body(("html",)).get_content()


def test_gmail_access_token_is_cached_between_sends(google):
    settings = make_settings(**GMAIL)
    emailer.send(settings, MSG)
    emailer.send(settings, MSG)
    assert len(google.token_calls) == 1 and len(google.send_calls) == 2


def test_gmail_token_refresh_failure_returns_false(google):
    google.token_status = 400
    assert emailer.send(make_settings(**GMAIL), MSG) is False
    assert google.send_calls == []


def test_gmail_send_rejection_returns_false_and_drops_cached_token(google):
    google.send_status = 401
    settings = make_settings(**GMAIL)
    assert emailer.send(settings, MSG) is False
    google.send_status = 200
    assert emailer.send(settings, MSG) is True
    assert len(google.token_calls) == 2


def test_gmail_network_error_returns_false(monkeypatch):
    def boom(*args, **kwargs):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(emailer.httpx, "post", boom)
    emailer._gmail_token_cache.clear()
    assert emailer.send(make_settings(**GMAIL), MSG) is False


def test_gmail_malformed_token_response_returns_false(monkeypatch):
    def not_json(url, **kwargs):
        return httpx.Response(200, text="<html>captive portal</html>", request=httpx.Request("POST", url))
    monkeypatch.setattr(emailer.httpx, "post", not_json)
    emailer._gmail_token_cache.clear()
    assert emailer.send(make_settings(**GMAIL), MSG) is False


def test_gmail_bad_email_from_returns_false(google):
    settings = make_settings(**dict(GMAIL, email_from="Azimuth <a@b.com>\r\nBcc: x@evil.test"))
    assert emailer.send(settings, MSG) is False
    assert google.send_calls == []
