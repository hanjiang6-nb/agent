"""增加任务租约与心跳时间。"""

from alembic import op
import sqlalchemy as sa


revision = "0003_run_lease"
down_revision = "0002_run_execution"
branch_labels = None
depends_on = None


def upgrade():
    # 部署时应先停止旧 Worker，并等待正在执行的任务结束。
    # 旧 Worker 不认识租约，不能与新机制混用。
    runs = sa.table(
        "runs",
        sa.column("status", sa.String(20)),
        schema="app",
    )

    running_count = op.get_bind().scalar(
        sa.select(sa.func.count())
        .select_from(runs)
        .where(runs.c.status == "running")
    )

    if running_count:
        raise RuntimeError(
            "仍存在 running 任务，请先检查旧 Worker 和任务状态，再执行迁移"
        )

    op.add_column(
        "runs",
        sa.Column(
            "heartbeat_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        schema="app",
    )

    op.add_column(
        "runs",
        sa.Column(
            "lease_expires_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        schema="app",
    )


def downgrade():
    op.drop_column("runs", "lease_expires_at", schema="app")
    op.drop_column("runs", "heartbeat_at", schema="app")