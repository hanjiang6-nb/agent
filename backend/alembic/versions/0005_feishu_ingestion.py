"""Persist authorized Feishu messages, receipt identities and collector status."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0005_feishu_ingestion"
down_revision = "0004_run_checkpoint"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("feishu_messages",
        sa.Column("app_id", sa.String(100), primary_key=True),
        sa.Column("message_id", sa.String(200), primary_key=True),
        sa.Column("tenant_key", sa.String(100), nullable=False),
        sa.Column("chat_id", sa.String(200), nullable=False),
        sa.Column("sender_id", sa.String(200), nullable=False),
        sa.Column("sender_type", sa.String(40), nullable=False),
        sa.Column("message_type", sa.String(40), nullable=False),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("content", postgresql.JSONB(), nullable=False),
        sa.Column("deleted", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("create_time_ms", sa.BigInteger(), nullable=False),
        sa.Column("update_time_ms", sa.BigInteger(), nullable=False),
        sa.Column("last_observation_id", sa.String(200), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False), schema="app")
    op.create_index("feishu_messages_chat_time_idx", "feishu_messages", ["app_id", "chat_id", "create_time_ms"], schema="app")
    op.create_table("feishu_receipts",
        sa.Column("app_id", sa.String(100), primary_key=True),
        sa.Column("observation_id", sa.String(200), primary_key=True),
        sa.Column("chat_id", sa.String(200), nullable=False),
        sa.Column("message_id", sa.String(200), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False), schema="app")
    op.create_table("feishu_connections",
        sa.Column("app_id", sa.String(100), primary_key=True),
        sa.Column("sync_state", sa.String(40), server_default="not_started", nullable=False),
        sa.Column("process_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("state_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_observed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_saved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("accepted_count", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("duplicate_count", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("rejected_count", sa.BigInteger(), server_default="0", nullable=False), schema="app")
    op.create_table("feishu_sync_cursors",
        sa.Column("app_id", sa.String(100), primary_key=True),
        sa.Column("chat_id", sa.String(200), primary_key=True),
        sa.Column("completed_through", sa.BigInteger(), nullable=False),
        sa.Column("last_success_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False), schema="app")


def downgrade():
    op.drop_table("feishu_sync_cursors", schema="app")
    op.drop_table("feishu_receipts", schema="app")
    op.drop_table("feishu_messages", schema="app")
    op.drop_table("feishu_connections", schema="app")
