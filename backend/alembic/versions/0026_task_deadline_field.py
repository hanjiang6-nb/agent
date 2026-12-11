"""Persist the Feishu deadline field's presentation format alongside its task snapshot."""

import sqlalchemy as sa
from alembic import op

revision = "0026_task_deadline_field"
down_revision = "0025_task_reminder_activation"
branch_labels = depends_on = None


def upgrade():
    op.add_column("task_sync_state", sa.Column(
        "deadline_mode", sa.String(12), nullable=False, server_default="unknown"), schema="app")
    op.add_column("task_sync_state", sa.Column("deadline_formatter", sa.String(100)), schema="app")
    op.add_column("task_sync_state", sa.Column("deadline_format_checked_at", sa.DateTime(timezone=True)), schema="app")


def downgrade():
    op.drop_column("task_sync_state", "deadline_format_checked_at", schema="app")
    op.drop_column("task_sync_state", "deadline_formatter", schema="app")
    op.drop_column("task_sync_state", "deadline_mode", schema="app")
