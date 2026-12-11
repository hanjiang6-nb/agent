from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class ProjectAnalysis(Base):
    __tablename__ = "project_analyses"
    __table_args__ = (UniqueConstraint("investigation_id", "evidence_version", name="investigation_execution_unique"), {"schema": "app"})
    change_id: Mapped[int] = mapped_column(ForeignKey("app.task_changes.id"))
    run_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("app.runs.id"), primary_key=True, unique=True)
    investigation_id: Mapped[UUID | None] = mapped_column(Uuid, ForeignKey("app.investigations.id"))
    evidence_version: Mapped[int | None] = mapped_column(Integer)
    scope: Mapped[str] = mapped_column(String(240), index=True)
    trigger: Mapped[str] = mapped_column(String(20))
    attempts: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
