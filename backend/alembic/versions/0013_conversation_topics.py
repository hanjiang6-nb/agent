"""First-class topic sessions and orally announced tasks."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0013_conversation_topics"
down_revision = "0012_conversation_links"
branch_labels = depends_on = None


def upgrade():
    op.create_table("conversation_topics",
        sa.Column("id",sa.Uuid(),primary_key=True),sa.Column("scope",sa.String(240),nullable=False),
        sa.Column("chat_id",sa.String(200),nullable=False),sa.Column("version",sa.Integer(),nullable=False),
        sa.Column("active",sa.Boolean(),nullable=False),sa.Column("current_run_id",sa.Uuid(),sa.ForeignKey("app.runs.id"),nullable=False),
        sa.Column("content_hash",sa.String(64),nullable=False),sa.Column("payload",JSONB(),nullable=False),
        sa.Column("created_at",sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),schema="app")
    op.create_index("ix_app_conversation_topics_scope","conversation_topics",["scope"],schema="app")
    op.create_table("conversation_topic_versions",
        sa.Column("topic_id",sa.Uuid(),sa.ForeignKey("app.conversation_topics.id"),primary_key=True),
        sa.Column("version",sa.Integer(),primary_key=True),sa.Column("run_id",sa.Uuid(),sa.ForeignKey("app.runs.id"),nullable=False),
        sa.Column("payload",JSONB(),nullable=False),
        sa.Column("created_at",sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),schema="app")
    op.create_table("oral_tasks",
        sa.Column("id",sa.Uuid(),primary_key=True),sa.Column("topic_id",sa.Uuid(),sa.ForeignKey("app.conversation_topics.id"),nullable=False,unique=True),
        sa.Column("scope",sa.String(240),nullable=False),sa.Column("chat_id",sa.String(200),nullable=False),
        sa.Column("active",sa.Boolean(),nullable=False),sa.Column("version",sa.Integer(),nullable=False),sa.Column("fields",JSONB(),nullable=False),
        sa.Column("first_run_id",sa.Uuid(),sa.ForeignKey("app.runs.id"),nullable=False),
        sa.Column("current_run_id",sa.Uuid(),sa.ForeignKey("app.runs.id"),nullable=False),
        sa.Column("remote_record_id",sa.String(100)),sa.Column("base_fields",JSONB(),nullable=False),
        sa.Column("desired_fields",JSONB(),nullable=False),sa.Column("applied_chat_fields",JSONB(),nullable=False),sa.Column("chat_source_hash",sa.String(64)),
        sa.Column("applied_chat_hash",sa.String(64)),sa.Column("sync_state",sa.String(40),nullable=False),
        sa.Column("conflicts",JSONB(),nullable=False),sa.Column("pending_key",sa.String(160)),
        sa.Column("created_at",sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),schema="app")
    op.create_index("ix_app_oral_tasks_scope","oral_tasks",["scope"],schema="app")
    op.create_table("sync_operations",
        sa.Column("key",sa.String(160),primary_key=True),sa.Column("scope",sa.String(240),nullable=False),
        sa.Column("chat_id",sa.String(200),nullable=False),sa.Column("subject_id",sa.Uuid()),
        sa.Column("kind",sa.String(30),nullable=False),sa.Column("state",sa.String(40),nullable=False),
        sa.Column("payload",JSONB(),nullable=False),sa.Column("before",JSONB()),sa.Column("client_token",sa.String(36),nullable=False),
        sa.Column("record_id",sa.String(100)),sa.Column("message_id",sa.String(200)),sa.Column("observed_change_id",sa.BigInteger()),sa.Column("attempts",sa.Integer(),nullable=False),
        sa.Column("error_code",sa.String(100)),sa.Column("created_at",sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),
        sa.Column("updated_at",sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),
        sa.Column("attempted_at",sa.DateTime(timezone=True)),sa.Column("next_attempt_at",sa.DateTime(timezone=True),server_default=sa.func.now(),nullable=False),schema="app")
    op.create_index("ix_app_sync_operations_scope","sync_operations",["scope"],schema="app")
    op.create_table("sync_bridges",sa.Column("scope",sa.String(240),primary_key=True),sa.Column("last_change_id",sa.BigInteger(),nullable=False),schema="app")
    # 启用双向同步后只通知新观测，不把此前的开发验收变化批量发到群里。
    op.execute("INSERT INTO app.sync_bridges(scope,last_change_id) SELECT scope,max(id) FROM app.task_changes GROUP BY scope")


def downgrade():
    raise RuntimeError("口头任务及会话历史需要显式数据迁移，禁止自动删除")
