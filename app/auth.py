"""Accounts: email sign-up with verification, login sessions, password reset.

Security notes:
  - Session = random token in an HttpOnly, SameSite=Lax cookie; DB stores its SHA-256.
  - Emailed links are single-use, hashed at rest, and expire (verify 24h, reset 1h).
  - Verification/reset links open a page that POSTs the token, so email link
    scanners (e.g. Outlook Safe Links) prefetching the URL can't consume it.
  - Responses never reveal whether an email has an account.
  - Per-IP and per-email rate limits on every endpoint that sends mail or checks a password.
"""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import emailer
from .config import Settings
from .db import AuthToken, LoginSession, User, get_db, now_ms
from .security import DUMMY_HASH, RateLimiter, hash_password, hash_token, new_token, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])

SESSION_COOKIE = "azimuth_session"
SESSION_TTL_MS = 7 * 24 * 60 * 60 * 1000
VERIFY_TTL_MS = 24 * 60 * 60 * 1000
RESET_TTL_MS = 60 * 60 * 1000
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MINUTE = 60
SENT_VERIFY = {"message": "Check your email for a confirmation link."}
SENT_RESET = {"message": "If an account exists for that email, we sent a password reset link."}


# ---------- schemas ----------

class _In(BaseModel):
    model_config = ConfigDict(populate_by_name=True, str_max_length=254)


class SignupIn(_In):
    email: str
    display_name: str = Field("", alias="displayName", max_length=40)
    password: str = Field(min_length=8, max_length=128)


class LoginIn(_In):
    email: str
    password: str = Field(max_length=128)


class EmailIn(_In):
    email: str


class TokenIn(_In):
    token: str = Field(min_length=10, max_length=200)


class ResetIn(TokenIn):
    password: str = Field(min_length=8, max_length=128)


class UserOut(BaseModel):
    email: str
    displayName: str


def user_out(user: User) -> UserOut:
    return UserOut(email=user.email, displayName=user.display_name)


# ---------- helpers ----------

def api_error(code: int, message: str, reason: str | None = None) -> HTTPException:
    return HTTPException(code, detail={"message": message, "code": reason})


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def throttle(request: Request, key: str, limit: int, window_s: float) -> None:
    limiter: RateLimiter = request.app.state.limiter
    if not limiter.allow(key, limit, window_s):
        raise api_error(status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts. Try again in a few minutes.")


def client_ip(request: Request) -> str:
    """Client IP for rate limiting.

    Never trusts a client-controlled X-Forwarded-For chain wholesale: behind Render
    we read the header Cloudflare overwrites (CLIENT_IP_HEADER), falling back to the
    first X-Forwarded-For entry, which Render documents as the real client.
    """
    header = get_settings(request).client_ip_header
    if header:
        value = request.headers.get(header) or request.headers.get("x-forwarded-for", "").split(",")[0]
        if value.strip():
            return value.strip()
    return request.client.host if request.client else "unknown"


def normalize_email(raw: str) -> str:
    email = raw.strip().lower()
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise api_error(422, "Enter a valid email address.")
    return email


def check_domain(settings: Settings, email: str) -> None:
    allowed = settings.allowed_email_domains
    domain = email.rsplit("@", 1)[1]
    if allowed and not any(domain == d or domain.endswith("." + d) for d in allowed):
        names = ", ".join(f"@{d}" for d in allowed)
        raise api_error(422, f"Sign-up is limited to {names} email addresses.", "domain")


def find_user(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == email))


def issue_token(db: Session, user: User, purpose: str, ttl_ms: int) -> str:
    db.execute(delete(AuthToken).where(AuthToken.user_id == user.id, AuthToken.purpose == purpose))
    raw, digest = new_token()
    db.add(AuthToken(token_hash=digest, user_id=user.id, purpose=purpose, expires_at=now_ms() + ttl_ms))
    return raw


def consume_token(db: Session, raw: str, purpose: str) -> User | None:
    row = db.get(AuthToken, hash_token(raw))
    if not row or row.purpose != purpose:
        return None
    db.delete(row)   # single use, even if expired
    if row.expires_at <= now_ms():
        db.commit()
        return None
    return db.get(User, row.user_id)


def start_session(db: Session, response: Response, settings: Settings, user: User) -> None:
    raw, digest = new_token()
    db.add(LoginSession(token_hash=digest, user_id=user.id, expires_at=now_ms() + SESSION_TTL_MS))
    response.set_cookie(SESSION_COOKIE, raw, max_age=SESSION_TTL_MS // 1000, httponly=True,
                        secure=settings.cookie_secure, samesite="lax", path="/")


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    """Dependency: the signed-in, verified user, or 401."""
    raw = request.cookies.get(SESSION_COOKIE)
    row = db.get(LoginSession, hash_token(raw)) if raw else None
    user = db.get(User, row.user_id) if row and row.expires_at > now_ms() else None
    if not user or not user.email_verified_at:
        raise api_error(status.HTTP_401_UNAUTHORIZED, "Please log in.", "unauthenticated")
    return user


