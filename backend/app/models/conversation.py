"""一个群的关联执行游标，以及不可覆盖的人工纠正记录。Run 保存模型输入与输出。"""
from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, ForeignKey, String, Text, UniqueConstraint, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ConversationState(Base):
    __tablename__ = "conversation_states"
    __table_args__ = {"schema": "app"}
    scope: Mapped[str] = mapped_column(String(240), primary_key=True)
    chat_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    active_run_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("app.runs.id"))
    published_run_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("app.runs.id"))
    attempted_hash: Mapped[str | None] = mapped_column(String(64))
    error_code: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ConversationObservation(Base):
    __tablename__ = "conversation_observations"
    __table_args__ = {"schema": "app"}
    scope: Mapped[str] = mapped_column(String(240), primary_key=True)
    chat_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    message_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    observation: Mapped[str] = mapped_column(String(200))


class AssociationFeedback(Base):
    __tablename__ = "association_feedback"
    __table_args__ = (UniqueConstraint("scope", "chat_id", "message_id", "revision", name="association_feedback_revision_unique"), {"schema": "app"})
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(240))
    chat_id: Mapped[str] = mapped_column(String(200))
    message_id: Mapped[str] = mapped_column(String(200))
    revision: Mapped[int] = mapped_column(BigInteger)
    source_hash: Mapped[str] = mapped_column(String(64))
    run_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("app.runs.id"))
    decision: Mapped[dict] = mapped_column(JSONB)
    reason: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(80), default="local_operator")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
