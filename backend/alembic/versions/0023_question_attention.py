"""Bind an optional, versioned project reminder to its question session."""

import sqlalchemy as sa
from alembic import op

revision = "0023_question_attention"
down_revision = "0022_attention"
branch_labels = depends_on = None


def upgrade():
    op.add_column(
        "question_sessions", sa.Column("alert_id", sa.String(240)), schema="app"
    )
    op.add_column(
        "question_sessions",
        sa.Column("alert_evidence_version", sa.BigInteger()),
        schema="app",
    )


def downgrade():
    op.drop_column("question_sessions", "alert_evidence_version", schema="app")
    op.drop_column("question_sessions", "alert_id", schema="app")
