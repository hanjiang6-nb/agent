"""话题与口头任务独立于外部表格；每次理解保留不可变版本。"""

from datetime import datetime
from uuid import UUID
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class ConversationTopic(Base):
    __tablename__ = "conversation_topics"
    __table_args__ = {"schema": "app"}
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    scope: Mapped[str] = mapped_column(String(240), index=True)
    chat_id: Mapped[str] = mapped_column(String(200))
    version: Mapped[int] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean)
    current_run_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("app.runs.id"))
    content_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class TopicVersion(Base):
    __tablename__ = "conversation_topic_versions"
    __table_args__ = {"schema": "app"}
    topic_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("app.conversation_topics.id"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("app.runs.id"))
    payload: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class OralTask(Base):
    __tablename__ = "oral_tasks"
    __table_args__ = {"schema": "app"}
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    topic_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("app.conversation_topics.id"), unique=True
    )
    scope: Mapped[str] = mapped_column(String(240), index=True)
    chat_id: Mapped[str] = mapped_column(String(200))
    active: Mapped[bool] = mapped_column(Boolean)
    version: Mapped[int] = mapped_column(Integer)
    fields: Mapped[dict] = mapped_column(JSONB)
    first_run_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("app.runs.id"))
    current_run_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("app.runs.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    remote_record_id: Mapped[str | None] = mapped_column(String(100))
    base_fields: Mapped[dict] = mapped_column(JSONB, default=dict)
    desired_fields: Mapped[dict] = mapped_column(JSONB, default=dict)
    applied_chat_fields: Mapped[dict] = mapped_column(JSONB, default=dict)
    chat_source_hash: Mapped[str | None] = mapped_column(String(64))
    applied_chat_hash: Mapped[str | None] = mapped_column(String(64))
    sync_state: Mapped[str] = mapped_column(String(40), default="pending")
    conflicts: Mapped[dict] = mapped_column(JSONB, default=dict)
    pending_key: Mapped[str | None] = mapped_column(String(160))
