"""Establish a durable first eligible Feishu timestamp for each command channel."""

import sqlalchemy as sa
from alembic import op

revision = "0025_task_reminder_activation"
down_revision = "0024_conversation_observations"
branch_labels = depends_on = None


def upgrade():
    for table in ("business_dialogues", "private_channels"):
        op.add_column(table, sa.Column(
            "nudge_enabled_at", sa.DateTime(timezone=True),
            nullable=False, server_default=sa.func.now(),
        ), schema="app", if_not_exists=True)


def downgrade():
    for table in ("business_dialogues", "private_channels"):
        op.drop_column(table, "nudge_enabled_at", schema="app")
