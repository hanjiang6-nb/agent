"""Immutable Skill/document versions and reviewable engineering executions."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0021_engineering"
down_revision = "0020_private_chat"
branch_labels = depends_on = None


def timestamp():
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    )


def upgrade():
    op.create_table(
        "engineering_skills",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("scope", sa.String(240), nullable=False),
        sa.Column("slug", sa.String(80), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("published_version", sa.Integer()),
        timestamp(),
        sa.UniqueConstraint("scope", "slug"),
        schema="app",
    )
    op.create_table(
        "engineering_skill_versions",
        sa.Column(
            "skill_id",
            sa.Uuid(),
            sa.ForeignKey("app.engineering_skills.id"),
            primary_key=True,
        ),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.String(500), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("sections", JSONB(), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("author", sa.String(250), nullable=False),
        timestamp(),
        schema="app",
    )
    op.create_table(
        "engineering_documents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("scope", sa.String(240), nullable=False),
        sa.Column("chat_id", sa.String(200), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        schema="app",
    )
    op.create_table(
        "engineering_document_versions",
        sa.Column(
            "document_id",
            sa.Uuid(),
            sa.ForeignKey("app.engineering_documents.id"),
            primary_key=True,
        ),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("author", sa.String(250), nullable=False),
        timestamp(),
        schema="app",
    )
    op.create_table(
        "engineering_executions",
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("app.runs.id"), primary_key=True),
        sa.Column("scope", sa.String(240), nullable=False),
        sa.Column("actor", sa.String(250), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column(
            "skill_id",
            sa.Uuid(),
            sa.ForeignKey("app.engineering_skills.id"),
            nullable=False,
        ),
        sa.Column("skill_version", sa.Integer(), nullable=False),
        sa.Column("chat_id", sa.String(200), nullable=False),
        sa.Column("review_revision", sa.Integer(), nullable=False),
        sa.Column("verdict", sa.String(20)),
        sa.Column("feedback", sa.Text()),
        sa.Column(
            "retry_of", sa.Uuid(), sa.ForeignKey("app.engineering_executions.run_id")
        ),
        sa.UniqueConstraint("scope", "actor", "request_id"),
        schema="app",
    )
    op.create_table(
        "engineering_review_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "run_id",
            sa.Uuid(),
            sa.ForeignKey("app.engineering_executions.run_id"),
            nullable=False,
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("verdict", sa.String(20), nullable=False),
        sa.Column("feedback", sa.Text(), nullable=False),
        sa.Column("actor", sa.String(250), nullable=False),
        timestamp(),
        sa.UniqueConstraint("run_id", "revision"),
        schema="app",
    )


def downgrade():
    raise RuntimeError(
        "Retain version and review audit; restore a verified backup instead"
    )
