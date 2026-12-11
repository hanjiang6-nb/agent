"""Retain actual Feishu parent/root relationships for evidence association."""
from alembic import op
import sqlalchemy as sa

revision = "0011_message_replies"
down_revision = "0010_investigations"
branch_labels = depends_on = None


def upgrade():
    op.add_column("feishu_messages", sa.Column("parent_id", sa.String(200)), schema="app")
    op.add_column("feishu_messages", sa.Column("root_id", sa.String(200)), schema="app")


def downgrade():
    op.drop_column("feishu_messages", "root_id", schema="app")
    op.drop_column("feishu_messages", "parent_id", schema="app")
