"""Durable ledger for project risk writes to Feishu."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0006_board_writes"
down_revision = "0005_feishu_ingestion"
branch_labels = depends_on = None


def upgrade():
    op.create_table("board_writes",
        sa.Column("target", sa.String(240), primary_key=True),
        sa.Column("key", sa.String(100), primary_key=True),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("fields", postgresql.JSONB(), nullable=False),
        sa.Column("evidence", postgresql.JSONB(), nullable=False),
        sa.Column("client_token", sa.String(36), nullable=False),
        sa.Column("state", sa.String(30), nullable=False),
        sa.Column("record_id", sa.String(100)),
        sa.Column("error_code", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        schema="app")


def downgrade():
    op.drop_table("board_writes", schema="app")
