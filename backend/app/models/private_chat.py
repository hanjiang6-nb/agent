"""Explicit recipient/project grant; private chat IDs are never project group IDs."""

from datetime import datetime
from sqlalchemy import DateTime, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class PrivateChannel(Base):
    __tablename__ = "private_channels"
    __table_args__ = (UniqueConstraint("app_id", "chat_id"), {"schema": "app"})
    scope: Mapped[str] = mapped_column(String(240), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    app_id: Mapped[str] = mapped_column(String(100))
    project_chat_id: Mapped[str] = mapped_column(String(200))
    chat_id: Mapped[str | None] = mapped_column(String(200))
    name: Mapped[str] = mapped_column(String(200))
    state: Mapped[str] = mapped_column(String(30), default="pending")
    enabled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    nudge_enabled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
