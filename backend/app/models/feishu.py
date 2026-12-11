from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Index, String, Text, func, literal
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class FeishuMessage(Base):
    __tablename__ = "feishu_messages"
    __table_args__ = (
        Index("feishu_messages_chat_time_idx", "app_id", "chat_id", "create_time_ms"),
        {"schema": "app"},
    )

    app_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    message_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    tenant_key: Mapped[str] = mapped_column(String(100))
    chat_id: Mapped[str] = mapped_column(String(200))
    sender_id: Mapped[str] = mapped_column(String(200))
    sender_type: Mapped[str] = mapped_column(String(40))
    message_type: Mapped[str] = mapped_column(String(40))
    parent_id: Mapped[str | None] = mapped_column(String(200))
    root_id: Mapped[str | None] = mapped_column(String(200))
    text: Mapped[str | None] = mapped_column(Text)
    content: Mapped[dict] = mapped_column(JSONB)
    mentions: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    deleted: Mapped[bool] = mapped_column(Boolean, server_default=literal(False))
    create_time_ms: Mapped[int] = mapped_column(BigInteger)
    update_time_ms: Mapped[int] = mapped_column(BigInteger)
    last_observation_id: Mapped[str] = mapped_column(String(200))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class FeishuReceipt(Base):
    """Authorized message observations retained for provenance and replay."""

    __tablename__ = "feishu_receipts"
    __table_args__ = {"schema": "app"}

    app_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    observation_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    chat_id: Mapped[str] = mapped_column(String(200))
    message_id: Mapped[str] = mapped_column(String(200))
    payload_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSONB)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class FeishuConnection(Base):
    __tablename__ = "feishu_connections"
    __table_args__ = {"schema": "app"}

    app_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    sync_state: Mapped[str] = mapped_column(
        String(40), server_default=literal("not_started")
    )
    process_heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    state_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_saved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_count: Mapped[int] = mapped_column(BigInteger, server_default=literal(0))
    duplicate_count: Mapped[int] = mapped_column(BigInteger, server_default=literal(0))
    rejected_count: Mapped[int] = mapped_column(BigInteger, server_default=literal(0))


class FeishuSyncCursor(Base):
    __tablename__ = "feishu_sync_cursors"
    __table_args__ = {"schema": "app"}
    app_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    chat_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    completed_through: Mapped[int] = mapped_column(BigInteger)
    last_success_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
