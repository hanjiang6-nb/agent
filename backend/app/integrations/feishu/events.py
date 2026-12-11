"""Normalize actual Feishu history API items; no generated message content."""

import hashlib
import json

from pydantic import BaseModel, Field, ValidationError

from app.integrations.feishu.settings import FeishuSettings
from app.repositories.feishu import persist_message, record_rejection
from app.db.session import SessionLocal


class Sender(BaseModel):
    id: str = Field(default="", max_length=200)
    sender_type: str = Field(default="unknown", max_length=40)
    tenant_key: str = Field(default="", max_length=100)


class Body(BaseModel):
    content: str = Field(max_length=1_000_000)


class Mention(BaseModel):
    key: str = Field(min_length=1, max_length=200)
    id: str = Field(min_length=1, max_length=200)
    id_type: str = Field(default="open_id", max_length=40)
    name: str = Field(min_length=1, max_length=200)


class HistoryMessage(BaseModel):
    message_id: str = Field(min_length=1, max_length=200)
    chat_id: str = Field(min_length=1, max_length=200)
    msg_type: str = Field(min_length=1, max_length=40)
    create_time: int = Field(ge=0, le=253402300799999)
    update_time: int = Field(ge=0, le=253402300799999)
    deleted: bool = False
    parent_id: str | None = Field(default=None, max_length=200)
    root_id: str | None = Field(default=None, max_length=200)
    sender: Sender = Field(default_factory=Sender)
    body: Body | None = None
    mentions: list[Mention] = Field(default_factory=list, max_length=100)


def ingest_message(
    item: dict,
    settings: FeishuSettings,
    *,
    requested_chat_id: str,
    session_factory=None,
) -> str:
    """Only authenticated API responses enter here. There is no public ingest API."""
    private = requested_chat_id not in settings.allowed_chat_ids
    if private:
        from app.services.private_chats import private_ingest_allowed

        with (session_factory or SessionLocal)() as session:
            allowed = private_ingest_allowed(session, settings, requested_chat_id)
    else:
        allowed = True
    if not allowed:
        record_rejection(settings.app_id, session_factory=session_factory)
        return "rejected_source"
    try:
        message = HistoryMessage.model_validate(item)
        if private:
            with (session_factory or SessionLocal)() as session:
                if not private_ingest_allowed(
                    session,
                    settings,
                    requested_chat_id,
                    message.sender.id,
                    message.sender.sender_type,
                ):
                    record_rejection(settings.app_id, session_factory=session_factory)
                    return "rejected_source"
        if message.chat_id != requested_chat_id:
            record_rejection(settings.app_id, session_factory=session_factory)
            return "rejected_source"
        if not message.deleted and message.body is None:
            raise ValueError("message body missing")
        content = {} if message.deleted else json.loads(message.body.content)
        if not isinstance(content, dict):
            raise ValueError("content must be an object")
        text = content.get("text") if message.msg_type == "text" else None
        if text is not None and not isinstance(text, str):
            raise ValueError("text must be a string")
    except (ValidationError, ValueError, TypeError):
        record_rejection(settings.app_id, session_factory=session_factory)
        raise ValueError("invalid history message; sync cursor not advanced") from None
    payload = dict(
        source="history_api",
        app_id=settings.app_id,
        message_id=message.message_id,
        chat_id=message.chat_id,
        tenant_key=message.sender.tenant_key,
        sender_id=message.sender.id,
        sender_type=message.sender.sender_type,
        message_type=message.msg_type,
        create_time_ms=message.create_time,
        update_time_ms=max(message.create_time, message.update_time),
        deleted=message.deleted,
        content=content,
        mentions=[] if message.deleted else [m.model_dump() for m in message.mentions],
        parent_id=message.parent_id or None,
        root_id=message.root_id or None,
    )
    # Deterministic observation ID; this is NOT a Feishu event ID.
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    return persist_message(payload, digest, text, session_factory=session_factory)
