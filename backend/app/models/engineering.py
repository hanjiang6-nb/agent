"""Versioned engineering skills, knowledge and attributable execution reviews."""

from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import (
    DateTime,
    Integer,
    String,
    Text,
    Uuid,
    UniqueConstraint,
    ForeignKey,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class EngineeringSkill(Base):
    __tablename__ = "engineering_skills"
    __table_args__ = (UniqueConstraint("scope", "slug"), {"schema": "app"})
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    scope: Mapped[str] = mapped_column(String(240))
    slug: Mapped[str] = mapped_column(String(80))
    revision: Mapped[int] = mapped_column(Integer)
    published_version: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class EngineeringSkillVersion(Base):
    __tablename__ = "engineering_skill_versions"
    __table_args__ = {"schema": "app"}
    skill_id: Mapped[UUID] = mapped_column(
        ForeignKey("app.engineering_skills.id"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(500))
    prompt: Mapped[str] = mapped_column(Text)
    sections: Mapped[list] = mapped_column(JSONB)
    digest: Mapped[str] = mapped_column(String(64))
    author: Mapped[str] = mapped_column(String(250))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class EngineeringDocument(Base):
    __tablename__ = "engineering_documents"
    __table_args__ = {"schema": "app"}
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    scope: Mapped[str] = mapped_column(String(240))
    chat_id: Mapped[str] = mapped_column(String(200))
    revision: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(20), default="active")


class EngineeringDocumentVersion(Base):
    __tablename__ = "engineering_document_versions"
    __table_args__ = {"schema": "app"}
    document_id: Mapped[UUID] = mapped_column(
        ForeignKey("app.engineering_documents.id"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    content: Mapped[str] = mapped_column(Text)
    digest: Mapped[str] = mapped_column(String(64))
    author: Mapped[str] = mapped_column(String(250))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class EngineeringExecution(Base):
    __tablename__ = "engineering_executions"
    __table_args__ = (
        UniqueConstraint("scope", "actor", "request_id"),
        {"schema": "app"},
    )
    run_id: Mapped[UUID] = mapped_column(ForeignKey("app.runs.id"), primary_key=True)
    scope: Mapped[str] = mapped_column(String(240))
    actor: Mapped[str] = mapped_column(String(250))
    request_id: Mapped[UUID] = mapped_column(Uuid)
    request_hash: Mapped[str] = mapped_column(String(64))
    skill_id: Mapped[UUID] = mapped_column(ForeignKey("app.engineering_skills.id"))
    skill_version: Mapped[int] = mapped_column(Integer)
    chat_id: Mapped[str] = mapped_column(String(200))
    review_revision: Mapped[int] = mapped_column(Integer, default=0)
    verdict: Mapped[str | None] = mapped_column(String(20))
    feedback: Mapped[str | None] = mapped_column(Text)
    retry_of: Mapped[UUID | None] = mapped_column(
        ForeignKey("app.engineering_executions.run_id")
    )


class EngineeringReviewEvent(Base):
    __tablename__ = "engineering_review_events"
    __table_args__ = (UniqueConstraint("run_id", "revision"), {"schema": "app"})
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(
        ForeignKey("app.engineering_executions.run_id")
    )
    revision: Mapped[int] = mapped_column(Integer)
    verdict: Mapped[str] = mapped_column(String(20))
    feedback: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(250))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
