"""Conversation storage API, scoped to the signed-in user.

PII / CUI conversations are never stored on this public deployment. The
check uses the policy gate's own server-side label for the conversation, not
just the label the client sends, so a modified client can't bypass it.
"""
from __future__ import annotations

import json
import re
from typing import Any, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from . import labels
from .auth import api_error, current_user
from .db import Conversation, User, get_db, now_ms
from .policy import _max

router = APIRouter(prefix="/api/conversations", tags=["conversations"])

MAX_TITLE = 80
MAX_CONVERSATION_BYTES = 2_000_000
StorableLabel = Literal["unrestricted", "official", "pii", "cui"]
Workspace = Literal["personal", "official"]


class Attachment(BaseModel):
    name: str = Field(max_length=255)
    size: int = Field(ge=0)
    text: str = Field(max_length=200_000)


class Message(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(max_length=64)
    role: Literal["user", "assistant"]
    content: str = Field(max_length=100_000)
    attachments: list[Attachment] = Field(default_factory=list, max_length=10)
    meta: dict[str, Any] = Field(default_factory=dict)
    feedback: Literal["up", "down"] | None = None
    createdAt: int = 0


class ConversationIn(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9-]{8,64}$")
    title: str = Field("", max_length=500)
    label: StorableLabel = "unrestricted"
    workspace: Workspace = "personal"
    messages: list[Message] = Field(default_factory=list, max_length=500)


class ConversationPatch(BaseModel):
    title: str | None = Field(None, max_length=500)
    starred: bool | None = None
    label: StorableLabel | None = None
    workspace: Workspace | None = None
    messages: list[Message] | None = Field(None, max_length=500)


def clean_title(raw: str) -> str:
    return re.sub(r"\s+", " ", raw).strip()[:MAX_TITLE] or "New chat"


def dump_messages(messages: list[Message]) -> str:
    text = json.dumps([m.model_dump() for m in messages], separators=(",", ":"))
    if len(text.encode()) > MAX_CONVERSATION_BYTES:
        raise api_error(413, "This conversation is too large to save.", "too_large")
    return text


def to_out(conv: Conversation, with_messages: bool = False) -> dict:
    out = {"id": conv.id, "title": conv.title, "label": conv.label, "workspace": conv.workspace,
           "starred": conv.starred, "createdAt": conv.created_at, "updatedAt": conv.updated_at}
    if with_messages:
        out["messages"] = json.loads(conv.messages)
    return out


def owned(db: Session, user: User, conv_id: str) -> Conversation:
    conv = db.get(Conversation, conv_id)
    if not conv or conv.user_id != user.id:   # another user's chat reads as missing
        raise api_error(404, "Chat not found.", "not_found")
    return conv


def require_storable(db: Session, user: User, conv_id: str, label: str,
                     existing: Conversation | None = None) -> str:
    """Returns the effective label, or deletes any stored copy and refuses (409)."""
    effective = _max(label, labels.get(user.id, conv_id))
    if effective in labels.NOT_STORED:
        if existing:
            db.delete(existing)
            db.commit()
        raise api_error(409, "Chats with PII or CUI aren't saved on this site.", "not_stored")
    return effective


@router.get("")
def list_conversations(user: User = Depends(current_user), db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(Conversation).where(Conversation.user_id == user.id)
                      .order_by(Conversation.updated_at.desc()))
    return [to_out(c) for c in rows]


@router.post("", status_code=201)
def create_conversation(body: ConversationIn, user: User = Depends(current_user),
                        db: Session = Depends(get_db)) -> dict:
    if db.get(Conversation, body.id):
        raise api_error(409, "A chat with that id already exists.", "exists")
    label = require_storable(db, user, body.id, body.label)
    conv = Conversation(id=body.id, user_id=user.id, title=clean_title(body.title), label=label,
                        workspace=body.workspace, messages=dump_messages(body.messages))
    db.add(conv)
    db.commit()
    return to_out(conv, with_messages=True)


@router.get("/{conv_id}")
def get_conversation(conv_id: str, user: User = Depends(current_user),
                     db: Session = Depends(get_db)) -> dict:
    return to_out(owned(db, user, conv_id), with_messages=True)


@router.patch("/{conv_id}")
def update_conversation(conv_id: str, body: ConversationPatch, user: User = Depends(current_user),
                        db: Session = Depends(get_db)) -> dict:
    conv = owned(db, user, conv_id)
    conv.label = require_storable(db, user, conv_id, _max(conv.label, body.label or conv.label), conv)
    if body.title is not None:
        conv.title = clean_title(body.title)
    if body.starred is not None:
        conv.starred = body.starred
    if body.workspace is not None:
        conv.workspace = body.workspace
    if body.messages is not None:
        conv.messages = dump_messages(body.messages)
    # Rename/star don't reorder the history list; content changes do.
    if any(v is not None for v in (body.label, body.workspace, body.messages)):
        conv.updated_at = now_ms()
    db.commit()
    return to_out(conv, with_messages=True)


@router.delete("/{conv_id}", status_code=204)
def delete_conversation(conv_id: str, user: User = Depends(current_user),
                        db: Session = Depends(get_db)) -> Response:
    db.delete(owned(db, user, conv_id))
    db.commit()
    return Response(status_code=204)


@router.delete("", status_code=204)
def delete_all(user: User = Depends(current_user), db: Session = Depends(get_db)) -> Response:
    db.execute(delete(Conversation).where(Conversation.user_id == user.id))
    db.commit()
    return Response(status_code=204)
