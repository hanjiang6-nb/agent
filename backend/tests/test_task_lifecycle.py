"""真实 PostgreSQL + 已采集真实消息重放；不替换模型、数据库或飞书客户端。"""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from uuid import uuid4
from sqlalchemy import select, func
from pydantic import ValidationError

from tests.conversation_fixture import ConversationFixture
from app.models.topic import OralTask
from app.models.task_workflow import TaskWorkflow, TaskDecision
from app.models.task_sync import ProjectTask, TaskChange
from app.services.task_lifecycle import (
    DecisionInput,
    decide,
    reconcile,
    projection,
    view,
    list_workflows,
    apply_table_change,
)
from app.services.project_board import BoardProblem
from app.repositories.analysis_reviews import digest
from app.models.feishu import FeishuMessage


class LifecycleTests(ConversationFixture):
    def test_assignment_confirmation_does_not_require_invented_deadline(self):
        result = self.act("confirm_assignment", owner="机器人")
        self.assertEqual(result["decision"]["owner"], "机器人")
        self.assertIsNone(result["decision"]["due_date"])
        self.assertIn("owner", result["decision"]["confirmed_fields"])

    def test_removed_model_assignment_preserves_owner_and_holds_writeback(self):
        with self.factory.begin() as session:
            oral = session.get(OralTask, self.identifier)
            row = session.get(TaskWorkflow, self.identifier)
            owner = row.data["owner"]
            self.assertIsNotNone(owner)
            changed = deepcopy(oral.fields)
            changed["assignee"] = None
            changed["delegation"] = {
                "strategy": "unresolved",
                "status": "needs_confirmation",
            }
            oral.fields, oral.chat_source_hash = changed, digest(
                {"scope_review_test": True}
            )
            row = reconcile(session, oral)
            self.assertEqual(row.data["owner"], owner)
            self.assertTrue(any("指派范围" in i for i in row.data["issues"]))
            from app.services.task_bridge import plan_oral_sync
            from app.models.sync_operation import SyncOperation

            plan_oral_sync(session, oral, self.settings)
            self.assertIsNone(
                session.scalar(
                    select(SyncOperation).where(SyncOperation.subject_id == oral.id)
                )
            )

    def setUp(self):
        super().setUp()
        with self.factory() as session:
            self.identifier = session.scalar(select(OralTask.id))

    def payload(self, action, **kwargs):
        with self.factory() as session:
            oral = session.get(OralTask, self.identifier)
            row = session.get(TaskWorkflow, self.identifier)
            remote = (
                session.get(ProjectTask, (self.scope, oral.remote_record_id))
                if oral.remote_record_id
                else None
            )
            return DecisionInput(
                request_id=uuid4(),
                expected_revision=row.revision,
                source_hash=oral.chat_source_hash,
                table_version=remote.version if remote else None,
                action=action,
                reason="隔离数据库验收任务状态边界，不发送外部消息",
                **kwargs,
            )

    def act(self, action, **kwargs):
        return decide(
            self.identifier,
            self.payload(action, **kwargs),
            session_factory=self.factory,
        )

    def introduce_goal_dispute(self, *, unclear_progress=False):
        """本地重放真实提议和原话，构造第二种解释，触发正常 reconcile。"""
        with self.factory.begin() as session:
            oral = session.get(OralTask, self.identifier)
            previous = oral.fields["goal"]
            quote = oral.fields["declaration"]["quote"]
            candidate = f"{previous}（群内原话：{quote}）"
            fields = {**oral.fields, "goal": candidate}
            if unclear_progress:
                fields.update(reported_status="unclear", status_evidence=None)
            oral.fields = fields
            oral.chat_source_hash = digest(
                {"previous": oral.chat_source_hash, "proposal": fields}
            )
            reconcile(session, oral)
            return previous, candidate

    def test_progress_confirmation_keeps_goal_dispute_and_holds_write(self):
        from app.models.sync_operation import SyncOperation
        from app.services.task_bridge import plan_oral_sync

        _, candidate = self.introduce_goal_dispute(unclear_progress=True)
        self.act("confirm_progress", progress="in_progress")
        with self.factory.begin() as session:
            oral = session.get(OralTask, self.identifier)
            row = session.get(TaskWorkflow, self.identifier)
            workflow = view(row, oral)
            self.assertIn("confirm_goal", workflow["actions"])
            self.assertEqual(workflow["goal_review"]["proposed_goal"], candidate)
            self.assertTrue(any("目标" in i for i in workflow["issues"]))
            plan_oral_sync(session, oral, self.settings)
            self.assertIsNone(
                session.scalar(
                    select(SyncOperation).where(
                        SyncOperation.subject_id == self.identifier
                    )
                )
            )

    def test_previous_sync_success_does_not_hide_new_goal_review(self):
        self.introduce_goal_dispute()
        with self.factory.begin() as session:
            oral = session.get(OralTask, self.identifier)
            oral.sync_state = "synced"
            row = session.get(TaskWorkflow, self.identifier)
            self.assertTrue(view(row, oral)["sync_blocked_by_review"])
            oral.sync_state = "conflict"
            self.assertFalse(view(row, oral)["sync_blocked_by_review"])

    def test_same_messages_reinterpreted_after_confirmation_preserve_human_goal(self):
        previous, candidate = self.introduce_goal_dispute()
        self.act("confirm_goal", goal=candidate)
        with self.factory.begin() as session:
            oral = session.get(OralTask, self.identifier)
            row = session.get(TaskWorkflow, self.identifier)
            before = row.revision
            oral.fields = {**oral.fields, "goal": previous}
            reconcile(session, oral)
            review = view(row, oral)["goal_review"]
            self.assertEqual(review["proposed_goal"], previous)
            self.assertEqual(review["previously_confirmed"], candidate)
            self.assertEqual(row.revision, before + 1)
            reconcile(session, oral)
            self.assertEqual(row.revision, before + 1)

    def test_confirm_goal_changes_only_goal_and_is_idempotent(self):
        _, candidate = self.introduce_goal_dispute(unclear_progress=True)
        with self.factory() as session:
            row = session.get(TaskWorkflow, self.identifier)
            other_issues = [i for i in row.data["issues"] if "目标" not in i]
            state, owner = row.state, row.data.get("owner")
            self.assertTrue(other_issues)
        payload = self.payload("confirm_goal", goal=candidate)
        first = decide(self.identifier, payload, session_factory=self.factory)
        again = decide(self.identifier, payload, session_factory=self.factory)
        self.assertFalse(first["reused"])
        self.assertTrue(again["reused"])
        self.assertEqual(first["decision"], again["decision"])
        with self.factory() as session:
            row = session.get(TaskWorkflow, self.identifier)
            oral = session.get(OralTask, self.identifier)
            self.assertEqual(row.data["confirmed_goal"], candidate)
            self.assertEqual(row.data["issues"], other_issues)
            self.assertEqual(row.state, state)
            self.assertEqual(row.data.get("owner"), owner)
            self.assertIn(candidate, projection(oral, row)["说明"])
            event = session.scalars(select(TaskDecision)).one()
            self.assertEqual(event.action, "confirm_goal")
            self.assertEqual(event.after["confirmed_goal"], candidate)
            self.assertNotEqual(event.before.get("confirmed_goal"), candidate)

    def test_different_or_stale_goal_cannot_change_workflow(self):
        previous, candidate = self.introduce_goal_dispute()
        payload = self.payload("confirm_goal", goal=candidate)
        with self.assertRaises(BoardProblem) as conflict:
            decide(
                self.identifier,
                payload.model_copy(update={"goal": previous}),
                session_factory=self.factory,
            )
        self.assertEqual(conflict.exception.status, 409)
        self.act("confirm_progress", progress="blocked")
        with self.assertRaises(BoardProblem) as stale:
            decide(self.identifier, payload, session_factory=self.factory)
        self.assertEqual(stale.exception.code, "TASK_CHANGED")
        with self.factory() as session:
            self.assertEqual(
                session.scalar(
                    select(func.count())
                    .select_from(TaskDecision)
                    .where(TaskDecision.action == "confirm_goal")
                ),
                0,
            )
            self.assertNotEqual(
                session.get(TaskWorkflow, self.identifier).data.get("confirmed_goal"),
                candidate,
            )

    def test_retracted_evidence_blocks_goal_confirmation(self):
        _, candidate = self.introduce_goal_dispute()
        payload = self.payload("confirm_goal", goal=candidate)

        def current_workflow():
            items = list_workflows(session_factory=self.factory)
            return next(
                item["workflow"] for item in items if item["id"] == str(self.identifier)
            )

        current = current_workflow()
        self.assertTrue(current["goal_review"]["evidence"])
        self.assertIn("confirm_goal", current["actions"])
        with self.factory.begin() as session:
            session.get(
                FeishuMessage, (self.settings.app_id, self.message_id)
            ).deleted = True
        with self.assertRaises(BoardProblem) as stale:
            decide(self.identifier, payload, session_factory=self.factory)
        self.assertEqual(stale.exception.code, "TASK_EVIDENCE_CHANGED")
        after_retraction = current_workflow()
        self.assertEqual(after_retraction["actions"], [])
        self.assertEqual(after_retraction["goal_review"]["evidence"], [])
        with self.factory() as session:
            self.assertEqual(
                session.scalar(select(func.count()).select_from(TaskDecision)), 0
            )

    def test_goal_requires_explicit_current_proposal_and_single_resolution(self):
        _, candidate = self.introduce_goal_dispute()
        with self.assertRaises(ValidationError):
            self.payload("confirm_goal")
        self.act("confirm_goal", goal=candidate)
        with self.assertRaises(BoardProblem) as conflict:
            self.act("confirm_goal", goal=candidate)
        self.assertEqual(conflict.exception.code, "GOAL_NOT_PENDING")

    def plan(self):
        self.act("update_plan", owner="隔离验证负责人", due_date="2026-12-31")

    def test_completion_requires_submission_and_acceptance(self):
        self.plan()
        with self.assertRaises(BoardProblem) as caught:
            self.act("accept")
        self.assertEqual(caught.exception.code, "NOT_AWAITING_ACCEPTANCE")
        self.assertEqual(
            self.act(
                "submit_completion", completion="真实历史消息的本地重放结果已核对"
            )["decision"]["state"],
            "awaiting_acceptance",
        )
        with self.factory() as session:
            oral = session.get(OralTask, self.identifier)
            row = session.get(TaskWorkflow, self.identifier)
            self.assertEqual(projection(oral, row)["状态"], "待验收")
        self.assertEqual(self.act("accept")["decision"]["state"], "completed")

    def test_missing_plan_blocks_acceptance(self):
        self.act("submit_completion", completion="隔离测试中提交的验收结果")
        with self.assertRaises(BoardProblem) as caught:
            self.act("accept")
        self.assertEqual(caught.exception.code, "ACCEPTANCE_INCOMPLETE")

    def test_return_then_resubmit_preserves_history(self):
        self.plan()
        self.act("submit_completion", completion="首轮隔离验收交付说明")
        self.assertEqual(self.act("return")["decision"]["state"], "in_progress")
        self.act("submit_completion", completion="返工后的隔离验收交付说明")
        self.act("accept")
        with self.factory() as session:
            events = session.scalars(
                select(TaskDecision).order_by(TaskDecision.revision)
            ).all()
            self.assertEqual(
                [e.action for e in events],
                [
                    "update_plan",
                    "submit_completion",
                    "return",
                    "submit_completion",
                    "accept",
                ],
            )
            self.assertEqual(events[2].before["completion"], "首轮隔离验收交付说明")

    def test_duplicate_request_reuses_decision(self):
        payload = self.payload(
            "update_plan", owner="隔离验证负责人", due_date="2026-12-31"
        )
        first = decide(self.identifier, payload, session_factory=self.factory)
        second = decide(self.identifier, payload, session_factory=self.factory)
        self.assertTrue(second["reused"])
        self.assertEqual(first["decision"], second["decision"])
        with self.factory() as session:
            self.assertEqual(
                session.scalar(select(func.count()).select_from(TaskDecision)), 1
            )

    def test_same_request_id_different_payload_rejected(self):
        payload = self.payload("cancel")
        decide(self.identifier, payload, session_factory=self.factory)
        with self.assertRaises(BoardProblem) as caught:
            decide(
                self.identifier,
                payload.model_copy(update={"reason": "不同的取消理由不得复用请求标识"}),
                session_factory=self.factory,
            )
        self.assertEqual(caught.exception.code, "IDEMPOTENCY_CONFLICT")

    def test_parallel_decisions_only_one_wins(self):
        payload = self.payload("confirm_progress", progress="blocked")

        def action(_):
            try:
                decide(
                    self.identifier,
                    payload.model_copy(update={"request_id": uuid4()}),
                    session_factory=self.factory,
                )
                return "saved"
            except BoardProblem as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(action, range(4)))
        self.assertEqual(results.count("saved"), 1)
        self.assertEqual(results.count("TASK_CHANGED"), 3)

    def test_closed_task_must_reopen(self):
        self.act("cancel")
        with self.assertRaises(BoardProblem) as caught:
            self.act("confirm_progress", progress="in_progress")
        self.assertEqual(caught.exception.code, "TASK_CLOSED")
        self.assertEqual(self.act("reopen")["decision"]["state"], "in_progress")

    def test_pending_external_write_blocks_human_decision(self):
        payload = self.payload("cancel")
        with self.factory.begin() as session:
            session.get(OralTask, self.identifier).pending_key = "in-flight-boundary"
        with self.assertRaises(BoardProblem) as caught:
            decide(self.identifier, payload, session_factory=self.factory)
        self.assertEqual(caught.exception.code, "TASK_NOT_WRITABLE")

    def test_unknown_progress_never_becomes_planned(self):
        with self.factory.begin() as session:
            oral = session.get(OralTask, self.identifier)
            oral.fields = {
                **oral.fields,
                "reported_status": "unclear",
                "status_evidence": None,
            }
            oral.chat_source_hash = digest("unknown-progress-boundary")
            row = reconcile(session, oral)
            self.assertNotEqual(row.state, "planned")
            self.assertTrue(row.data["issues"])

    def test_model_reports_completion_waits_for_acceptance(self):
        with self.factory.begin() as session:
            oral = session.get(OralTask, self.identifier)
            oral.fields = {
                **oral.fields,
                "reported_status": "completed",
                "completion": {
                    "value": "隔离状态机输入边界",
                    "evidence": oral.fields["status_evidence"],
                },
            }
            oral.chat_source_hash = digest("completion-boundary")
            row = reconcile(session, oral)
            self.assertEqual(row.state, "awaiting_acceptance")
            self.assertEqual(projection(oral, row)["状态"], "待验收")

    def test_same_source_reinterpretation_cannot_undo_human_decision(self):
        self.act("cancel")
        with self.factory.begin() as session:
            oral = session.get(OralTask, self.identifier)
            oral.fields = {**oral.fields, "goal": "同一原文产生另一种措辞"}
            self.assertEqual(reconcile(session, oral).state, "cancelled")

    def test_changed_plan_preserves_human_value_and_requires_resolution(self):
        self.plan()
        with self.factory.begin() as session:
            oral = session.get(OralTask, self.identifier)
            oral.fields = {
                **oral.fields,
                "assignee": {
                    "value": "另一个负责人",
                    "evidence": oral.fields["status_evidence"],
                },
            }
            oral.chat_source_hash = digest("new-assignee-boundary")
            row = reconcile(session, oral)
            self.assertEqual(row.data["owner"], "隔离验证负责人")
            self.assertTrue(row.data["issues"])

    def test_external_table_owner_change_reconciles_and_audits(self):
        with self.factory.begin() as session:
            oral = session.get(OralTask, self.identifier)
            oral.remote_record_id = self.record_id
            change = TaskChange(
                scope=self.scope,
                record_id=self.record_id,
                version=999,
                kind="updated",
                before={
                    "负责人": session.get(TaskWorkflow, self.identifier).data.get(
                        "owner"
                    )
                    or ""
                },
                after={"负责人": "隔离表格负责人"},
                changed_fields=["负责人"],
            )
            apply_table_change(session, change)
            session.flush()
            apply_table_change(session, change)
            row = session.get(TaskWorkflow, self.identifier)
            self.assertEqual(row.data["owner"], "隔离表格负责人")
            self.assertEqual(
                session.scalar(select(func.count()).select_from(TaskDecision)), 1
            )

    def test_invalid_date_is_validation_error(self):
        with self.assertRaises(ValidationError):
            self.payload("update_plan", owner="隔离验证负责人", due_date="2026-02-30")

    def test_unrelated_fields_are_not_silently_ignored(self):
        with self.assertRaises(ValidationError):
            self.payload("cancel", owner="不应被忽略的负责人")

    def test_stale_table_revision_rejected(self):
        with self.factory.begin() as session:
            session.get(OralTask, self.identifier).remote_record_id = self.record_id
        payload = self.payload("confirm_progress", progress="blocked")
        with self.assertRaises(BoardProblem) as caught:
            decide(
                self.identifier,
                payload.model_copy(update={"table_version": payload.table_version + 1}),
                session_factory=self.factory,
            )
        self.assertEqual(caught.exception.code, "TASK_CHANGED")

    def test_rejected_completion_is_not_resubmitted_by_same_model_result(self):
        with self.factory.begin() as session:
            oral = session.get(OralTask, self.identifier)
            row = session.get(TaskWorkflow, self.identifier)
            row.state = "awaiting_acceptance"
            row.data = {**row.data, "completion": "隔离验收边界中的交付结果"}
        self.act("return")
        with self.factory.begin() as session:
            oral = session.get(OralTask, self.identifier)
            self.assertEqual(reconcile(session, oral).state, "in_progress")

    def test_unrelated_table_update_does_not_block_decision(self):
        with self.factory.begin() as session:
            task = session.get(ProjectTask, (self.scope, self.record_id))
            task.fields = {**task.fields, "负责人": "其他表格任务的新负责人"}
            task.version += 1
        self.assertEqual(
            self.act("confirm_progress", progress="in_progress")["decision"]["state"],
            "in_progress",
        )

    def test_message_retraction_blocks_decision(self):
        payload = self.payload("cancel")
        with self.factory.begin() as session:
            session.get(
                FeishuMessage, (self.settings.app_id, self.message_id)
            ).deleted = True
        with self.assertRaises(BoardProblem) as caught:
            decide(self.identifier, payload, session_factory=self.factory)
        self.assertEqual(caught.exception.code, "TASK_EVIDENCE_CHANGED")
