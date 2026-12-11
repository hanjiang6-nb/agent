"""不可覆盖的审核决定、持久化写回任务和追加式操作记录。"""
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class AnalysisReview(Base):
    __tablename__ = "analysis_reviews"
    __table_args__ = (CheckConstraint("decision IN ('confirmed', 'rejected')", name="review_decision_valid"),
        CheckConstraint("write_state IN ('not_required','pending','written','failed','blocked','needs_confirmation')", name="review_write_state_valid"),
        {"schema": "app"})
    run_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("app.project_analyses.run_id"), primary_key=True)
    decision: Mapped[str] = mapped_column(String(20))
    payload_hash: Mapped[str] = mapped_column(String(64))
    report_hash: Mapped[str] = mapped_column(String(64))
    feedback: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(60))
    selected_findings: Mapped[list] = mapped_column(JSONB)
    target: Mapped[str | None] = mapped_column(String(240))
    risk_key: Mapped[str | None] = mapped_column(String(100), unique=True)
    risk_fields: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    write_state: Mapped[str] = mapped_column(String(30), index=True)
    write_attempts: Mapped[int] = mapped_column(Integer, default=0)
    reconcile_only: Mapped[bool] = mapped_column(default=False)
    record_id: Mapped[str | None] = mapped_column(String(100))
    error_code: Mapped[str | None] = mapped_column(String(100))
    error_message: Mapped[str | None] = mapped_column(Text)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ReviewEvent(Base):
    __tablename__ = "review_events"
    __table_args__ = (UniqueConstraint("run_id", "request_id", name="review_event_request_unique"), {"schema": "app"})
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("app.analysis_reviews.run_id"), index=True)
    request_id: Mapped[UUID | None] = mapped_column(Uuid)
    kind: Mapped[str] = mapped_column(String(40))
    actor: Mapped[str] = mapped_column(String(60))
    detail: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
