"""Private recipients, project grants and separate delivery destinations."""

from alembic import op
import sqlalchemy as sa

revision = "0020_private_chat"
down_revision = "0019_run_retry"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "private_channels",
        sa.Column("scope", sa.String(240), primary_key=True),
        sa.Column("user_id", sa.String(200), primary_key=True),
        sa.Column("app_id", sa.String(100), nullable=False),
        sa.Column("project_chat_id", sa.String(200), nullable=False),
        sa.Column("chat_id", sa.String(200)),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("state", sa.String(30), nullable=False),
        sa.Column(
            "enabled_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("verified_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("app_id", "chat_id"),
        schema="app",
    )
    op.add_column(
        "question_sessions", sa.Column("delivery_chat_id", sa.String(200)), schema="app"
    )


def downgrade():
    raise RuntimeError("Private conversation and authorization audit must be retained")
