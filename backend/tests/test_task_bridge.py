"""纯合并边界 + 真实 PostgreSQL 并发；不替换飞书或模型客户端。"""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest import TestCase
from uuid import uuid4
from sqlalchemy import select, func
from app.models.topic import OralTask
from app.models.sync_operation import SyncOperation, SyncBridge
from app.models.task_sync import ProjectTask, TaskChange
from app.models.run import Run
from app.repositories.topics import publish_topics
from app.repositories.analysis_reviews import digest
from app.services.task_bridge import (
    three_way_merge,
    add_operation,
    claim_operation,
    finish_operation,
    reserve_external_write,
    plan_oral_sync,
    resolve_conflict,
    ConflictResolution,
    observe_table_changes,
    queue_decision_notice,
    validate_task_notice,
)
from app.services.project_board import BoardProblem
from app.services.task_lifecycle import DecisionInput, decide, projection
from app.models.task_workflow import TaskWorkflow
from tests.conversation_fixture import ConversationFixture


class MergeTests(TestCase):
    def test_independent_changes_preserve_table_fields(self):
        base = {"状态": "待开始", "负责人": "甲"}
        self.assertEqual(
            three_way_merge(
                base, base, {**base, "状态": "进行中"}, {**base, "负责人": "乙"}
            ),
            ({"状态": "进行中"}, {}),
        )

    def test_same_field_competing_changes_stop(self):
        patch, conflicts = three_way_merge(
            {"状态": "待开始"},
            {"状态": "待开始"},
            {"状态": "进行中"},
            {"状态": "已完成"},
        )
        self.assertFalse(patch)
        self.assertEqual(conflicts["状态"]["table"], "已完成")

    def test_same_result_is_idempotent(self):
        self.assertEqual(
            three_way_merge(
                {"状态": "待开始"},
                {"状态": "待开始"},
                {"状态": "进行中"},
                {"状态": "进行中"},
            ),
            ({}, {}),
        )

    def test_manual_append_survives_chat_update(self):
        self.assertEqual(
            three_way_merge(
                {"说明": "自动旧\n人工补充"},
                {"说明": "自动旧"},
                {"说明": "自动新"},
                {"说明": "自动旧\n人工补充"},
            ),
            ({"说明": "自动新\n人工补充"}, {}),
        )

    def test_manual_interior_edit_is_conflict_even_after_observation(self):
        remote = {"说明": "人工改了自动段"}
        patch, conflicts = three_way_merge(
            remote, {"说明": "自动旧"}, {"说明": "自动新"}, remote
        )
        self.assertFalse(patch)
        self.assertIn("说明", conflicts)


