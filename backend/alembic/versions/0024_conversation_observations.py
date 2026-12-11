"""Track the published observation for each project message, including late edits."""

import sqlalchemy as sa
from alembic import op

revision = "0024_conversation_observations"
down_revision = "0023_question_attention"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "conversation_observations",
        sa.Column("scope", sa.String(240), primary_key=True),
        sa.Column("chat_id", sa.String(200), primary_key=True),
        sa.Column("message_id", sa.String(200), primary_key=True),
        sa.Column("observation", sa.String(200), nullable=False),
        schema="app",
    )
    op.execute("""
        INSERT INTO app.conversation_observations (scope,chat_id,message_id,observation)
        SELECT DISTINCT s.scope,s.chat_id,m.message_id,m.last_observation_id
        FROM app.conversation_states s
        JOIN app.runs r ON r.id=s.published_run_id AND r.status='succeeded'
        CROSS JOIN LATERAL jsonb_array_elements(r.input_data->'messages') msg
        JOIN app.feishu_messages m ON m.message_id=msg->>'message_id'
            AND m.last_observation_id=msg->>'observation'
        WHERE m.chat_id=s.chat_id AND m.app_id=split_part(s.scope,'/',1) AND r.input_data->>'scope'=s.scope
          AND r.input_data->>'chat_id'=s.chat_id
        ON CONFLICT DO NOTHING
    """)


def downgrade():
    op.drop_table("conversation_observations", schema="app")
