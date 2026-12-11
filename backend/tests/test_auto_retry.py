"""Real PostgreSQL, actual connection failure, and adversarial retry boundaries."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from uuid import UUID, uuid4
from sqlalchemy import select, func
from app.core.errors import ModelError, CheckpointRecoveryError
from app.core.settings import ModelSettings
from app.llm.openai_compatible import OpenAICompatibleClient
from app.execution.retry_policy import failure_details, retry_delay
from app.models.run import Run
from app.models.dialogue import QuestionTurn, QuestionSession
from app.models.feishu import FeishuMessage
from app.models.conversation import ConversationState
from app.models.sync_operation import SyncOperation
from app.repositories.run_execution import claim_next_run, finish_run
from app.services.project_questions import create_session, enqueue_question, get_session
from app.services.run_retries import process_pending_retries
from tests.conversation_fixture import ConversationFixture


class AutoRetryTests(ConversationFixture):
    business_sample = True

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Real connection refusal, no fake model or replacement HTTP transport.
        client = OpenAICompatibleClient(
            ModelSettings("http://127.0.0.1:1", "unreachable", "test-nonsecret")
        )
        try:
            asyncio.run(
                client.complete([{"role": "user", "content": "connectivity check"}])
            )
        except ModelError as exc:
            cls.failure = failure_details(exc)
        assert cls.failure["code"] == "MODEL_CONNECTION_ERROR"

    def question(self, channel="web"):
        actor = "operator:retry-test"
        source = None
        if channel == "feishu":
            source = next(m for m in self.message_rows if m["sender_type"] == "user")
            actor = "feishu:" + source["sender_id"]
        row = create_session(
            self.chat, actor, channel=channel, session_factory=self.factory
        )
        turn = enqueue_question(
            row["id"],
            actor,
            uuid4(),
            source["text"] if source else "请概述这个项目的当前状态。",
            0,
            source_message_id=source["message_id"] if source else None,
            session_factory=self.factory,
        )
        return row["id"], actor, UUID(str(turn["run_id"]))

    def fail(self, identifier):
        task = claim_next_run("retry-test", session_factory=self.factory)
        self.assertEqual(task["id"], identifier)
        self.assertTrue(
            finish_run(
                identifier,
                "retry-test",
                task["execution_version"],
                "failed",
                error="真实连接失败",
                failure=self.failure,
                session_factory=self.factory,
            )
        )

    def due(self, identifier):
        # Fault-injection clock boundary in isolated real database, not a mocked clock.
        with self.factory.begin() as session:
            session.get(Run, identifier).retry_after = (
                func.clock_timestamp() - timedelta(seconds=1)
            )

    def test_durable_deadline_no_early_retry_and_only_one_concurrent_child(self):
        identifier, actor, run_id = self.question()
        self.fail(run_id)
        with self.factory() as session:
            row = session.get(Run, run_id)
            self.assertAlmostEqual(
                (row.retry_after - row.finished_at).total_seconds(), 30, delta=1
            )
        self.assertEqual(process_pending_retries(session_factory=self.factory), [])
        self.due(run_id)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(
                pool.map(
                    lambda _: process_pending_retries(session_factory=self.factory),
                    range(2),
                )
            )
        self.assertEqual(sum(map(len, results)), 1)
        with self.factory() as session:
            parent = session.get(Run, run_id)
            child = session.scalar(select(Run).where(Run.retry_parent_id == run_id))
            self.assertEqual(parent.status, "failed")
            self.assertEqual(child.retry_attempt, 1)
            self.assertEqual(child.goal, parent.goal)
            self.assertEqual(child.input_data["history"], parent.input_data["history"])
            self.assertEqual(
                session.scalar(select(func.count()).select_from(SyncOperation)), 0
            )
        detail = get_session(identifier, actor, session_factory=self.factory)
        self.assertEqual(detail["turns"][-1]["retry"]["attempt"], 1)

    def test_two_retries_then_stop_without_losing_attempts(self):
        _, _, run_id = self.question()
        for attempt in range(3):
            self.fail(run_id)
            with self.factory() as session:
                row = session.get(Run, run_id)
                if attempt == 2:
                    self.assertIsNone(row.retry_after)
                    self.assertEqual(row.failure["retry_state"], "exhausted")
                else:
                    self.assertAlmostEqual(
                        (row.retry_after - row.finished_at).total_seconds(),
                        (30, 120)[attempt],
                        delta=1,
                    )
            if attempt < 2:
                self.due(run_id)
                run_id = UUID(process_pending_retries(session_factory=self.factory)[0])
        self.assertEqual(process_pending_retries(session_factory=self.factory), [])
        with self.factory() as session:
            self.assertEqual(
                session.scalar(
                    select(func.count())
                    .select_from(Run)
                    .where(Run.kind == "project_question")
                ),
                3,
            )

    def test_edited_feishu_question_cancels_retry(self):
        _, _, run_id = self.question("feishu")
        self.fail(run_id)
        self.due(run_id)
        with self.factory.begin() as session:
            turn = session.scalar(
                select(QuestionTurn).where(QuestionTurn.run_id == run_id)
            )
            session.get(
                FeishuMessage, (self.settings.app_id, turn.source_message_id)
            ).deleted = True
        self.assertEqual(process_pending_retries(session_factory=self.factory), [])
        with self.factory() as session:
            self.assertEqual(
                session.get(Run, run_id).failure["retry_state"], "source_changed"
            )

    def test_new_turn_supersedes_old_retry(self):
        identifier, _, run_id = self.question()
        self.fail(run_id)
        self.due(run_id)
        with self.factory.begin() as session:
            session.get(QuestionSession, identifier).revision += 1
        self.assertEqual(process_pending_retries(session_factory=self.factory), [])

    def test_conversation_retry_reconnects_owner_and_preserves_failed_row(self):
        run_id = self.run_data["id"]
        with self.factory.begin() as session:
            row = session.get(Run, run_id)
            row.status = "failed"
            row.failure = deepcopy(self.failure)
            row.retry_after = func.clock_timestamp() - timedelta(seconds=1)
            owner = session.get(ConversationState, (self.scope, self.chat))
            owner.published_run_id = None
        result = process_pending_retries(session_factory=self.factory)
        self.assertEqual(len(result), 1)
        with self.factory() as session:
            self.assertEqual(
                str(
                    session.get(
                        ConversationState, (self.scope, self.chat)
                    ).active_run_id
                ),
                result[0],
            )
            self.assertEqual(session.get(Run, run_id).status, "failed")

    def test_non_transient_and_side_effect_runs_never_auto_retry(self):
        for error in [
            ModelError("unauthorized", error_code="MODEL_HTTP_ERROR", http_status=401),
            ModelError("length", error_code="MODEL_OUTPUT_LIMIT"),
            CheckpointRecoveryError("invalid"),
        ]:
            self.assertIsNone(
                retry_delay("project_question", 0, failure_details(error))
            )
        self.assertIsNone(retry_delay("general", 0, self.failure))
        for status in (429, 500, 503):
            self.assertEqual(
                retry_delay(
                    "project_question",
                    0,
                    failure_details(
                        ModelError(
                            "transient",
                            error_code="MODEL_HTTP_ERROR",
                            http_status=status,
                        )
                    ),
                ),
                30,
            )
