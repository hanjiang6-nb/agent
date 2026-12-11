"""为任务增加最新检查点字段。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0004_run_checkpoint"
down_revision = "0003_run_lease"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "runs",
        sa.Column(
            "checkpoint",
            postgresql.JSONB(none_as_null=True),
            nullable=True,
        ),
        schema="app",
    )


def downgrade():
    op.drop_column(
        "runs",
        "checkpoint",
        schema="app",
    )