"""Human review, feedback history and durable writeback queue."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0009_analysis_review"
down_revision = "0008_project_analysis"
branch_labels = depends_on = None


def upgrade():
    op.create_table("analysis_reviews",
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("app.project_analyses.run_id"), primary_key=True),
        sa.Column("decision", sa.String(20), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("report_hash", sa.String(64), nullable=False),
        sa.Column("feedback", sa.Text(), nullable=False),
        sa.Column("actor", sa.String(60), nullable=False),
        sa.Column("selected_findings", JSONB(), nullable=False),
        sa.Column("target", sa.String(240)), sa.Column("risk_key", sa.String(100), unique=True),
        sa.Column("risk_fields", JSONB()),
        sa.Column("write_state", sa.String(30), nullable=False),
        sa.Column("write_attempts", sa.Integer(), nullable=False),
        sa.Column("reconcile_only", sa.Boolean(), nullable=False),
        sa.Column("record_id", sa.String(100)), sa.Column("error_code", sa.String(100)),
        sa.Column("error_message", sa.Text()),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("decision IN ('confirmed', 'rejected')", name="review_decision_valid"),
        sa.CheckConstraint("write_state IN ('not_required','pending','written','failed','blocked','needs_confirmation')", name="review_write_state_valid"),
        schema="app")
    op.create_index("ix_app_analysis_reviews_write_state", "analysis_reviews", ["write_state"], schema="app")
    op.create_table("review_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("app.analysis_reviews.run_id"), nullable=False),
        sa.Column("request_id", sa.Uuid()), sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("actor", sa.String(60), nullable=False), sa.Column("detail", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("run_id", "request_id", name="review_event_request_unique"), schema="app")
    op.create_index("ix_app_review_events_run_id", "review_events", ["run_id"], schema="app")


def downgrade():
    op.drop_table("review_events", schema="app")
    op.drop_table("analysis_reviews", schema="app")
