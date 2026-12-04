"""任务执行身份；为原子领取和条件提交增加字段。"""
from alembic import op
import sqlalchemy as sa

revision = "0002_run_execution"
down_revision = "0001_initial_runs"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("runs", sa.Column("worker_id", sa.String(100)), schema="app")
    op.add_column("runs", sa.Column("execution_version", sa.BigInteger(), nullable=False, server_default=sa.literal(0)), schema="app")
    op.add_column("runs", sa.Column("started_at", sa.DateTime(timezone=True)), schema="app")
    op.add_column("runs", sa.Column("finished_at", sa.DateTime(timezone=True)), schema="app")
    op.create_check_constraint("runs_execution_version_nonnegative", "runs", sa.column("execution_version") >= 0, schema="app")


def downgrade():
    op.drop_constraint("runs_execution_version_nonnegative", "runs", type_="check", schema="app")
    for name in ("finished_at", "started_at", "execution_version", "worker_id"):
        op.drop_column("runs", name, schema="app")
