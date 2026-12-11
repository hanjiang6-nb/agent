"""Scoped responsibility memory and immutable versions."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0015_responsibilities"
down_revision = "0014_task_workflow"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "responsibilities",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("scope", sa.String(64), nullable=False),
        sa.Column("chat_id", sa.String(100), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("data", JSONB(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("app.runs.id"), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema="app",
    )
    op.create_index(
        "ix_app_responsibilities_scope", "responsibilities", ["scope"], schema="app"
    )
    op.create_table(
        "responsibility_versions",
        sa.Column(
            "id",
            sa.String(64),
            sa.ForeignKey("app.responsibilities.id"),
            primary_key=True,
        ),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("data", JSONB(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("app.runs.id"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema="app",
    )


def downgrade():
    raise RuntimeError("职责与发布依据不能自动删除")
