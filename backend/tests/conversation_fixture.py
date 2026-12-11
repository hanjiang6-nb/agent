"""使用实际千问两阶段执行及真实飞书快照的 PostgreSQL 隔离测试基座。"""

from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4
import unittest
import os
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema
from app.db.base import Base
from app.db.connection import database_url
from app.db.session import SessionLocal
from app.models.conversation import ConversationState
from app.models.feishu import FeishuMessage, FeishuSyncCursor
from app.models.run import Run
from app.models.task_sync import ProjectTask, TaskChange, TaskSyncState
from app.repositories.project_analyses import config_scope
from app.repositories.topics import publish_topics
from app.repositories.analysis_reviews import digest
from app.agent.delegation import publisher_ids


def row_data(row):
    return {c.name: deepcopy(getattr(row, c.name)) for c in row.__table__.columns}


class ConversationFixture(unittest.TestCase):
    business_sample = False

    @classmethod
    def setUpClass(cls):
        cls.task_code = os.environ.get("FEISHU_REPLAY_TASK_CODE")
        if os.environ.get("RUN_PRIVATE_FEISHU_REPLAYS") != "1" or not cls.task_code:
            raise unittest.SkipTest("Set RUN_PRIVATE_FEISHU_REPLAYS and FEISHU_REPLAY_TASK_CODE for an authorized PostgreSQL replay.")
        cls.settings, cls.scope = config_scope()
        with SessionLocal() as session:
            run = session.scalar(
                select(Run)
                .where(
                    Run.kind == "conversation_link",
                    Run.status == "succeeded",
                    Run.input_data["policy_version"].as_integer() == 2,
                    Run.input_data["task_facts_version"].as_integer() == 3,
                    (
                        (Run.input_data["business_context_version"].as_integer() >= 1)
                        if cls.business_sample
                        else True
                    ),
                )
                .order_by(Run.created_at)
                .limit(1)
            )
            assert run, "必须先有事实事件协议的真实千问会话执行"
            cls.run_data = row_data(run)
            cls.context = deepcopy(run.input_data)
            # 历史真实模型输出继续作为基础回归样本；只升级协调器的策略元数据。
            # 不修改消息、工具结果或外部响应，也不把该样本声称为新版图执行。
            cls.context.update(
                employee_graph_version=4,
                publisher_policy=sorted(publisher_ids()),
                receiver_policy=[],
                business_context_version=2,
            )
            for message in cls.context["messages"]:
                message.setdefault("mentions", [])
                message.setdefault("sender_type", "user")
            cls.context["source_hash"] = digest(
                {
                    k: cls.context[k]
                    for k in (
                        "policy_version",
                        "task_facts_version",
                        "employee_graph_version",
                        "business_context_version",
                        "publisher_policy",
                        "receiver_policy",
                        "scope",
                        "chat_id",
                        "feedback_versions",
                        "messages",
                        "tasks",
                    )
                }
            )
            cls.run_data["input_data"] = deepcopy(cls.context)
            cls.chat = cls.context["chat_id"]
            cls.state_data = row_data(
                session.get(ConversationState, (cls.scope, cls.chat))
            )
            cls.message_rows = []
            for frozen in cls.context["messages"]:
                row = row_data(
                    session.get(
                        FeishuMessage, (cls.settings.app_id, frozen["message_id"])
                    )
                )
                row.update(
                    text=frozen["text"],
                    parent_id=frozen["parent_id"],
                    root_id=frozen["root_id"],
                    deleted=frozen["deleted"],
                    last_observation_id=frozen["observation"],
                    create_time_ms=frozen["create_time_ms"],
                    update_time_ms=frozen["update_time_ms"],
                    mentions=frozen["mentions"],
                )
                cls.message_rows.append(row)
            cls.task_rows = []
            for task in cls.context["tasks"]:
                row = row_data(session.get(ProjectTask, (cls.scope, task["record_id"])))
                row.update(
                    fields=task["fields"], version=task["version"], deleted=False
                )
                cls.task_rows.append(row)
            cls.change_rows = [
                row_data(c)
                for c in session.scalars(
                    select(TaskChange).where(TaskChange.scope == cls.scope)
                )
            ]
            cls.analysis_result = deepcopy(
                session.scalar(
                    select(Run)
                    .where(Run.kind == "project_analysis", Run.status == "succeeded")
                    .order_by(Run.created_at.desc())
                ).result
            )
        cls.message_id = cls.context["messages"][0]["message_id"]
        cls.record_id = next(
            t["record_id"]
            for t in cls.task_rows
            if t["fields"]["任务编号"] == cls.task_code
        )

    def setUp(self):
        self.schema = "test_topics_" + uuid4().hex
        self.engine = create_engine(
            database_url,
            execution_options={"schema_translate_map": {"app": self.schema}},
        )
        with self.engine.begin() as conn:
            conn.execute(CreateSchema(self.schema))
            Base.metadata.create_all(conn)
        self.factory = sessionmaker(self.engine, expire_on_commit=False)
        now = datetime.now(timezone.utc)
        with self.factory.begin() as session:
            session.add_all(ProjectTask(**deepcopy(r)) for r in self.task_rows)
            session.add_all(TaskChange(**deepcopy(r)) for r in self.change_rows)
            session.add_all(FeishuMessage(**deepcopy(r)) for r in self.message_rows)
            session.add(
                TaskSyncState(scope=self.scope, scan_count=1, last_success_at=now)
            )
            session.add(
                FeishuSyncCursor(
                    app_id=self.settings.app_id,
                    chat_id=self.chat,
                    completed_through=int(now.timestamp()),
                    last_success_at=now,
                )
            )
            session.add(Run(**deepcopy(self.run_data)))
            session.flush()
            state = deepcopy(self.state_data)
            state.update(
                active_run_id=None,
                published_run_id=self.run_data["id"],
                attempted_hash=self.context["source_hash"],
                error_code=None,
            )
            session.add(ConversationState(**state))
            session.flush()
            publish_topics(session, session.get(Run, self.run_data["id"]))
            if self.business_sample:
                from app.services.business_context import publish_dialogue

                publish_dialogue(session, session.get(Run, self.run_data["id"]))

    def tearDown(self):
        try:
            assert (
                self.schema.startswith("test_topics_")
                and len(self.schema) == len("test_topics_") + 32
            )
            with self.engine.begin() as conn:
                conn.execute(DropSchema(self.schema, cascade=True))
        finally:
            self.engine.dispose()
