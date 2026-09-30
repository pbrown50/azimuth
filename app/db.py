"""Database models and session handling (SQLAlchemy 2.0).

SQLite locally, Postgres (Neon) in production — same code, chosen by
DATABASE_URL. Tables are created at startup; add Alembic once the schema
needs to change on a live database.
"""
from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

from fastapi import Request
from sqlalchemy import BigInteger, Boolean, ForeignKey, String, Text, create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


def now_ms() -> int:
    return int(time.time() * 1000)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)   # stored lowercase
    display_name: Mapped[str] = mapped_column(String(40))
    pw_hash: Mapped[str] = mapped_column(String(255))
    email_verified_at: Mapped[int | None] = mapped_column(BigInteger, default=None)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class AuthToken(Base):
    """Single-use emailed tokens (email verification, password reset). Only the hash is stored."""
    __tablename__ = "auth_tokens"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    purpose: Mapped[str] = mapped_column(String(16))
    expires_at: Mapped[int] = mapped_column(BigInteger)


class LoginSession(Base):
    """Server-side login sessions; the cookie holds the raw token, the DB holds its hash."""
    __tablename__ = "sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[int] = mapped_column(BigInteger)


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(80))
    label: Mapped[str] = mapped_column(String(16), default="unrestricted")
    workspace: Mapped[str] = mapped_column(String(16), default="personal")
    starred: Mapped[bool] = mapped_column(Boolean, default=False)
    messages: Mapped[str] = mapped_column(Text, default="[]")   # JSON list
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms, index=True)


def make_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        path = url.removeprefix("sqlite:///")
        if path and path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(url, connect_args={"check_same_thread": False})
    else:
        # pool_pre_ping: Neon closes idle connections; reconnect transparently.
        engine = create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5)
    Base.metadata.create_all(engine)
    return engine


def make_sessionmaker(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


def get_db(request: Request) -> Iterator[Session]:
    """FastAPI dependency: one DB session per request."""
    with request.app.state.sessionmaker() as db:
        yield db
