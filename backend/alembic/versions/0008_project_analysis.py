"""Private business runs, immutable evidence input and idempotent event dispatch."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0008_project_analysis"
down_revision = "0007_task_sync"
branch_labels = depends_on = None


def upgrade():
    op.add_column("runs", sa.Column("kind", sa.String(30), nullable=False, server_default="general"), schema="app")
    op.add_column("runs", sa.Column("input_data", JSONB()), schema="app")
    op.create_table("project_analyses",
        sa.Column("change_id", sa.BigInteger(), sa.ForeignKey("app.task_changes.id"), primary_key=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("app.runs.id"), nullable=False, unique=True),
        sa.Column("scope", sa.String(240), nullable=False),
        sa.Column("trigger", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()), schema="app")
    op.create_index("ix_app_project_analyses_scope", "project_analyses", ["scope"], schema="app")


def downgrade():
    op.drop_table("project_analyses", schema="app")
    op.drop_column("runs", "input_data", schema="app")
    op.drop_column("runs", "kind", schema="app")
