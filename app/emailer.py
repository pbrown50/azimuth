"""Transactional email: verification and password-reset links.

Backends: "resend" (production, RESEND_API_KEY set) or "console" (development:
the link is logged so you can click it from the server output).
"""
from __future__ import annotations

import html
import logging
from dataclasses import dataclass

import httpx

from .config import Settings

log = logging.getLogger("azimuth.email")
RESEND_URL = "https://api.resend.com/emails"
TIMEOUT_S = 10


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
    if settings.email_backend == "console":
        log.warning("[console email] to=%s subject=%s\n%s", email.to, email.subject, email.text)
        return True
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
