"""Persistent task snapshots and observed changes."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0007_task_sync"
down_revision = "0006_board_writes"
branch_labels = depends_on = None


def upgrade():
    op.create_table("task_sync_state",
        sa.Column("scope", sa.String(240), primary_key=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("last_success_at", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(100)),
        sa.Column("scan_count", sa.Integer(), nullable=False), schema="app")
    op.create_table("project_tasks",
        sa.Column("scope", sa.String(240), primary_key=True),
        sa.Column("record_id", sa.String(100), primary_key=True),
        sa.Column("fields", JSONB(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("deleted", sa.Boolean(), nullable=False),
        sa.Column("missing_scans", sa.Integer(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False), schema="app")
    op.create_table("task_changes",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("scope", sa.String(240), nullable=False),
        sa.Column("record_id", sa.String(100), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("before", JSONB()), sa.Column("after", JSONB()),
        sa.Column("changed_fields", JSONB(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("scope", "record_id", "version"), schema="app")
    op.create_index("ix_task_changes_scope_id", "task_changes", ["scope", "id"], schema="app")


def downgrade():
    for table in ("task_changes", "project_tasks", "task_sync_state"):
        op.drop_table(table, schema="app")
