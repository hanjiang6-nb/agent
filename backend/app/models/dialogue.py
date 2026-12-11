"""业务会话版本与问答会话；项目记忆共享，个人问答按身份隔离。"""

from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import (
    BigInteger,
    DateTime,
    Integer,
    String,
    Text,
    Uuid,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class BusinessDialogue(Base):
    __tablename__ = "business_dialogues"
    __table_args__ = {"schema": "app"}
    scope: Mapped[str] = mapped_column(String(240), primary_key=True)
    chat_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    run_id: Mapped[UUID | None] = mapped_column(Uuid)
    source_hash: Mapped[str] = mapped_column(String(64), default="")
    data: Mapped[dict] = mapped_column(JSONB, default=dict)
    enabled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    nudge_enabled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class DialogueVersion(Base):
    __tablename__ = "dialogue_versions"
    __table_args__ = {"schema": "app"}
    scope: Mapped[str] = mapped_column(String(240), primary_key=True)
    chat_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    source_hash: Mapped[str] = mapped_column(String(64))
    data: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class QuestionSession(Base):
    __tablename__ = "question_sessions"
    __table_args__ = {"schema": "app"}
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    scope: Mapped[str] = mapped_column(String(240))
    chat_id: Mapped[str] = mapped_column(String(200))
    actor: Mapped[str] = mapped_column(String(250))
    channel: Mapped[str] = mapped_column(String(20))
    delivery_chat_id: Mapped[str | None] = mapped_column(String(200))
    alert_id: Mapped[str | None] = mapped_column(String(240))
    alert_evidence_version: Mapped[int | None] = mapped_column(BigInteger)
    revision: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class QuestionTurn(Base):
    __tablename__ = "question_turns"
    __table_args__ = (UniqueConstraint("session_id", "sequence"), {"schema": "app"})
    session_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    request_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    sequence: Mapped[int] = mapped_column(Integer)
    question: Mapped[str] = mapped_column(Text)
    run_id: Mapped[UUID] = mapped_column(Uuid, unique=True)
    source_message_id: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
