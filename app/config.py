"""Runtime settings, read once from environment variables.

Local development needs none of them: it uses SQLite, prints emails to the
console, and allows any email domain. See render.yaml for production values.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_SQLITE = Path(__file__).resolve().parent.parent / "data" / "azimuth.db"
DEFAULT_GENAI_MIL_URL = "https://api.genai.mil/v1"
DEFAULT_GENAI_MIL_MODEL = "gemini-2.5-flash"
GENAI_MIL_DOMAIN = "genai.mil"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434/v1"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
# Data labels a hosted deploy may process, least to most sensitive (mirrors policy.ORDER).
HOSTED_LABELS = ("unrestricted", "official", "pii", "cui")
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-5-5"   # $2/$10 per MTok; half of Opus 5.5
ANTHROPIC_EFFORTS = ("low", "medium", "high", "xhigh", "max")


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


def _genai_mil_url(raw: str | None, allow_other_host: bool) -> str:
    """The bearer key goes to this URL, so it must be HTTPS on genai.mil (unless overridden)."""
    url = (raw or DEFAULT_GENAI_MIL_URL).strip()
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "https" or not host or parts.username or parts.password:
        raise ValueError("GENAI_MIL_BASE_URL must be an https:// URL with no username or password.")
    if not allow_other_host and host != GENAI_MIL_DOMAIN and not host.endswith("." + GENAI_MIL_DOMAIN):
        raise ValueError(f"GENAI_MIL_BASE_URL host '{host}' is not on {GENAI_MIL_DOMAIN}; "
                         "set GENAI_MIL_ALLOW_OTHER_HOST=true if that is intended.")
    return url


def _ollama_url(raw: str | None) -> str:
    """Prompts go to this URL: HTTPS anywhere, or plain HTTP only to this machine."""
    url = (raw or DEFAULT_OLLAMA_URL).strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise ValueError("OLLAMA_BASE_URL must be an http(s):// URL with no username or password.")
    if parts.scheme == "http" and parts.hostname not in LOOPBACK_HOSTS:
        raise ValueError("OLLAMA_BASE_URL may use plain http:// only for this machine (127.0.0.1); "
                         "use https:// for a remote Ollama server.")
    return url


def _anthropic_effort(raw: str | None) -> str:
    effort = (raw or "low").strip().lower()
    if effort not in ANTHROPIC_EFFORTS:
        raise ValueError(f"ANTHROPIC_EFFORT must be one of {', '.join(ANTHROPIC_EFFORTS)}.")
    return effort


def _hosted_max_label(raw: str | None) -> str:
    label = (raw or "unrestricted").strip().lower()
    if label not in HOSTED_LABELS:
        raise ValueError(f"HOSTED_MAX_LABEL must be one of {', '.join(HOSTED_LABELS)}.")
    return label


@dataclass(frozen=True)
class Settings:
    database_url: str
    app_url: str                     # public base URL used in emailed links
    cookie_secure: bool
    allowed_email_domains: tuple[str, ...] = field(default_factory=tuple)   # empty = any domain
    resend_api_key: str | None = field(default=None, repr=False)
    email_from: str = "Azimuth <onboarding@resend.dev>"
    # Header a trusted edge proxy overwrites with the real client IP (e.g. Cloudflare's
    # CF-Connecting-IP on Render). Unset locally: use the socket peer address.
    client_ip_header: str | None = None
    # Gmail API over HTTPS (Render's free plan blocks SMTP ports). Create the refresh
    # token once with scripts/gmail_token.py; all three must be set to use Gmail.
    gmail_client_id: str | None = None
    gmail_client_secret: str | None = field(default=None, repr=False)
    gmail_refresh_token: str | None = field(default=None, repr=False)
    # GenAI.mil (OpenAI-compatible). Live only when a key is set; on a hosted deploy it
    # also needs GENAI_MIL_ALLOW_HOSTED=true, because the commercial host (Render/Neon)
    # isn't accredited for the data GenAI.mil is approved to handle.
    genai_mil_api_key: str | None = field(default=None, repr=False)
    genai_mil_base_url: str = DEFAULT_GENAI_MIL_URL
    genai_mil_model: str = DEFAULT_GENAI_MIL_MODEL
    hosted: bool = False
    genai_mil_allow_hosted: bool = False
    # Most sensitive label a hosted deploy will process at all. Render and Neon aren't
    # accredited for Official/PII/CUI, so by default the public site refuses those chats
    # before any model sees them. Local runs ignore this.
    hosted_max_label: str = "unrestricted"
    # Ollama (local models, OpenAI-compatible). Live when OLLAMA_MODEL is set. The policy
    # gate only routes Unrestricted chats to it: a laptop Ollama isn't an accredited system.
    ollama_model: str | None = None
    ollama_base_url: str = DEFAULT_OLLAMA_URL

    @property
    def ollama_enabled(self) -> bool:
        return bool(self.ollama_model)

    # Anthropic (Claude). Live when ANTHROPIC_API_KEY is set. The policy gate only routes
    # Unrestricted chats to it; code questions prefer it when other providers are also live.
    anthropic_api_key: str | None = field(default=None, repr=False)
    anthropic_model: str = DEFAULT_ANTHROPIC_MODEL
    anthropic_effort: str = "low"      # chat rarely needs more; low is faster and cheaper

    @property
    def anthropic_enabled(self) -> bool:
        return bool(self.anthropic_api_key)

    @property
    def genai_mil_enabled(self) -> bool:
        return bool(self.genai_mil_api_key) and (not self.hosted or self.genai_mil_allow_hosted)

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
        genai_mil_api_key=env.get("STARK_API_KEY") or None,
        genai_mil_base_url=_genai_mil_url(env.get("GENAI_MIL_BASE_URL"),
                                          env.get("GENAI_MIL_ALLOW_OTHER_HOST", "").lower() == "true"),
        genai_mil_model=env.get("GENAI_MIL_MODEL") or DEFAULT_GENAI_MIL_MODEL,
        # Render sets RENDER=true; set AZIMUTH_HOSTED=true on any other host.
        hosted=bool(env.get("RENDER")) or env.get("AZIMUTH_HOSTED", "").lower() == "true",
        genai_mil_allow_hosted=env.get("GENAI_MIL_ALLOW_HOSTED", "false").lower() == "true",
        hosted_max_label=_hosted_max_label(env.get("HOSTED_MAX_LABEL")),
        ollama_model=env.get("OLLAMA_MODEL") or None,
        ollama_base_url=_ollama_url(env.get("OLLAMA_BASE_URL")),
        anthropic_api_key=env.get("ANTHROPIC_API_KEY") or None,
        anthropic_model=env.get("ANTHROPIC_MODEL") or DEFAULT_ANTHROPIC_MODEL,
        anthropic_effort=_anthropic_effort(env.get("ANTHROPIC_EFFORT")),
    )
