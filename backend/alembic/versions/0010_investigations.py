"""Persistent investigations; multiple executions of the same task version."""
from uuid import uuid4
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0010_investigations"
down_revision = "0009_analysis_review"
branch_labels = depends_on = None


def upgrade():
    op.create_table("investigations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("scope", sa.String(240), nullable=False),
        sa.Column("task_record_id", sa.String(100), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("evidence_version", sa.Integer(), nullable=False),
        sa.Column("published_version", sa.Integer(), nullable=False),
        sa.Column("evidence_hash", sa.String(64)),
        sa.Column("active_run_id", sa.Uuid(), sa.ForeignKey("app.runs.id")),
        sa.Column("published_run_id", sa.Uuid(), sa.ForeignKey("app.runs.id")),
        sa.Column("error_code", sa.String(80)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("scope", "task_record_id", name="investigation_task_unique"),
        sa.CheckConstraint("status IN ('investigating','waiting_evidence','needs_review','monitoring','needs_attention','source_unavailable')", name="investigation_status_valid"), schema="app")
    op.create_index("ix_app_investigations_scope", "investigations", ["scope"], schema="app")
    op.create_table("investigation_evidence",
        sa.Column("investigation_id", sa.Uuid(), sa.ForeignKey("app.investigations.id"), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("context", JSONB(), nullable=False), sa.Column("delta", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False), schema="app")
    op.create_table("investigation_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("investigation_id", sa.Uuid(), sa.ForeignKey("app.investigations.id"), nullable=False),
        sa.Column("evidence_version", sa.Integer(), nullable=False), sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("detail", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False), schema="app")
    op.create_index("ix_app_investigation_events_investigation_id", "investigation_events", ["investigation_id"], schema="app")
    # run_id 已有 UNIQUE，被审核表引用；保留该约束，改主键不破坏审核外键。
    pk = sa.inspect(op.get_bind()).get_pk_constraint("project_analyses", schema="app")["name"]
    op.drop_constraint(pk, "project_analyses", schema="app", type_="primary")
    op.create_primary_key("project_analyses_pkey", "project_analyses", ["run_id"], schema="app")
    op.add_column("project_analyses", sa.Column("investigation_id", sa.Uuid(), sa.ForeignKey("app.investigations.id")), schema="app")
    op.add_column("project_analyses", sa.Column("evidence_version", sa.Integer()), schema="app")
    op.create_unique_constraint("investigation_execution_unique", "project_analyses", ["investigation_id", "evidence_version"], schema="app")
    connection = op.get_bind()
    rows = connection.execute(sa.text("SELECT p.run_id,p.scope,r.input_data,r.status FROM app.project_analyses p JOIN app.runs r ON r.id=p.run_id ORDER BY p.created_at")).mappings().all()
    cases = {}
    for row in rows:
        key = (row["scope"], row["input_data"]["task"]["record_id"])
        if key not in cases:
            cases[key] = uuid4()
            connection.execute(sa.text("INSERT INTO app.investigations(id,scope,task_record_id,status,evidence_version,published_version) VALUES (:id,:scope,:record,'waiting_evidence',0,0)"), {"id": cases[key], "scope": key[0], "record": key[1]})
        connection.execute(sa.text("UPDATE app.project_analyses SET investigation_id=:id WHERE run_id=:run"), {"id": cases[key], "run": row["run_id"]})
        if row["status"] == "succeeded":
            connection.execute(sa.text("UPDATE app.investigations SET published_run_id=:run WHERE id=:id"), {"id": cases[key], "run": row["run_id"]})


def downgrade():
    raise RuntimeError("续查可能产生同一 change_id 的多次执行；请备份并设计显式数据迁移，禁止无损假设下回滚")
