"""Revisioned project dialogue and isolated multi-turn questions."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0018_dialogue_context"
down_revision = "0017_bot_receivers"
branch_labels = depends_on = None


def timestamp(name):
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def upgrade():
    op.create_table(
        "business_dialogues",
        sa.Column("scope", sa.String(240), primary_key=True),
        sa.Column("chat_id", sa.String(200), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Uuid()),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.Column("data", JSONB(), nullable=False),
        timestamp("enabled_at"),
        timestamp("updated_at"),
        schema="app",
    )
    op.create_table(
        "dialogue_versions",
        sa.Column("scope", sa.String(240), primary_key=True),
        sa.Column("chat_id", sa.String(200), primary_key=True),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.Column("data", JSONB(), nullable=False),
        timestamp("created_at"),
        schema="app",
    )
    op.create_table(
        "question_sessions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("scope", sa.String(240), nullable=False),
        sa.Column("chat_id", sa.String(200), nullable=False),
        sa.Column("actor", sa.String(250), nullable=False),
        sa.Column("channel", sa.String(20), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        timestamp("created_at"),
        schema="app",
    )
    op.create_table(
        "question_turns",
        sa.Column("session_id", sa.Uuid(), primary_key=True),
        sa.Column("request_id", sa.Uuid(), primary_key=True),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("source_message_id", sa.String(200)),
        timestamp("created_at"),
        sa.UniqueConstraint("session_id", "sequence"),
        schema="app",
    )


def downgrade():
    raise RuntimeError("会话和问答审计记录不可自动删除")
