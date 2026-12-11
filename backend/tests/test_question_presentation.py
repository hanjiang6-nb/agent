"""实际渠道问答回放、历史读取及隔离发件箱；不发送飞书。"""

import asyncio
from copy import deepcopy
from uuid import uuid4
from sqlalchemy import select, Text
from app.agent.project_question import ProjectQuestionRuntime
from app.db.session import SessionLocal
from app.models.dialogue import QuestionSession, QuestionTurn
from app.models.run import Run
from app.models.sync_operation import SyncOperation
from app.services.project_questions import (
    context_for_turn,
    queue_question_answers,
    turn_view,
)
from app.services.question_presentation import present_answer, reply_text
from tests.attention_fixture import AttentionFixture
from tests.conversation_fixture import row_data


class QuestionPresentationTests(AttentionFixture):
    def test_real_checkpoint_and_history_show_labels_without_changing_audit(self):
        with self.factory.begin() as session:
            answered = session.scalars(
                select(Run).where(
                    Run.kind == "project_question", Run.status == "succeeded"
                )
            )
            run = next(
                r
                for r in answered
                if any(
                    k.startswith("channel:")
                    and k in r.result["project_answer"]["answer"]
                    for k in r.result["project_answer"]["source_ids"]
                )
            )
            raw = deepcopy(run.result)
            original = raw["project_answer"]
            key = next(k for k in original["source_ids"] if k.startswith("channel:"))
            label = run.input_data["sources"][key]["label"]
            turn = QuestionTurn(
                session_id=uuid4(),
                request_id=uuid4(),
                sequence=1,
                question=run.goal,
                run_id=run.id,
            )
            view = turn_view(session, turn)["answer"]
            replay = asyncio.run(
                ProjectQuestionRuntime(run.input_data).run(
                    run.goal, checkpoint_data=run.checkpoint
                )
            )
            self.assertEqual(replay["project_answer"], view)
            self.assertEqual(replay["answer"], view["answer"])
            self.assertIn(label, view["answer"])
            self.assertNotIn(key, view["answer"])
            self.assertEqual(view["source_ids"], original["source_ids"])
            self.assertEqual(view["citations"], original["citations"])
            self.assertEqual(run.result, raw)
            self.assertEqual(replay["tool_trace"], raw["tool_trace"])
            adversarial = {**original, "follow_up": f"{key}，{key}-different"}
            self.assertEqual(
                present_answer(adversarial, run.input_data["sources"])["follow_up"],
                f"{label}，{key}-different",
            )

    def test_historical_feishu_answer_queues_same_text_as_turn_view(self):
        with SessionLocal() as live:
            run, turn, row = live.execute(
                select(Run, QuestionTurn, QuestionSession)
                .join(QuestionTurn, QuestionTurn.run_id == Run.id)
                .join(QuestionSession, QuestionSession.id == QuestionTurn.session_id)
                .where(
                    QuestionSession.channel.in_(["feishu", "feishu_private"]),
                    Run.status == "succeeded",
                    Run.result["project_answer"]["source_ids"].cast(Text).like("%table:%"),
                )
                .order_by(Run.created_at.desc())
                .limit(1)
            ).one()
            run_data, turn_data, row_values = (
                row_data(run),
                row_data(turn),
                row_data(row),
            )
        with self.factory.begin() as session:
            run_data["id"] = turn_data["run_id"] = uuid4()
            run, turn, row = (
                Run(**run_data),
                QuestionTurn(**turn_data),
                QuestionSession(**row_values),
            )
            session.add_all([run, turn, row])
            session.flush()
            context = context_for_turn(session, row, turn, run)
            run.input_data = {**run.input_data, **context}
            answer = deepcopy(run.result["project_answer"])
            key = next(k for k in answer["source_ids"] if k in context["sources"])
            answer["answer"] += f"\n来源依据：{key}"
            answer["follow_up"] = f"需要再核对 {key} 吗？"
            run.result = {**run.result, "project_answer": answer}
            session.flush()
            displayed = turn_view(session, turn)["answer"]
            target = "question-answer:" + str(run.id)
            self.assertNotIn(key, reply_text(displayed))
        queue_question_answers(session_factory=self.factory)
        with self.factory() as session:
            operation = session.get(SyncOperation, target)
            self.assertIsNotNone(operation)
            self.assertEqual(operation.state, "ready")
            self.assertEqual(operation.payload["text"], reply_text(displayed))
