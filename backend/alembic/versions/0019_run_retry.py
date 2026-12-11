"""Persist failure classification, retry deadlines and immutable attempt links."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0019_run_retry"
down_revision = "0018_dialogue_context"
branch_labels = depends_on = None


def upgrade():
    op.add_column("runs", sa.Column("failure", JSONB(), nullable=True), schema="app")
    op.add_column(
        "runs",
        sa.Column("retry_attempt", sa.Integer(), nullable=False, server_default="0"),
        schema="app",
    )
    op.add_column(
        "runs", sa.Column("retry_parent_id", sa.Uuid(), nullable=True), schema="app"
    )
    op.add_column(
        "runs",
        sa.Column("retry_after", sa.DateTime(timezone=True), nullable=True),
        schema="app",
    )
    op.create_unique_constraint(
        "runs_retry_parent_id_key", "runs", ["retry_parent_id"], schema="app"
    )


def downgrade():
    raise RuntimeError("Retry audit history must not be automatically deleted")
