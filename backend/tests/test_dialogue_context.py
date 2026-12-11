"""真实飞书/千问样本 + 隔离 PostgreSQL + 对抗输入；不替换外部依赖。"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
from uuid import UUID, uuid4
from sqlalchemy import select, func
from app.agent.dialogue_contracts import validate_dialogue
from app.agent.employee_graph import EmployeeGraphRuntime
from app.agent.project_question import validate_answer
from app.models.dialogue import (
    BusinessDialogue,
    DialogueVersion,
    QuestionTurn,
    QuestionSession,
)
from app.models.feishu import FeishuMessage
from app.db.session import SessionLocal
from app.models.run import Run
from app.models.conversation import ConversationState
from app.repositories.topics import publish_topics
from app.repositories.runs import get_run
from app.services.business_context import build_business_context
from app.services.business_context import publish_dialogue
from app.services.conversation_context import capture_conversation
from app.services.project_questions import (
    create_session,
    enqueue_question,
    get_session,
    question_context,
)
from app.services.project_board import BoardProblem
from tests.conversation_fixture import ConversationFixture, row_data
from app.services.project_questions import retry_question, feishu_session_id


class DialogueContextTests(ConversationFixture):
    business_sample = True

    def session(self, actor="operator:test"):
        return UUID(
            create_session(self.chat, actor, session_factory=self.factory)["id"]
        )

    def ask(
        self,
        identifier,
        request=None,
        question="本项目的测试负责人是哪一位？",
        revision=0,
        actor="operator:test",
    ):
        return enqueue_question(
            identifier,
            actor,
            request or uuid4(),
            question,
            revision,
            session_factory=self.factory,
        )

    def test_private_session_cannot_be_read_or_written_by_other_actor(self):
        identifier = self.session()
        for operation in (
            lambda: get_session(
                identifier, "operator:other", session_factory=self.factory
            ),
            lambda: self.ask(identifier, actor="operator:other"),
        ):
            with self.assertRaises(BoardProblem) as caught:
                operation()
            self.assertEqual(caught.exception.code, "SESSION_NOT_FOUND")

    def test_project_scope_is_checked(self):
        with self.assertRaises(BoardProblem):
            create_session(
                "outside-authorized-group",
                "operator:test",
                session_factory=self.factory,
            )

    def test_duplicate_request_reuses_one_run(self):
        identifier, request = self.session(), uuid4()
        results = [self.ask(identifier, request) for _ in range(3)]
        self.assertEqual(len({r["run_id"] for r in results}), 1)
        with self.factory() as session:
            self.assertEqual(
                session.scalar(select(func.count()).select_from(QuestionTurn)), 1
            )
        with self.assertRaises(BoardProblem) as caught:
            self.ask(identifier, request, question="同一个请求号换一个问题")
        self.assertEqual(caught.exception.code, "IDEMPOTENCY_CONFLICT")

    def test_retry_retains_real_failed_execution_and_is_idempotent(self):
        with SessionLocal() as session:
            failed = row_data(
                session.scalar(
                    select(Run)
                    .where(Run.kind == "project_question", Run.status == "failed")
                    .order_by(Run.created_at.desc())
                    .limit(1)
                )
            )
        identifier, request = self.session(), uuid4()
        with self.factory.begin() as session:
            row = session.get(QuestionSession, identifier)
            row.revision = 1
            session.add(Run(**failed))
            session.add(
                QuestionTurn(
                    session_id=identifier,
                    request_id=request,
                    sequence=1,
                    question=failed["goal"],
                    run_id=failed["id"],
                )
            )
        first = retry_question(
            identifier, "operator:test", request, session_factory=self.factory
        )
        second = retry_question(
            identifier, "operator:test", request, session_factory=self.factory
        )
        self.assertEqual(first["run_id"], second["run_id"])
        self.assertNotEqual(first["run_id"], str(failed["id"]))
        with self.factory() as session:
            self.assertEqual(session.get(Run, failed["id"]).error, failed["error"])
            self.assertEqual(
                session.get(Run, UUID(first["run_id"])).input_data["previous_run_id"],
                str(failed["id"]),
            )

    def test_real_thread_reply_has_separate_conversation_from_group_message(self):
        with self.factory() as session:
            rows = session.scalars(
                select(FeishuMessage).where(FeishuMessage.parent_id.is_not(None))
            ).all()
            self.assertTrue(rows, "使用真实回复关系测试话题隔离")
            reply = rows[0]
            parent = session.get(FeishuMessage, (self.settings.app_id, reply.parent_id))
            self.assertIsNotNone(parent)
            self.assertNotEqual(
                feishu_session_id(session, self.scope, reply),
                feishu_session_id(session, self.scope, parent),
            )

    def test_concurrent_duplicate_submission_has_one_turn(self):
        identifier, request = self.session(), uuid4()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.ask(identifier, request), range(2)))
        self.assertEqual(results[0]["run_id"], results[1]["run_id"])

    def test_pending_turn_blocks_followup_without_committed_answer(self):
        identifier = self.session()
        self.ask(identifier)
        with self.assertRaises(BoardProblem) as caught:
            self.ask(identifier, question="他呢？", revision=1)
        self.assertEqual(caught.exception.code, "TURN_PENDING")

    def test_new_session_is_empty_and_internal_run_not_public(self):
        first, second = self.session(), self.session()
        result = self.ask(first)
        self.assertEqual(
            get_session(second, "operator:test", session_factory=self.factory)["turns"],
            [],
        )
        self.assertIsNone(get_run(UUID(result["run_id"]), session_factory=self.factory))

    def test_model_state_publication_does_not_trigger_itself(self):
        with self.factory.begin() as session:
            state = session.get(ConversationState, (self.scope, self.chat))
            before = capture_conversation(session, state, self.settings)["source_hash"]
            memory = session.get(BusinessDialogue, (self.scope, self.chat))
            self.assertIsNotNone(memory)
            memory.revision += 1
            session.flush()
            self.assertEqual(
                before,
                capture_conversation(session, state, self.settings)["source_hash"],
            )

    def test_omitting_an_open_question_does_not_silently_resolve_it(self):
        with self.factory.begin() as session:
            previous = session.get(BusinessDialogue, (self.scope, self.chat))
            pending = [q for q in previous.data["questions"] if q["status"] == "open"]
            self.assertTrue(pending)
            run = Run(**{**deepcopy(self.run_data), "id": uuid4()})
            # 对抗式删除模型提交的一项问题，验证服务端不能把遗漏当作解决。
            result = deepcopy(run.result)
            result["dialogue"]["questions"] = []
            run.result = result
            session.add(run)
            session.flush()
            publish_dialogue(session, run)
            self.assertTrue(
                {q["id"] for q in pending}
                <= {
                    q["id"] for q in previous.data["questions"] if q["status"] == "open"
                }
            )

    def test_business_memory_is_same_group_and_has_provenance(self):
        with self.factory() as session:
            memory = build_business_context(session, self.scope, self.chat)
            self.assertTrue(memory["tasks"])
            self.assertTrue(
                all(
                    t["source_run_id"] and t["model_proposal"]["source_message_ids"]
                    for t in memory["tasks"]
                )
            )
            other = build_business_context(session, self.scope, "different-group")
            self.assertEqual(other["tasks"], [])
            self.assertEqual(other["responsibilities"], [])

    def test_real_dialogue_report_rejects_fabricated_source_and_backdated_resolution(
        self,
    ):
        live = json.loads(
            Path("var/verification/dialogue-context/live-model.json").read_text(
                encoding="utf-8"
            )
        )
        original = live["result"]["dialogue"]
        normalized = validate_dialogue(
            original, live["input_data"], live["result"]["conversation"]
        )
        self.assertEqual(
            [q["evidence"] for q in normalized["questions"]],
            [q["evidence"] for q in original["questions"]],
        )
        self.assertTrue(original["questions"], "真实数据须包含待澄清事项")
        changed = deepcopy(original)
        changed["questions"][0]["evidence"]["message_id"] = "nonexistent"
        with self.assertRaises(ValueError):
            validate_dialogue(
                changed, live["input_data"], live["result"]["conversation"]
            )
        changed = deepcopy(original)
        question = changed["questions"][0]
        question["status"], question["resolution"] = "resolved", deepcopy(
            question["evidence"]
        )
        with self.assertRaises(ValueError):
            validate_dialogue(
                changed, live["input_data"], live["result"]["conversation"]
            )

    def test_checkpoint_replays_real_dialogue_without_model_call(self):
        live = json.loads(
            Path("var/verification/dialogue-context/live-model.json").read_text(
                encoding="utf-8"
            )
        )
        result = asyncio.run(
            EmployeeGraphRuntime(live["input_data"]).run(
                live["goal"], checkpoint_data=live["checkpoint"]
            )
        )
        self.assertEqual(result["dialogue"], live["result"]["dialogue"])

    def test_answer_cannot_cite_another_project(self):
        with self.factory() as session:
            context = capture_conversation(
                session,
                session.get(ConversationState, (self.scope, self.chat)),
                self.settings,
            )
        m = next(m for m in context["messages"] if not m["deleted"])
        data = {
            "answer": "只检验引用边界，不是模型验收输出",
            "follow_up": None,
            "source_ids": ["foreign-group"],
        }
        with self.assertRaises(ValueError):
            validate_answer(data, {"sources": {m["message_id"]: m}})
