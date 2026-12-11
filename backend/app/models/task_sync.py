"""任务表的当前投影、观测变更和同步进度。飞书仍然是业务数据源。"""
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Index, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TaskSyncState(Base):
    __tablename__ = "task_sync_state"
    __table_args__ = {"schema": "app"}
    scope: Mapped[str] = mapped_column(String(240), primary_key=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(100))
    scan_count: Mapped[int] = mapped_column(Integer, default=0)
    deadline_mode: Mapped[str] = mapped_column(String(12), server_default="unknown")
    deadline_formatter: Mapped[str | None] = mapped_column(String(100))
    deadline_format_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProjectTask(Base):
    __tablename__ = "project_tasks"
    __table_args__ = {"schema": "app"}
    scope: Mapped[str] = mapped_column(String(240), primary_key=True)
    record_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    fields: Mapped[dict] = mapped_column(JSONB)
    version: Mapped[int] = mapped_column(Integer)
    deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    missing_scans: Mapped[int] = mapped_column(Integer, default=0)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TaskChange(Base):
    __tablename__ = "task_changes"
    __table_args__ = (
        UniqueConstraint("scope", "record_id", "version"),
        Index("ix_task_changes_scope_id", "scope", "id"),
        {"schema": "app"},
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(240))
    record_id: Mapped[str] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(30))
    before: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    after: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    changed_fields: Mapped[list] = mapped_column(JSONB)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
