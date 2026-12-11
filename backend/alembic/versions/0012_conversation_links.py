"""Agent association runs and append-only human corrections."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0012_conversation_links"
down_revision = "0011_message_replies"
branch_labels = depends_on = None


def upgrade():
    op.create_table("conversation_states",
        sa.Column("scope", sa.String(240), primary_key=True),
        sa.Column("chat_id", sa.String(200), primary_key=True),
        sa.Column("active_run_id", sa.Uuid(), sa.ForeignKey("app.runs.id")),
        sa.Column("published_run_id", sa.Uuid(), sa.ForeignKey("app.runs.id")),
        sa.Column("attempted_hash", sa.String(64)),
        sa.Column("error_code", sa.String(80)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False), schema="app")
    op.create_table("association_feedback",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("scope", sa.String(240), nullable=False),
        sa.Column("chat_id", sa.String(200), nullable=False),
        sa.Column("message_id", sa.String(200), nullable=False),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("app.runs.id"), nullable=False),
        sa.Column("decision", JSONB(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("actor", sa.String(80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("scope", "chat_id", "message_id", "revision", name="association_feedback_revision_unique"), schema="app")


def downgrade():
    raise RuntimeError("关联结果及纠正历史需要保留，请先备份并制定显式回退方案")
