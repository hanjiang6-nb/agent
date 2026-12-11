"""Explicit per-project, per-recipient attention subscriptions."""

from alembic import op
import sqlalchemy as sa

revision = "0022_attention"
down_revision = "0021_engineering"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "attention_subscriptions",
        sa.Column("scope", sa.String(240), primary_key=True),
        sa.Column("project_chat_id", sa.String(200), primary_key=True),
        sa.Column("user_id", sa.String(200), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        schema="app",
    )


def downgrade():
    op.drop_table("attention_subscriptions", schema="app")
