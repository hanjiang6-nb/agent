import asyncio
import json
from pathlib import Path
from app.agent.employee_graph import EmployeeGraphRuntime
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
from sqlalchemy import select, func
from app.agent.conversation import ConversationRuntime, protocol_state
from app.agent.topic_contracts import validate_topics, validate_bindings
from app.models.conversation import ConversationState, AssociationFeedback
from app.models.feishu import FeishuMessage
from app.models.topic import ConversationTopic, OralTask
from app.models.run import Run
from app.repositories.conversations import (
    advance_association,
    ensure_state,
    current_associations,
    reconsider_topic,
    TopicFeedbackInput,
    retry_association,
)
from app.repositories.topics import publish_topics
from app.services.project_board import BoardProblem
from tests.conversation_fixture import ConversationFixture


class ConversationTests(ConversationFixture):
    def test_exhausted_graph_retry_preserves_failed_run_and_creates_new_run(self):
        checkpoint = {
            "phase": "model_ready",
            "inner_checkpoint": {"round_number": 8, "max_model_rounds": 8},
        }
        with self.factory.begin() as session:
            state = session.get(ConversationState, (self.scope, self.chat))
            state.published_run_id = None
            state.error_code = "ASSOCIATION_FAILED"
            run = session.get(Run, self.run_data["id"])
            run.status, run.checkpoint = "failed", checkpoint
        result = retry_association(self.chat, session_factory=self.factory)
        self.assertFalse(result["reused"])
        self.assertNotEqual(result["run_id"], str(self.run_data["id"]))
        with self.factory() as session:
            failed = session.get(Run, self.run_data["id"])
            self.assertEqual(failed.status, "failed")
            self.assertEqual(failed.checkpoint, checkpoint)
            self.assertEqual(session.scalar(select(func.count()).select_from(Run)), 2)

    def test_two_stage_protocol_and_checkpoint_reuse(self):
        legacy_context = {**self.context, "employee_graph_version": 1}
        trace = self.run_data["result"]["tool_trace"]
        read = next(t for t in trace if t["name"] == "get_conversation")
        self.assertNotIn("tasks", read["result"]["result"])
        topics, binding, _, _ = protocol_state(trace, legacy_context)
        self.assertTrue(topics["topics"])
        self.assertIsNotNone(binding)
        candidate = next(
            t
            for t in trace
            if t["name"] == "get_task_candidates" and t["result"].get("ok")
        )
        with self.assertRaises(ValueError):
            protocol_state([read, candidate], legacy_context)
        live = json.loads(
            Path("var/verification/dialogue-context/live-model.json").read_text(
                encoding="utf-8"
            )
        )
        replay = asyncio.run(
            EmployeeGraphRuntime(live["input_data"]).run(
                live["goal"], checkpoint_data=live["checkpoint"]
            )
        )
        self.assertEqual(
            replay["conversation"],
            {
                **live["result"]["conversation"],
                **validate_topics(
                    {"topics": live["result"]["conversation"]["topics"]},
                    live["input_data"],
                ),
            },
        )

    def test_invalid_citations_coverage_and_foreign_identity_rejected(self):
        report = {"topics": deepcopy(self.run_data["result"]["conversation"]["topics"])}
        attacks = []
        changed = deepcopy(report)
        changed["topics"][0]["contributions"][0]["quote"] = "不存在的引文攻击"
        attacks.append(changed)
        changed = deepcopy(report)
        changed["topics"].pop()
        attacks.append(changed)
        changed = deepcopy(report)
        changed["topics"][0]["previous_topic_id"] = "foreign-topic"
        attacks.append(changed)
        changed = deepcopy(report)
        changed["send_message"] = True
        attacks.append(changed)
        for attack in attacks:
            with self.assertRaises(ValueError):
                validate_topics(attack, self.context)

    def test_republication_does_not_duplicate_oral_task(self):
        with self.factory.begin() as session:
            before = session.scalar(select(func.count()).select_from(OralTask))
            ids = session.scalars(select(OralTask.id)).all()
            for _ in range(3):
                publish_topics(session, session.get(Run, self.run_data["id"]))
            self.assertEqual(
                before, session.scalar(select(func.count()).select_from(OralTask))
            )
            self.assertEqual(ids, session.scalars(select(OralTask.id)).all())

    def test_concurrent_coordinators_create_one_current_run(self):
        with self.factory.begin() as session:
            session.get(
                FeishuMessage, (self.settings.app_id, self.message_id)
            ).deleted = True

        def coordinate(_):
            with self.factory.begin() as session:
                state = ensure_state(session, self.scope, self.chat)
                advance_association(session, state, self.settings)
                return state.active_run_id

        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(coordinate, range(4)))
        self.assertEqual(len(set(ids)), 1)
        self.assertIsNotNone(ids[0])

    def test_changed_source_blocks_publication(self):
        with self.factory.begin() as session:
            state = session.get(ConversationState, (self.scope, self.chat))
            state.active_run_id = self.run_data["id"]
            state.published_run_id = None
            session.get(
                FeishuMessage, (self.settings.app_id, self.message_id)
            ).deleted = True
            session.flush()
            advance_association(session, state, self.settings)
            self.assertIsNone(state.published_run_id)
            with self.assertRaises(BoardProblem):
                current_associations(session, self.scope, self.chat, self.settings)

    def test_concurrent_natural_language_feedback_is_versioned(self):
        with self.factory() as session:
            topic = session.scalar(
                select(ConversationTopic).where(
                    ConversationTopic.payload["kind"].as_string() == "task"
                )
            )
            identifier = topic.id
        payload = TopicFeedbackInput(
            source_hash=self.context["source_hash"],
            expected_revision=0,
            reason="隔离测试：请结合原话重新核对该会话指代，不改变授权范围。",
        )

        def save(_):
            try:
                return reconsider_topic(
                    self.chat, identifier, payload, session_factory=self.factory
                )["revision"]
            except BoardProblem as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(save, range(4)))
        self.assertEqual(results.count(1), 1)
        with self.factory() as session:
            self.assertEqual(
                session.scalar(select(func.count()).select_from(AssociationFeedback)), 1
            )

    def test_failed_run_does_not_loop_and_source_unchanged_deduplicates(self):
        with self.factory.begin() as session:
            state = session.get(ConversationState, (self.scope, self.chat))
            for _ in range(3):
                advance_association(session, state, self.settings)
            self.assertIsNone(state.active_run_id)
            state.active_run_id, state.published_run_id = self.run_data["id"], None
            session.get(Run, self.run_data["id"]).status = "failed"
            session.flush()
            advance_association(session, state, self.settings)
            advance_association(session, state, self.settings)
            self.assertEqual(state.error_code, "ASSOCIATION_FAILED")
            self.assertEqual(session.scalar(select(func.count()).select_from(Run)), 1)
