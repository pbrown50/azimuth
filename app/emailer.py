"""Transactional email: verification and password-reset links.

Backends: "gmail" (Gmail API over HTTPS, GMAIL_* set), "resend" (RESEND_API_KEY
set) or "console" (development: the link is logged so you can click it from the
server output).
"""
from __future__ import annotations

import base64
import html
import logging
import threading
import time
from dataclasses import dataclass
from email.message import EmailMessage

import httpx

from .config import Settings

log = logging.getLogger("azimuth.email")
RESEND_URL = "https://api.resend.com/emails"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
TIMEOUT_S = 10
TOKEN_EXPIRY_MARGIN_S = 60   # refresh the access token a minute before Google expires it

# Short-lived Gmail access token, shared across requests: {"token": str, "expires_at": float}.
_gmail_token_cache: dict[str, object] = {}
_gmail_token_lock = threading.Lock()


@dataclass(frozen=True)
class Email:
    to: str
    subject: str
    text: str
    html: str


def _layout(heading: str, body: str, link: str, button: str, footer: str) -> str:
    link_e = html.escape(link, quote=True)
    return f"""<div style="font-family:system-ui,Segoe UI,sans-serif;max-width:480px;margin:auto;color:#1d1c19">
  <h2 style="font-weight:600">{html.escape(heading)}</h2>
  <p>{html.escape(body)}</p>
  <p><a href="{link_e}" style="display:inline-block;background:#2f5d50;color:#fff;padding:10px 18px;
     border-radius:8px;text-decoration:none">{html.escape(button)}</a></p>
  <p style="color:#6d6a63;font-size:13px">{html.escape(footer)}</p>
  <p style="color:#9a968d;font-size:12px">If the button doesn't work, paste this link into your browser:<br>{link_e}</p>
</div>"""


def verification_email(to: str, name: str, link: str) -> Email:
    body = f"Hi {name}, confirm your email to finish creating your Azimuth account."
    footer = "This link expires in 24 hours. If you didn't sign up, you can ignore this email."
    return Email(to=to, subject="Confirm your Azimuth account",
                 text=f"{body}\n\n{link}\n\n{footer}",
                 html=_layout("Confirm your email", body, link, "Confirm email", footer))


def reset_email(to: str, name: str, link: str) -> Email:
    body = f"Hi {name}, someone asked to reset your Azimuth password."
    footer = "This link expires in 1 hour. If it wasn't you, ignore this email; your password won't change."
    return Email(to=to, subject="Reset your Azimuth password",
                 text=f"{body}\n\n{link}\n\n{footer}",
                 html=_layout("Reset your password", body, link, "Choose a new password", footer))


def send(settings: Settings, email: Email) -> bool:
    """Sends an email; returns False (and logs) on failure instead of raising."""
    backend = settings.email_backend
    if backend == "console":
        log.warning("[console email] to=%s subject=%s\n%s", email.to, email.subject, email.text)
        return True
    if backend == "gmail":
        return _send_gmail(settings, email)
    return _send_resend(settings, email)


def _send_resend(settings: Settings, email: Email) -> bool:
    try:
        resp = httpx.post(
            RESEND_URL,
            headers={"Authorization": f"Bearer {settings.resend_api_key}"},
            json={"from": settings.email_from, "to": [email.to], "subject": email.subject,
                  "text": email.text, "html": email.html},
            timeout=TIMEOUT_S,
        )
    except httpx.HTTPError as exc:
        log.error("Email send failed (network): %s", exc)
        return False
    if resp.status_code >= 400:
        # Resend's error body explains e.g. an unverified sending domain; never log the API key.
        log.error("Email send failed: HTTP %s %s", resp.status_code, resp.text[:300])
        return False
    return True


def _gmail_access_token(settings: Settings) -> str | None:
    """Trades the long-lived refresh token for an access token, cached until near expiry."""
    with _gmail_token_lock:
        cached = _gmail_token_cache.get("token")
        if cached and time.monotonic() < float(_gmail_token_cache["expires_at"]):
            return str(cached)
        try:
            resp = httpx.post(GOOGLE_TOKEN_URL, data={
                "client_id": settings.gmail_client_id,
                "client_secret": settings.gmail_client_secret,
                "refresh_token": settings.gmail_refresh_token,
                "grant_type": "refresh_token",
            }, timeout=TIMEOUT_S)
        except httpx.HTTPError as exc:
            log.error("Gmail token refresh failed (network): %s", exc)
            return None
        if resp.status_code >= 400:
            # e.g. invalid_grant: the refresh token was revoked or expired; rerun scripts/gmail_token.py.
            log.error("Gmail token refresh failed: HTTP %s %s", resp.status_code, resp.text[:300])
            return None
        try:
            body = resp.json()
            token = str(body["access_token"])
            lifetime_s = int(body.get("expires_in", 3600))
        except (ValueError, KeyError, TypeError) as exc:
            log.error("Gmail token refresh failed: unexpected response (%s)", type(exc).__name__)
            return None
        _gmail_token_cache.update(token=token,
                                  expires_at=time.monotonic() + lifetime_s - TOKEN_EXPIRY_MARGIN_S)
        return token


def _mime(settings: Settings, email: Email) -> str:
    msg = EmailMessage()
    msg["From"] = settings.email_from
    msg["To"] = email.to
    msg["Subject"] = email.subject
    msg.set_content(email.text)
    msg.add_alternative(email.html, subtype="html")
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")


def _send_gmail(settings: Settings, email: Email) -> bool:
    try:
        raw = _mime(settings, email)
    except ValueError as exc:
        # e.g. a newline in EMAIL_FROM: EmailMessage refuses header injection.
        log.error("Email not sent: invalid message headers (%s)", exc)
        return False
    token = _gmail_access_token(settings)
    if token is None:
        return False
    try:
        resp = httpx.post(GMAIL_SEND_URL, headers={"Authorization": f"Bearer {token}"},
                          json={"raw": raw}, timeout=TIMEOUT_S)
    except httpx.HTTPError as exc:
        log.error("Email send failed (network): %s", exc)
        return False
    if resp.status_code >= 400:
        if resp.status_code == 401:
            _gmail_token_cache.clear()   # stale token: fetch a fresh one next time
        log.error("Email send failed: HTTP %s %s", resp.status_code, resp.text[:300])
        return False
    return True