def send_verification(request: Request, user: User, raw_token: str) -> None:
    settings = get_settings(request)
    # Token in the #fragment: browsers never send it to the server, so it can't
    # land in access logs, proxies, or Referer headers.
    link = f"{settings.app_url}/verify#token={raw_token}"
    emailer.send(settings, emailer.verification_email(user.email, user.display_name, link))


# ---------- routes ----------

@router.post("/signup", status_code=202)
def signup(body: SignupIn, request: Request, db: Session = Depends(get_db)) -> dict:
    throttle(request, f"signup:ip:{client_ip(request)}", 10, 60 * MINUTE)
    settings = get_settings(request)
    email = normalize_email(body.email)
    check_domain(settings, email)
    throttle(request, f"mail:{email}", 3, 15 * MINUTE)
    name = body.display_name.strip() or email.split("@")[0][:40]

    user = find_user(db, email)
    if user and user.email_verified_at:
        return SENT_VERIFY   # already registered; same response so emails can't be probed
    try:
        if user:   # unverified: whoever controls the inbox decides the password
            user.pw_hash, user.display_name = hash_password(body.password), name
        else:
            user = User(email=email, display_name=name, pw_hash=hash_password(body.password))
            db.add(user)
            db.flush()
        raw = issue_token(db, user, "verify", VERIFY_TTL_MS)
        db.commit()
    except IntegrityError:   # concurrent sign-up for the same email
        db.rollback()
        return SENT_VERIFY
    send_verification(request, user, raw)
    return SENT_VERIFY


@router.post("/resend-verification", status_code=202)
def resend_verification(body: EmailIn, request: Request, db: Session = Depends(get_db)) -> dict:
    throttle(request, f"resend:ip:{client_ip(request)}", 10, 60 * MINUTE)
    email = normalize_email(body.email)
    throttle(request, f"mail:{email}", 3, 15 * MINUTE)
    user = find_user(db, email)
    if user and not user.email_verified_at:
        raw = issue_token(db, user, "verify", VERIFY_TTL_MS)
        db.commit()
        send_verification(request, user, raw)
    return SENT_VERIFY


@router.post("/verify")
def verify(body: TokenIn, request: Request, response: Response, db: Session = Depends(get_db)) -> UserOut:
    throttle(request, f"verify:ip:{client_ip(request)}", 30, 60 * MINUTE)
    user = consume_token(db, body.token, "verify")
    if not user:
        raise api_error(400, "This link is invalid or has expired. Log in to get a new one.", "bad_token")
    user.email_verified_at = user.email_verified_at or now_ms()
    start_session(db, response, get_settings(request), user)
    db.commit()
    return user_out(user)


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)) -> UserOut:
    throttle(request, f"login:ip:{client_ip(request)}", 20, 5 * MINUTE)
    email = body.email.strip().lower()
    throttle(request, f"login:{email}", 10, 15 * MINUTE)
    user = find_user(db, email) if EMAIL_RE.match(email) else None
    ok = verify_password(body.password, user.pw_hash if user else DUMMY_HASH)
    if not user or not ok:
        raise api_error(401, "Incorrect email or password.", "bad_credentials")
    if not user.email_verified_at:
        raise api_error(403, "Confirm your email before logging in.", "unverified")
    start_session(db, response, get_settings(request), user)
    db.commit()
    return user_out(user)


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, db: Session = Depends(get_db)) -> None:
    raw = request.cookies.get(SESSION_COOKIE)
    if raw:
        db.execute(delete(LoginSession).where(LoginSession.token_hash == hash_token(raw)))
        db.commit()
    response.delete_cookie(SESSION_COOKIE, path="/")


@router.get("/me")
def me(user: User = Depends(current_user)) -> UserOut:
    return user_out(user)


@router.post("/forgot-password", status_code=202)
def forgot_password(body: EmailIn, request: Request, db: Session = Depends(get_db)) -> dict:
    throttle(request, f"forgot:ip:{client_ip(request)}", 10, 60 * MINUTE)
    email = normalize_email(body.email)
    throttle(request, f"mail:{email}", 3, 15 * MINUTE)
    user = find_user(db, email)
    if user:
        raw = issue_token(db, user, "reset", RESET_TTL_MS)
        db.commit()
        settings = get_settings(request)
        link = f"{settings.app_url}/reset#token={raw}"   # fragment: never sent to the server
        emailer.send(settings, emailer.reset_email(user.email, user.display_name, link))
    return SENT_RESET


@router.post("/reset-password")
def reset_password(body: ResetIn, request: Request, response: Response,
                   db: Session = Depends(get_db)) -> UserOut:
    throttle(request, f"reset:ip:{client_ip(request)}", 20, 60 * MINUTE)
    user = consume_token(db, body.token, "reset")
    if not user:
        raise api_error(400, "This reset link is invalid or has expired. Request a new one.", "bad_token")
    user.pw_hash = hash_password(body.password)
    user.email_verified_at = user.email_verified_at or now_ms()   # the link proves inbox ownership
    db.execute(delete(LoginSession).where(LoginSession.user_id == user.id))   # sign out everywhere
    start_session(db, response, get_settings(request), user)
    db.commit()
    return user_out(user)