class BridgeTests(ConversationFixture):
    def prepare_verified_decision(self):
        with self.factory.begin() as session:
            oral = session.scalar(select(OralTask))
            remote = session.get(ProjectTask, (self.scope, self.record_id))
            oral.remote_record_id = self.record_id
            workflow = session.get(TaskWorkflow, oral.id)
            identifier = oral.id
            payload = DecisionInput(
                action="update_plan",
                owner="隔离回归负责人",
                due_date="2026-12-31",
                reason="核验通知仅引用当前版本的人工决定",
                request_id=uuid4(),
                expected_revision=workflow.revision,
                source_hash=oral.chat_source_hash,
                table_version=remote.version,
            )
        decide(identifier, payload, session_factory=self.factory)
        with self.factory.begin() as session:
            oral = session.get(OralTask, identifier)
            workflow = session.get(TaskWorkflow, identifier)
            oral.sync_state = "synced"
            oral.base_fields = deepcopy(
                session.get(ProjectTask, (self.scope, self.record_id)).fields
            )
            oral.applied_chat_hash = oral.chat_source_hash
            self.assertFalse(workflow.data.get("issues"))
            queue_decision_notice(session, oral, workflow)
        return identifier, claim_operation(session_factory=self.factory)

    def test_decision_revision_and_legacy_hash_rechecked_before_send(self):
        identifier, op = self.prepare_verified_decision()
        with self.factory.begin() as session:
            oral = session.get(OralTask, identifier)
            self.assertEqual(
                validate_task_notice(session, op, self.settings), oral.base_fields
            )
            legacy = deepcopy(op)
            del legacy["payload"]["chat_hash"]
            self.assertEqual(
                validate_task_notice(session, legacy, self.settings), oral.base_fields
            )
            changed_payload = [
                ("revision", op["payload"]["revision"] + 1),
                ("chat_hash", "obsolete"),
            ]
            for key, value in changed_payload:
                with self.subTest(key=key), self.assertRaises(BoardProblem):
                    validate_task_notice(
                        session,
                        dict(op, payload={**op["payload"], key: value}),
                        self.settings,
                    )
            for key in ("record_id", "scope", "chat_id"):
                with self.subTest(key=key), self.assertRaises(BoardProblem):
                    validate_task_notice(session, {**op, key: "other"}, self.settings)
            oral.sync_state = "conflict"
            with self.assertRaises(BoardProblem):
                validate_task_notice(session, op, self.settings)

    def test_unresolved_goal_blocks_existing_notices_and_new_queue(self):
        identifier, op = self.prepare_verified_decision()
        with self.factory.begin() as session:
            oral = session.get(OralTask, identifier)
            workflow = session.get(TaskWorkflow, identifier)
            workflow.data = {**workflow.data, "issues": ["任务目标的两种解释尚未核实"]}
            # 移除已领取的隔离账本记录，验证生产入队入口不会再生成它。
            session.delete(session.get(SyncOperation, op["key"]))
            session.flush()
            queue_decision_notice(session, oral, workflow)
            self.assertEqual(
                session.scalar(select(func.count()).select_from(SyncOperation)), 0
            )
            for field in ("task_id", "publication_task_id"):
                stale = {**op["payload"], field: str(identifier)}
                with self.subTest(field=field), self.assertRaises(BoardProblem):
                    validate_task_notice(
                        session, {**op, "payload": stale}, self.settings
                    )

    def test_late_receipt_preserves_new_pending_write(self):
        with self.factory.begin() as session:
            oral = session.scalar(select(OralTask))
            plan_oral_sync(session, oral, self.settings)
            identifier = oral.id
        old = claim_operation(session_factory=self.factory)
        with self.factory.begin() as session:
            oral = session.get(OralTask, identifier)
            oral.pending_key = "new-write"
            oral.sync_state = "queued"
        finish_operation(
            old, state="superseded", error="CHAT_CHANGED", session_factory=self.factory
        )
        with self.factory() as session:
            oral = session.get(OralTask, identifier)
            self.assertEqual(
                (oral.pending_key, oral.sync_state), ("new-write", "queued")
            )
            self.assertEqual(session.get(SyncOperation, old["key"]).state, "superseded")

    def enqueue(self):
        with self.factory.begin() as session:
            add_operation(
                session,
                key="boundary-operation",
                scope=self.scope,
                chat=self.chat,
                kind="notify_chat",
                payload={"text": "隔离数据库中的发送意图，不向飞书发送"},
            )

    def test_concurrent_claim_has_one_sender(self):
        self.enqueue()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(
                    lambda _: claim_operation(session_factory=self.factory), range(4)
                )
            )
        self.assertEqual(sum(r is not None for r in results), 1)
        self.assertTrue(next(r for r in results if r)["may_send"])

    def test_interrupted_send_reconciles_without_resend(self):
        self.enqueue()
        first = claim_operation(session_factory=self.factory)
        self.assertTrue(reserve_external_write(first, session_factory=self.factory))
        with self.factory.begin() as session:
            session.get(SyncOperation, first["key"]).next_attempt_at = datetime.now(
                timezone.utc
            ) - timedelta(seconds=1)
        recovered = claim_operation(session_factory=self.factory)
        self.assertFalse(recovered["may_send"])
        self.assertEqual(first["client_token"], recovered["client_token"])
        finish_operation(
            recovered,
            state="succeeded",
            message_id="verified-result",
            session_factory=self.factory,
        )
        finish_operation(
            first,
            state="needs_confirmation",
            error="late-timeout",
            session_factory=self.factory,
        )
        with self.factory() as session:
            self.assertEqual(
                session.get(SyncOperation, first["key"]).state, "succeeded"
            )

    def test_same_key_reused_discards_stale_error_and_stale_success(self):
        self.enqueue()
        first = claim_operation(session_factory=self.factory)
        with self.factory.begin() as session:
            session.get(SyncOperation, first["key"]).next_attempt_at = datetime.now(
                timezone.utc
            ) - timedelta(seconds=1)
        recovery = claim_operation(session_factory=self.factory)
        self.assertTrue(recovery["may_send"])
        self.assertFalse(reserve_external_write(first, session_factory=self.factory))
        finish_operation(
            recovery,
            state="superseded",
            error="SOURCE_CHANGED",
            session_factory=self.factory,
        )
        self.enqueue()
        current = claim_operation(session_factory=self.factory)
        self.assertGreater(current["attempts"], recovery["attempts"])
        self.assertEqual(first["client_token"], current["client_token"])
        self.assertTrue(reserve_external_write(current, session_factory=self.factory))
        # 旧领取的延迟失败和延迟成功都不能替这一代决定结果。
        finish_operation(
            recovery,
            state="needs_confirmation",
            error="LATE",
            session_factory=self.factory,
        )
        finish_operation(
            first,
            state="succeeded",
            message_id="stale-receipt",
            session_factory=self.factory,
        )
        with self.factory() as session:
            row = session.get(SyncOperation, current["key"])
            self.assertEqual(
                (row.state, row.message_id, row.error_code), ("sending", None, None)
            )
        finish_operation(
            current,
            state="succeeded",
            message_id="current-receipt",
            session_factory=self.factory,
        )
        finish_operation(
            current,
            state="needs_confirmation",
            error="DUPLICATE",
            session_factory=self.factory,
        )
        with self.factory() as session:
            row = session.get(SyncOperation, current["key"])
            self.assertEqual(
                (row.state, row.message_id, row.error_code),
                ("succeeded", "current-receipt", None),
            )

    def test_concurrent_planning_creates_one_intent(self):
        def plan(_):
            with self.factory.begin() as session:
                oral = session.scalar(select(OralTask).with_for_update())
                plan_oral_sync(session, oral, self.settings)

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(plan, range(4)))
        with self.factory() as session:
            self.assertEqual(
                session.scalar(select(func.count()).select_from(SyncOperation)), 1
            )

    def prepare_conflict(self):
        with self.factory.begin() as session:
            oral = session.scalar(select(OralTask))
            remote = session.get(ProjectTask, (self.scope, self.record_id))
            remote.fields = {**remote.fields, "状态": "已完成"}
            oral.remote_record_id = remote.record_id
            oral.sync_state = "conflict"
            oral.desired_fields = {**remote.fields, "状态": "进行中"}
            oral.applied_chat_fields = {**remote.fields, "状态": "待开始"}
            oral.conflicts = {
                "fields": {
                    "状态": {"base": "待开始", "chat": "进行中", "table": "已完成"}
                },
                "remote": deepcopy(remote.fields),
            }
            return oral.id, digest(oral.conflicts)

    def test_conflict_resolution_preserves_table_choice(self):
        identifier, revision = self.prepare_conflict()
        result = resolve_conflict(
            identifier,
            ConflictResolution(
                expected_conflict_hash=revision,
                choice="table",
                reason="保留真实表格当前状态",
            ),
            session_factory=self.factory,
        )
        self.assertEqual(result["sync_state"], "synced")
        with self.factory() as session:
            oral = session.get(OralTask, identifier)
            self.assertEqual(
                session.get(TaskWorkflow, oral.id).state,
                "awaiting_acceptance",
                "保留表格已完成，不代表平台验收通过",
            )
            self.assertEqual(
                three_way_merge(
                    oral.base_fields,
                    oral.applied_chat_fields,
                    projection(oral, session.get(TaskWorkflow, oral.id)),
                    oral.base_fields,
                ),
                ({}, {}),
            )

    def test_conflict_resolution_chat_choice_does_not_reconflict(self):
        identifier, revision = self.prepare_conflict()
        resolve_conflict(
            identifier,
            ConflictResolution(
                expected_conflict_hash=revision,
                choice="chat",
                reason="人工明确采用群内最新进展",
            ),
            session_factory=self.factory,
        )
        with self.factory() as session:
            oral = session.get(OralTask, identifier)
            self.assertEqual(
                three_way_merge(
                    oral.base_fields,
                    oral.applied_chat_fields,
                    oral.desired_fields,
                    oral.base_fields,
                ),
                ({"状态": "进行中"}, {}),
            )

    def test_stale_conflict_resolution_is_rejected(self):
        identifier, revision = self.prepare_conflict()
        with self.factory.begin() as session:
            remote = session.get(ProjectTask, (self.scope, self.record_id))
            remote.fields = {**remote.fields, "状态": "受阻"}
        with self.assertRaises(BoardProblem) as caught:
            resolve_conflict(
                identifier,
                ConflictResolution(
                    expected_conflict_hash=revision,
                    choice="chat",
                    reason="旧页面提交应当被拒绝",
                ),
                session_factory=self.factory,
            )
        self.assertEqual(caught.exception.code, "SOURCE_CHANGED")

    def test_existing_board_identifier_survives_new_chat_source(self):
        with self.factory.begin() as session:
            oral = session.scalar(select(OralTask))
            oral.base_fields = {"任务编号": self.task_code}
            oral.remote_record_id = self.record_id
            oral.chat_source_hash = "force-new-source"
            publish_topics(session, session.get(Run, self.run_data["id"]))
            self.assertEqual(oral.desired_fields["任务编号"], self.task_code)

    def test_collector_sees_create_before_sender_saves_record_id(self):
        with self.factory.begin() as session:
            change = session.scalar(
                select(TaskChange).where(
                    TaskChange.kind == "created",
                    TaskChange.after["任务编号"].as_string().like("ORAL-%"),
                )
            )
            self.assertIsNotNone(change, "需要真实口头建表观测记录")
            session.add(SyncBridge(scope=self.scope, last_change_id=change.id - 1))
            add_operation(
                session,
                key="create-response-lost",
                scope=self.scope,
                chat=self.chat,
                kind="create_task",
                payload={"fields": deepcopy(change.after)},
                state="sending",
            )
            operation = session.get(SyncOperation, "create-response-lost")
            operation.attempted_at = change.observed_at - timedelta(seconds=1)
            session.flush()
            observe_table_changes(session, self.scope, self.settings)
            self.assertEqual(operation.observed_change_id, change.id)
            self.assertEqual(operation.record_id, change.record_id)
            self.assertIsNone(
                session.get(
                    SyncOperation, "table-event:" + self.scope + ":" + str(change.id)
                )
            )
            count = session.scalar(select(func.count()).select_from(SyncOperation))
            self.assertGreaterEqual(
                count, 3, "后续真实编辑和恢复不能被同一个旧写入吞掉"
            )
            observe_table_changes(session, self.scope, self.settings)
            self.assertEqual(
                count, session.scalar(select(func.count()).select_from(SyncOperation))
            )
