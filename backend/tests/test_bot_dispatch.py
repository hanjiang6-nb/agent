"""真实飞书只读查询、真实消息回放与 PostgreSQL 边界；不替换外部客户端。"""

import json
import time
from copy import deepcopy
from sqlalchemy import select, func
from app.integrations.feishu.client import FeishuClient
from app.integrations.feishu.events import ingest_message
from app.models.feishu import FeishuMessage
from app.models.bot_receiver import BotReceiver
from app.models.topic import OralTask
from app.models.task_workflow import TaskWorkflow
from app.models.sync_operation import SyncOperation
from app.models.run import Run
from app.services.task_evidence import require_current_task_evidence
from app.services.bot_receivers import (
    verify_mention,
    registered_bots,
    receiver_policy,
    observed_mentions,
    register_receiver,
    ReceiverInput,
)
from app.services.bot_dispatch import (
    matches_outgoing,
    queue_bot_dispatch,
    dispatch_view,
)
from app.services.project_board import BoardProblem
from tests.conversation_fixture import ConversationFixture


class BotDispatchTests(ConversationFixture):
    def test_historical_result_cannot_bypass_current_dispatch_policy(self):
        with self.factory.begin() as session:
            oral = session.scalar(select(OralTask))
            run = session.get(Run, oral.current_run_id)
            original = deepcopy(run.input_data)
            require_current_task_evidence(session, oral, self.settings)
            for field in ("publisher_policy", "receiver_policy"):
                with self.subTest(field=field):
                    run.input_data = {**original, field: ["outdated_policy"]}
                    session.flush()
                    with self.assertRaises(BoardProblem) as caught:
                        require_current_task_evidence(session, oral, self.settings)
                    self.assertEqual(caught.exception.code, "TASK_EVIDENCE_CHANGED")
            run.input_data = original

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        client = FeishuClient(cls.settings)
        try:
            cls.actual = list(
                client.messages(
                    cls.chat, int(time.time()) - 30 * 86400, int(time.time())
                )
            )
            cls.bot = client.bot_info()
        finally:
            client.close()
        assert cls.actual, "需要已授权群的真实历史，不使用模拟输入"

    def test_real_message_mentions_roundtrip_and_dedup(self):
        actual = next(
            m
            for m in self.actual
            if not m.get("deleted")
            and m.get("msg_type") == "text"
            and m.get("mentions")
        )
        ingest_message(
            actual,
            self.settings,
            requested_chat_id=self.chat,
            session_factory=self.factory,
        )
        self.assertEqual(
            ingest_message(
                actual,
                self.settings,
                requested_chat_id=self.chat,
                session_factory=self.factory,
            ),
            "duplicate_observation",
        )
        with self.factory() as session:
            row = session.get(
                FeishuMessage, (self.settings.app_id, actual["message_id"])
            )
            expected = [
                {
                    k: m.get(k, "open_id" if k == "id_type" else None)
                    for k in ("key", "id", "id_type", "name")
                }
                for m in actual.get("mentions", [])
            ]
            self.assertEqual(row.mentions, expected)

    def test_actual_mention_registers_and_retraction_invalidates_identity(self):
        actual = next(
            m for m in self.actual if m.get("mentions") and not m.get("deleted")
        )
        mention = actual["mentions"][0]
        result = register_receiver(
            self.chat,
            mention["id"],
            ReceiverInput(
                expected_revision=0,
                enabled=True,
                evidence_message_id=actual["message_id"],
                reason="真实 @ 身份的隔离数据库验证，不发送消息",
            ),
            session_factory=self.factory,
        )
        self.assertEqual(result["name"], mention["name"])
        with self.factory.begin() as session:
            registered = registered_bots(session, self.settings.app_id, self.chat)
            self.assertEqual(registered[0]["id"], mention["id"])
            self.assertEqual(registered[0]["transport"], "group_mention")
            session.get(
                FeishuMessage, (self.settings.app_id, actual["message_id"])
            ).deleted = True
            session.flush()
            self.assertEqual(
                registered_bots(session, self.settings.app_id, self.chat), []
            )

    def test_real_plain_text_cannot_prove_a_bot_identity(self):
        actual = next(
            m
            for m in self.actual
            if m.get("sender", {}).get("sender_type") == "user"
            and not m.get("mentions")
            and not m.get("deleted")
        )
        client = FeishuClient(self.settings)
        try:
            with self.assertRaises(BoardProblem) as caught:
                verify_mention(client, self.chat, actual["message_id"], self.bot["id"])
            self.assertEqual(caught.exception.code, "MENTION_NOT_FOUND")
            with self.assertRaises(BoardProblem):
                verify_mention(
                    client,
                    "outside_authorized_chat",
                    actual["message_id"],
                    self.bot["id"],
                )
        finally:
            client.close()

    def test_registration_without_matching_evidence_cannot_be_used(self):
        with self.factory.begin() as session:
            session.add(
                BotReceiver(
                    app_id=self.settings.app_id,
                    chat_id=self.chat,
                    open_id=self.bot["id"],
                    revision=1,
                    enabled=True,
                    data={"name": self.bot["name"], "message_id": self.message_id},
                )
            )
        with self.factory() as session:
            self.assertEqual(
                registered_bots(session, self.settings.app_id, self.chat), []
            )
            self.assertEqual(
                receiver_policy(
                    session, self.settings.app_id, "outside_authorized_chat"
                ),
                [],
            )

    def test_receiver_revocation_changes_policy(self):
        with self.factory.begin() as session:
            row = BotReceiver(
                app_id=self.settings.app_id,
                chat_id=self.chat,
                open_id=self.bot["id"],
                revision=1,
                enabled=True,
                data={},
            )
            session.add(row)
            session.flush()
            before = receiver_policy(session, self.settings.app_id, self.chat)
            row.enabled = False
            row.revision = 2
            session.flush()
            after = receiver_policy(session, self.settings.app_id, self.chat)
            self.assertNotEqual(before, after)
            self.assertFalse(after[0]["enabled"])

    def test_disable_does_not_require_a_live_source_message(self):
        with self.factory.begin() as session:
            session.add(
                BotReceiver(
                    app_id=self.settings.app_id,
                    chat_id=self.chat,
                    open_id=self.bot["id"],
                    revision=1,
                    enabled=True,
                    data={
                        "name": self.bot["name"],
                        "message_id": self.message_id,
                        "transport": "group_mention",
                    },
                )
            )
            session.get(
                FeishuMessage, (self.settings.app_id, self.message_id)
            ).deleted = True
        result = register_receiver(
            self.chat,
            self.bot["id"],
            ReceiverInput(
                expected_revision=1,
                enabled=False,
                evidence_message_id=self.message_id,
                reason="撤回来源后仍可停用接收方",
            ),
            session_factory=self.factory,
        )
        self.assertFalse(result["enabled"])
        self.assertEqual(result["revision"], 2)
        with self.assertRaises(BoardProblem):
            register_receiver(
                self.chat,
                self.bot["id"],
                ReceiverInput(
                    expected_revision=1,
                    enabled=False,
                    evidence_message_id=self.message_id,
                    reason="旧版本不能覆盖新登记",
                ),
                session_factory=self.factory,
            )

    def test_real_outgoing_verification_rejects_wrong_sender(self):
        actual = next(
            m
            for m in self.actual
            if m.get("sender", {}).get("id") == self.settings.app_id
        )
        payload = {"text": json.loads(actual["body"]["content"])["text"]}
        self.assertTrue(matches_outgoing(actual, payload, self.settings.app_id))
        self.assertFalse(matches_outgoing(actual, payload, "different_application"))
        self.assertFalse(
            matches_outgoing(
                actual, {"text": payload["text"] + " changed"}, self.settings.app_id
            )
        )

    def test_one_dispatch_intent_and_delivery_is_not_acceptance(self):
        # 仅测试内部账本投影，使用真实机器人身份；不声称该身份通过接收登记，也不发消息。
        with self.factory.begin() as session:
            oral = session.scalar(select(OralTask))
            workflow = session.get(TaskWorkflow, oral.id)
            assignment = {
                "person": self.bot,
                "evidence": oral.fields.get("declaration"),
            }
            for _ in range(3):
                queue_bot_dispatch(session, oral, workflow, assignment)
            session.flush()
            rows = session.scalars(
                select(SyncOperation).where(SyncOperation.key.like("bot-dispatch:%"))
            ).all()
            self.assertEqual(len(rows), 1)
            self.assertIn(
                '<at user_id="' + self.bot["id"] + '">', rows[0].payload["text"]
            )
            rows[0].state = "succeeded"
            session.flush()
            view = dispatch_view(session, oral)
            self.assertEqual(view[0]["status"], "sent_awaiting_receipt")
            self.assertFalse(view[0]["recipient_accepted"])

    def test_dispatch_uses_confirmed_goal_and_existing_table_number(self):
        with self.factory.begin() as session:
            oral = session.scalar(select(OralTask))
            workflow = session.get(TaskWorkflow, oral.id)
            task_fields = next(
                r["fields"] for r in self.task_rows if r["record_id"] == self.record_id
            )
            oral.base_fields = dict(task_fields)
            workflow.data = {**workflow.data, "confirmed_goal": task_fields["任务名称"]}
            assignment = {
                "person": self.bot,
                "evidence": oral.fields.get("declaration"),
            }
            queue_bot_dispatch(session, oral, workflow, assignment)
            row = session.scalar(
                select(SyncOperation).where(SyncOperation.key.like("bot-dispatch:%"))
            )
            self.assertIn("任务编号：" + task_fields["任务编号"], row.payload["text"])
            self.assertIn(
                "工作内容：" + task_fields["任务名称"] + "\n", row.payload["text"]
            )
