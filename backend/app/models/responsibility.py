"""职责记忆与版本历史。身份未明确的原话也保存，但不具备自动派单资格。"""

from datetime import datetime
from uuid import UUID
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class Responsibility(Base):
    __tablename__ = "responsibilities"
    __table_args__ = {"schema": "app"}
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    scope: Mapped[str] = mapped_column(String(240), index=True)
    chat_id: Mapped[str] = mapped_column(String(100))
    revision: Mapped[int] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean)
    data: Mapped[dict] = mapped_column(JSONB)
    content_hash: Mapped[str] = mapped_column(String(64))
    run_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("app.runs.id"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ResponsibilityVersion(Base):
    __tablename__ = "responsibility_versions"
    __table_args__ = {"schema": "app"}
    id: Mapped[str] = mapped_column(
        String(64), ForeignKey("app.responsibilities.id"), primary_key=True
    )
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    data: Mapped[dict] = mapped_column(JSONB)
    active: Mapped[bool] = mapped_column(Boolean)
    run_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("app.runs.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
