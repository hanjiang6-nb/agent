"""调查是业务生命周期；Run 是一次执行；Evidence 是该次执行可使用的固定事实。"""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Integer, String, UniqueConstraint, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Investigation(Base):
    __tablename__ = "investigations"
    __table_args__ = (UniqueConstraint("scope", "task_record_id", name="investigation_task_unique"),
        CheckConstraint("status IN ('investigating','waiting_evidence','needs_review','monitoring','needs_attention','source_unavailable')", name="investigation_status_valid"),
        {"schema": "app"})
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    scope: Mapped[str] = mapped_column(String(240), index=True)
    task_record_id: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(30), default="waiting_evidence")
    evidence_version: Mapped[int] = mapped_column(Integer, default=0)
    published_version: Mapped[int] = mapped_column(Integer, default=0)
    evidence_hash: Mapped[str | None] = mapped_column(String(64))
    active_run_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("app.runs.id"))
    published_run_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("app.runs.id"))
    error_code: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InvestigationEvidence(Base):
    __tablename__ = "investigation_evidence"
    __table_args__ = {"schema": "app"}
    investigation_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("app.investigations.id"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    context: Mapped[dict] = mapped_column(JSONB)
    delta: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class InvestigationEvent(Base):
    __tablename__ = "investigation_events"
    __table_args__ = {"schema": "app"}
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    investigation_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("app.investigations.id"), index=True)
    evidence_version: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(40))
    detail: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
