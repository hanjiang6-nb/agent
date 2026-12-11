"""Persist authenticated mentions and scoped bot reception registrations."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0017_bot_receivers"
down_revision = "0016_responsibility_scope"
branch_labels = depends_on = None


def upgrade():
    op.add_column(
        "feishu_messages",
        sa.Column("mentions", JSONB(), nullable=False, server_default="[]"),
        schema="app",
    )
    op.create_table(
        "bot_receivers",
        sa.Column("app_id", sa.String(100), primary_key=True),
        sa.Column("chat_id", sa.String(200), primary_key=True),
        sa.Column("open_id", sa.String(200), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("data", JSONB(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        schema="app",
    )
    op.create_table(
        "bot_receiver_versions",
        sa.Column("app_id", sa.String(100), primary_key=True),
        sa.Column("chat_id", sa.String(200), primary_key=True),
        sa.Column("open_id", sa.String(200), primary_key=True),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("data", JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        schema="app",
    )


def downgrade():
    raise RuntimeError("机器人登记与身份来源不可自动删除")
