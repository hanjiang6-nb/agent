from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    column,
    func,
    literal,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

RUN_STATUSES = ("pending", "running", "succeeded", "failed", "needs_attention")
PUBLIC_FIELDS = (
    "id",
    "title",
    "goal",
    "status",
    "result",
    "error",
    "created_at",
    "updated_at",
)


class Run(Base):
    __tablename__ = "runs"
    __table_args__ = (
        CheckConstraint(
            func.char_length(func.btrim(column("goal"))).between(1, 4000),
            name="runs_goal_length",
        ),
        CheckConstraint(column("status").in_(RUN_STATUSES), name="runs_status_valid"),
        CheckConstraint(
            column("execution_version") >= 0, name="runs_execution_version_nonnegative"
        ),
        Index(
            "runs_pending_created_idx",
            "created_at",
            "id",
            postgresql_where=column("status") == "pending",
        ),
        {"schema": "app"},
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    title: Mapped[str] = mapped_column(String(120), server_default=literal(""))
    goal: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(30), server_default=literal("general"))
    input_data: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    status: Mapped[str] = mapped_column(String(20), server_default=literal("pending"))
    result: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    checkpoint: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    error: Mapped[str | None] = mapped_column(Text)
    failure: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    retry_attempt: Mapped[int] = mapped_column(Integer, server_default=literal(0))
    retry_parent_id: Mapped[UUID | None] = mapped_column(Uuid, unique=True)
    retry_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    worker_id: Mapped[str | None] = mapped_column(String(100))
    execution_version: Mapped[int] = mapped_column(
        BigInteger, server_default=literal(0)
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def to_dict(self, *, include_execution: bool = False) -> dict:
        fields = PUBLIC_FIELDS

        if include_execution:
            fields += (
                "worker_id",
                "execution_version",
                "started_at",
                "finished_at",
                "heartbeat_at",
                "lease_expires_at",
                "checkpoint",
                "kind",
                "input_data",
                "failure",
                "retry_attempt",
                "retry_parent_id",
                "retry_after",
            )

        return {name: getattr(self, name) for name in fields}
