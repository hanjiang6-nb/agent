"""双向同步的持久化发送意图与表格事件消费游标。"""

from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import BigInteger, DateTime, Integer, String, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class SyncOperation(Base):
    __tablename__ = "sync_operations"
    __table_args__ = {"schema": "app"}
    key: Mapped[str] = mapped_column(String(160), primary_key=True)
    scope: Mapped[str] = mapped_column(String(240), index=True)
    chat_id: Mapped[str] = mapped_column(String(200))
    subject_id: Mapped[UUID | None] = mapped_column(Uuid)
    kind: Mapped[str] = mapped_column(String(30))
    state: Mapped[str] = mapped_column(String(40), default="ready")
    payload: Mapped[dict] = mapped_column(JSONB)
    before: Mapped[dict | None] = mapped_column(JSONB)
    client_token: Mapped[str] = mapped_column(String(36), default=lambda: str(uuid4()))
    record_id: Mapped[str | None] = mapped_column(String(100))
    message_id: Mapped[str | None] = mapped_column(String(200))
    observed_change_id: Mapped[int | None] = mapped_column(BigInteger)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error_code: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class SyncBridge(Base):
    __tablename__ = "sync_bridges"
    __table_args__ = {"schema": "app"}
    scope: Mapped[str] = mapped_column(String(240), primary_key=True)
    last_change_id: Mapped[int] = mapped_column(BigInteger)
