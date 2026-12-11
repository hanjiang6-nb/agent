"""Read real Feishu identities and task rows; keep all outbox writes in a rollback-only transaction."""

import json
import os
import unittest
from pathlib import Path
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.db.connection import engine
from app.models.sync_operation import SyncOperation
from app.models.task_sync import ProjectTask
from app.models.run import Run
from app.repositories.project_analyses import config_scope
from app.services.feishu_directory import display_directory
from app.services.project_board import BoardProblem
from app.services.project_questions import create_session, enqueue_question
from app.services.task_bridge import history_identity_proven
from app.services.task_nudges import (
    lookup_task_nudge,
    request_task_nudge,
    validate_nudge_delivery,
)


class TaskNudgeTests(unittest.TestCase):
    def setUp(self):
        path = os.environ.get("FEISHU_NUDGE_CASE_FILE")
        if not path:
            self.skipTest("Set FEISHU_NUDGE_CASE_FILE to the private case file for an authorized integration run.")
        self.cases = json.loads(Path(path).read_text(encoding="utf-8"))
        self.settings, self.scope = config_scope()
        self.connection = engine.connect()
        self.addCleanup(self.connection.close)
        transaction = self.connection.begin()
        self.addCleanup(transaction.rollback)
        self.factory = sessionmaker(
            bind=self.connection,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )
        self.actor = "operator:integration-check"

    def task(self, name):
        with self.factory() as session:
            row = session.scalar(select(ProjectTask).where(
                ProjectTask.scope == self.scope,
                ProjectTask.deleted.is_(False),
                ProjectTask.fields["任务名称"].as_string() == name,
                ProjectTask.fields["来源群ID"].as_string().in_(self.settings.allowed_chat_ids),
            ))
            self.assertIsNotNone(row, f"本场景需要实际飞书任务 {name}")
            return row.fields["来源群ID"], row.record_id

    def test_empty_owner_and_closed_task_never_queue(self):
        for name, expected in [
            (self.cases["missing_owner_task"], "owner_missing"),
            (self.cases["closed_task"], "task_closed"),
        ]:
            chat, record = self.task(name)
            request = uuid4()
            result = request_task_nudge(chat_id=chat, record_id=record, actor=self.actor,
                                        request_id=request, session_factory=self.factory)
            self.assertEqual(result["status"], expected)
            with self.factory() as session:
                self.assertEqual(lookup_task_nudge(session, scope=self.scope, chat_id=chat,
                                                   actor=self.actor, request_id=request), result)
                if expected == "owner_missing":
                    task = session.get(ProjectTask, (self.scope, record))
                    task.fields = {**task.fields, "负责人": "变更待核对"}
                    session.commit()
                    self.assertEqual(request_task_nudge(chat_id=chat, record_id=record, actor=self.actor,
                                                        request_id=request, session_factory=self.factory), result)

    def test_real_project_roles_separate_self_and_test_recipient(self):
        chat, record = self.task(self.cases["role_task"])
        identifier = uuid4()
        options = dict(chat_id=chat, record_id=record, actor=self.actor, session_factory=self.factory)
        self.assertEqual(request_task_nudge(**options, target_role="development", request_id=uuid4())["status"], "self_target")
        receipt = request_task_nudge(**options, target_role="testing", request_id=identifier)
        self.assertEqual(receipt["status"], "queued")
        self.assertEqual(receipt["recipient"], self.cases["tester_display_name"])
        self.assertEqual(receipt, request_task_nudge(**options, target_role="testing", request_id=identifier))
        with self.assertRaises(BoardProblem) as conflict:
            request_task_nudge(**options, target_role="development", request_id=identifier)
        self.assertEqual(conflict.exception.code, "IDEMPOTENCY_CONFLICT")
        with self.factory.begin() as session:
            row = session.get(SyncOperation, receipt["operation_key"])
            op = {"key": row.key, "scope": row.scope, "chat_id": row.chat_id, "record_id": row.record_id, "payload": row.payload}
            self.assertTrue(history_identity_proven(session, op))
            self.assertEqual(row.payload["task_nudge"]["receiver"]["kind"], "bot")
            self.assertTrue(row.payload["text"].endswith(row.payload["marker"]))
            self.assertIsNone(lookup_task_nudge(session, scope=self.scope, chat_id=chat,
                                                actor="operator:another-reader", request_id=identifier))
            directory = display_directory(force_refresh=True)
            validate_nudge_delivery(session, op, self.settings, directory=directory)
            # A genuine concurrent table revision on the same row is rolled back with this test.
            session.get(ProjectTask, (self.scope, record)).version += 1
            with self.assertRaises(BoardProblem) as stale:
                validate_nudge_delivery(session, op, self.settings, directory=directory)
            self.assertEqual(stale.exception.code, "TASK_CHANGED")

    def test_feishu_cannot_issue_outside_authenticated_conversation(self):
        chat, record = self.task(self.cases["role_task"])
        with self.assertRaises(BoardProblem) as denial:
            request_task_nudge(chat_id=chat, record_id=record, actor="feishu:unbound", request_id=uuid4(),
                               target_role="testing", session_factory=self.factory)
        self.assertEqual(denial.exception.status, 403)

    def test_an_expired_worker_cannot_commit_a_new_outbound_intent(self):
        chat, record = self.task(self.cases["role_task"])
        sid = UUID(create_session(chat, self.actor, session_factory=self.factory)["id"])
        request = uuid4()
        turn = enqueue_question(sid, self.actor, request, self.cases["request_text"], 0, session_factory=self.factory)
        run_id = UUID(turn["run_id"])
        with self.factory.begin() as session:
            run = session.get(Run, run_id)
            run.status, run.worker_id, run.execution_version = "running", "worker-B", 2
            run.lease_expires_at = session.scalar(select(func.clock_timestamp())) + timedelta(minutes=1)
        options = dict(chat_id=chat, record_id=record, actor=self.actor, request_id=request, session_id=sid,
                       target_role="testing", session_factory=self.factory)
        for lease in ((run_id, "worker-A", 1), (uuid4(), "worker-B", 2)):
            with self.assertRaises(BoardProblem) as replaced:
                request_task_nudge(**options, execution_lease=lease)
            self.assertEqual(replaced.exception.code, "LEASE_LOST")
        with self.factory.begin() as session:
            session.get(Run, run_id).lease_expires_at = session.scalar(select(func.clock_timestamp())) - timedelta(seconds=1)
        with self.assertRaises(BoardProblem) as expired:
            request_task_nudge(**options, execution_lease=(run_id, "worker-B", 2))
        self.assertEqual(expired.exception.code, "LEASE_LOST")
        with self.factory.begin() as session:
            self.assertIsNone(lookup_task_nudge(session, scope=self.scope, chat_id=chat, actor=self.actor,
                                                session_id=sid, request_id=request))
            session.get(Run, run_id).lease_expires_at = session.scalar(select(func.clock_timestamp())) + timedelta(minutes=1)
        sent = request_task_nudge(**options, execution_lease=(run_id, "worker-B", 2))
        self.assertEqual(sent["status"], "queued")
        self.assertEqual(request_task_nudge(**options, execution_lease=(run_id, "worker-A", 1)), sent)
