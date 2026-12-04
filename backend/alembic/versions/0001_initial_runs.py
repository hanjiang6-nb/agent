"""基础任务表；与已执行的旧 001 SQL 结构对应。"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0001_initial_runs"
down_revision = None
branch_labels = None
depends_on = None


def baseline_metadata():
    # 固定历史结构，不导入后续可能变化的 ORM 模型。
    metadata = sa.MetaData()
    table = sa.Table(
        "runs", metadata,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("title", sa.String(120), nullable=False, server_default=sa.literal("")),
        sa.Column("goal", sa.Text(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default=sa.literal("pending")),
        sa.Column("result", JSONB(none_as_null=True)),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(sa.func.char_length(sa.func.btrim(sa.column("goal"))).between(1, 4000), name="runs_goal_length"),
        sa.CheckConstraint(sa.column("status").in_(("pending", "running", "succeeded", "failed", "needs_attention")), name="runs_status_valid"),
        schema="app",
    )
    sa.Index("runs_pending_created_idx", table.c.created_at, table.c.id, postgresql_where=table.c.status == "pending")
    return metadata


def upgrade():
    baseline_metadata().create_all(op.get_bind(), checkfirst=False)


def downgrade():
    op.drop_table("runs", schema="app")
