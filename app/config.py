"""Runtime settings, read once from environment variables.

Local development needs none of them: it uses SQLite, prints emails to the
console, and allows any email domain. See render.yaml for production values.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_SQLITE = Path(__file__).resolve().parent.parent / "data" / "azimuth.db"


def _database_url(raw: str | None) -> str:
    if not raw:
        return f"sqlite:///{DEFAULT_SQLITE.as_posix()}"
    # Neon/Heroku-style URLs name the scheme "postgres(ql)://"; SQLAlchemy needs the driver.
    for prefix in ("postgres://", "postgresql://"):
        if raw.startswith(prefix):
            return "postgresql+psycopg://" + raw[len(prefix):]
    return raw


def _domains(raw: str | None) -> tuple[str, ...]:
    return tuple(d.strip().lower().lstrip("@") for d in (raw or "").split(",") if d.strip())


@dataclass(frozen=True)
class Settings:
    database_url: str
    app_url: str                     # public base URL used in emailed links
    cookie_secure: bool
    allowed_email_domains: tuple[str, ...] = field(default_factory=tuple)   # empty = any domain
    resend_api_key: str | None = None
    email_from: str = "Azimuth <onboarding@resend.dev>"
    # Header a trusted edge proxy overwrites with the real client IP (e.g. Cloudflare's
    # CF-Connecting-IP on Render). Unset locally: use the socket peer address.
    client_ip_header: str | None = None
    # Gmail API over HTTPS (Render's free plan blocks SMTP ports). Create the refresh
    # token once with scripts/gmail_token.py; all three must be set to use Gmail.
    gmail_client_id: str | None = None
    gmail_client_secret: str | None = None
    gmail_refresh_token: str | None = None

    @property
    def email_backend(self) -> str:
        if self.gmail_client_id and self.gmail_client_secret and self.gmail_refresh_token:
            return "gmail"
        return "resend" if self.resend_api_key else "console"


def load_settings() -> Settings:
    env = os.environ
    return Settings(
        database_url=_database_url(env.get("DATABASE_URL")),
        app_url=env.get("APP_URL", "http://localhost:8000").rstrip("/"),
        cookie_secure=env.get("COOKIE_SECURE", "false").lower() == "true",
        allowed_email_domains=_domains(env.get("ALLOWED_EMAIL_DOMAINS")),
        resend_api_key=env.get("RESEND_API_KEY") or None,
        email_from=env.get("EMAIL_FROM", "Azimuth <onboarding@resend.dev>"),
        client_ip_header=env.get("CLIENT_IP_HEADER") or None,
        gmail_client_id=env.get("GMAIL_CLIENT_ID") or None,
        gmail_client_secret=env.get("GMAIL_CLIENT_SECRET") or None,
        gmail_refresh_token=env.get("GMAIL_REFRESH_TOKEN") or None,
    )
