"""项目群到私聊的显式关注订阅，独立于问答授权。"""

from datetime import datetime
from sqlalchemy import Boolean, DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base


class AttentionSubscription(Base):
    __tablename__ = "attention_subscriptions"
    __table_args__ = {"schema": "app"}
    scope: Mapped[str] = mapped_column(String(240), primary_key=True)
    project_chat_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
