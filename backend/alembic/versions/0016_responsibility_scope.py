"""Use the same composite source scope length as conversations and task sync."""
from alembic import op
import sqlalchemy as sa
revision = "0016_responsibility_scope"
down_revision = "0015_responsibilities"
branch_labels = depends_on = None


def upgrade():
    op.alter_column("responsibilities", "scope", type_=sa.String(240), existing_type=sa.String(64), existing_nullable=False, schema="app")


def downgrade():
    raise RuntimeError("不能截断已有的飞书来源范围")
