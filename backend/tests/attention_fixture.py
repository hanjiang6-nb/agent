"""读取同一 PostgreSQL 快照，所有测试操作在独立 schema 内完成。"""

import os
from unittest import TestCase, skipUnless
from uuid import uuid4
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema
from app.db.base import Base
from app.db.connection import database_url
from app.repositories.project_analyses import config_scope


@skipUnless(os.environ.get("RUN_PRIVATE_FEISHU_REPLAYS") == "1", "Requires an authorized PostgreSQL snapshot.")
class AttentionFixture(TestCase):
    def setUp(self):
        self.settings, self.scope = config_scope()
        self.schema = "test_attention_" + uuid4().hex
        self.engine = create_engine(
            database_url,
            execution_options={"schema_translate_map": {"app": self.schema}},
        )
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as conn:
            conn.execute(CreateSchema(self.schema))
        self.addCleanup(self.cleanup_schema)
        # 跨表读取同一时刻的快照；只复制本场景要验证的实际业务来源。
        sources = {
            "runs",
            "task_changes",
            "project_tasks",
            "task_sync_state",
            "investigations",
            "investigation_evidence",
            "project_analyses",
            "analysis_reviews",
            "private_channels",
            "conversation_states",
            "conversation_topics",
            "business_dialogues",
            "association_feedback",
            "bot_receivers",
            "feishu_messages",
            "feishu_sync_cursors",
            "sync_operations",
        }
        with (
            self.engine.connect().execution_options(
                isolation_level="REPEATABLE READ"
            ) as conn,
            conn.begin(),
        ):
            Base.metadata.create_all(conn)
            for table in Base.metadata.sorted_tables:
                if table.name in sources:
                    columns = ", ".join(
                        conn.dialect.identifier_preparer.quote(c.name)
                        for c in table.columns
                    )
                    condition = (
                        " WHERE key NOT LIKE 'attention:%%'"
                        if table.name == "sync_operations"
                        else ""
                    )
                    conn.exec_driver_sql(
                        f'INSERT INTO "{self.schema}".{table.name} ({columns}) SELECT {columns} FROM app.{table.name}{condition}'
                    )
        self.factory = sessionmaker(self.engine, expire_on_commit=False)

    def cleanup_schema(self):
        with self.engine.begin() as conn:
            conn.execute(DropSchema(self.schema, cascade=True))
