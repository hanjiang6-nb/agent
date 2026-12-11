"""用实际运行过的群提问、模型回答和表格观测验证后台翻页期间的问答。"""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from sqlalchemy import select
from app.models.conversation import ConversationState
from app.models.dialogue import BusinessDialogue, QuestionSession, QuestionTurn
from app.models.feishu import FeishuMessage
from app.models.run import Run
from app.models.task_sync import ProjectTask
from app.services.conversation_window import record_observations
from app.services.project_questions import (
    context_matches,
    coordinate_questions,
    create_session,
    question_context,
)
from tests.attention_fixture import AttentionFixture


class PagedQuestionTests(AttentionFixture):
    def setUp(self):
        super().setUp()
        with self.factory.begin() as s:
            classified = s.scalars(
                select(Run)
                .where(Run.kind == "conversation_link", Run.status == "succeeded")
                .order_by(Run.created_at)
            )
            for run in classified:
                inquiries = [
                    q
                    for q in (run.result or {}).get("dialogue", {}).get("inquiries", [])
                    if q["addressed_to_assistant"]
                ]
                if inquiries:
                    break
            self.assertTrue(inquiries, "需要一条真实已识别的群询问")
            self.chat = run.input_data["chat_id"]
            self.message_id = inquiries[0]["evidence"]["message_id"]
            state = s.get(ConversationState, (self.scope, self.chat))
            state.active_run_id, state.published_run_id = None, run.id
            original = next(
                m
                for m in run.input_data["messages"]
                if m["message_id"] == self.message_id
            )
            observed = {self.message_id: original["observation"]}
            run.input_data = {
                **run.input_data,
                "window": {
                    "context_ids": [self.message_id],
                    "observations": observed,
                    "changed_message_ids": [self.message_id],
                    "pending": True,
                },
            }
            record_observations(s, self.scope, self.chat, observed)
            memory = s.get(BusinessDialogue, (self.scope, self.chat))
            memory.run_id = run.id
            memory.data = {**memory.data, "inquiries": inquiries[:1]}
            memory.enabled_at = datetime.fromtimestamp(
                (original["create_time_ms"] - 1000) / 1000, timezone.utc
            )

    def test_published_page_question_queued_once_and_its_own_source_loaded(self):
        for _ in range(2):
            coordinate_questions(session_factory=self.factory)
        with self.factory() as s:
            turns = s.scalars(
                select(QuestionTurn).where(
                    QuestionTurn.source_message_id == self.message_id
                )
            ).all()
            self.assertEqual(len(turns), 1)
            frozen = s.get(Run, turns[0].run_id).input_data
            self.assertTrue(frozen["coverage"]["message_pages"])
            self.assertIn("message:" + self.message_id, frozen["sources"])

    def test_edit_after_classification_does_not_use_previous_inquiry(self):
        with self.factory.begin() as s:
            msg = s.get(FeishuMessage, (self.settings.app_id, self.message_id))
            msg.last_observation_id = "local-edit-" + uuid4().hex
        coordinate_questions(session_factory=self.factory)
        with self.factory() as s:
            self.assertIsNone(
                s.scalar(
                    select(QuestionTurn).where(
                        QuestionTurn.source_message_id == self.message_id
                    )
                )
            )

    def test_previous_real_table_answer_survives_unrelated_revision_but_fails_changed_source(
        self,
    ):
        identifier = create_session(
            self.chat, "operator:test", session_factory=self.factory
        )["id"]
        with self.factory.begin() as s:
            row = s.get(QuestionSession, identifier)
            runs = s.scalars(
                select(Run).where(
                    Run.kind == "project_question", Run.status == "succeeded"
                )
            )
            answered = next(
                r
                for r in runs
                if {k.split(":")[0] for k in r.result["project_answer"]["source_ids"]}
                == {"table"}
            )
            cited = answered.result["project_answer"]["source_ids"]
            original = question_context(s, row, question=answered.goal, cited=cited)
            self.assertTrue(set(cited) <= original["sources"].keys())
            answered.input_data = deepcopy(original)
            memory = s.get(BusinessDialogue, (self.scope, self.chat))
            memory.revision += 1
            s.flush()
            current = question_context(s, row, question=answered.goal, cited=cited)
            self.assertNotEqual(original["business_hash"], current["business_hash"])
            self.assertTrue(context_matches(answered, current))
            task = s.get(ProjectTask, (self.scope, cited[0].removeprefix("table:")))
            task.version += 1
            s.flush()
            self.assertFalse(
                context_matches(
                    answered,
                    question_context(s, row, question=answered.goal, cited=cited),
                )
            )

    def test_question_and_followup_find_an_older_named_task_outside_first_hundred(self):
        identifier = create_session(
            self.chat, "operator:test", session_factory=self.factory
        )["id"]
        with self.factory.begin() as s:
            row = s.get(QuestionSession, identifier)
            now = datetime.now(timezone.utc)
            for i in range(105):
                s.add(
                    ProjectTask(
                        scope=self.scope,
                        record_id=f"integration-{i:03d}",
                        fields={
                            "任务名称": f"边界事项 {i}",
                            "任务编号": f"LIMIT-{i:03d}",
                            "来源群ID": self.chat,
                        },
                        observed_at=now,
                        changed_at=now - timedelta(days=i + 1),
                        version=1,
                    )
                )
            s.add(
                ProjectTask(
                    scope=self.scope,
                    record_id="integration-other-project",
                    fields={
                        "任务名称": "同编号其它群",
                        "任务编号": "LIMIT-104",
                        "来源群ID": "outside",
                    },
                    observed_at=now,
                    changed_at=now,
                    version=1,
                )
            )
            s.flush()
            for question, history in (
                ("LIMIT-104 由谁负责？", []),
                ("谁负责？", [{"question": "请看 LIMIT-104"}]),
            ):
                ctx = question_context(s, row, question=question, history=history)
                self.assertTrue(ctx["coverage"]["task_candidates_truncated"])
                self.assertIn("table:integration-104", ctx["sources"])
                self.assertNotIn("table:integration-other-project", ctx["sources"])
