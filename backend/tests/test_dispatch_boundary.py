"""隔离数据库的投递账本；飞书业务接口仅 GET，故障路径走本机拒绝连接。"""

import json
import socket
from pathlib import Path
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from sqlalchemy import select, update
from app.integrations.feishu.client import FeishuClient, FeishuAPIError
from app.db.session import SessionLocal
from app.models.sync_operation import SyncOperation
from app.models.private_chat import PrivateChannel
from app.services.bot_dispatch import verify_delivery
from app.services.private_chats import private_delivery_target
from app.services.project_attention import plan_attention, set_subscription
from app.services.task_bridge import (
    add_operation,
    claim_operation,
    history_identity_proven,
    finish_transport_failure,
    process_bridge_operation,
    reconcile_chat_delivery,
    reserve_external_write,
)
from tests.attention_fixture import AttentionFixture
from tests.conversation_fixture import row_data


class DispatchBoundaryTests(AttentionFixture):
    def test_same_native_reply_and_text_cannot_identify_two_different_intents(self):
        with self.factory.begin() as session:
            reply = session.scalar(
                select(SyncOperation)
                .where(
                    SyncOperation.scope == self.scope,
                    SyncOperation.kind == "notify_chat",
                    SyncOperation.payload["reply_message_id"].as_string().is_not(None),
                )
                .order_by(SyncOperation.created_at)
            )
            self.assertIsNotNone(reply)
            op = row_data(reply)
            self.assertTrue(history_identity_proven(session, op))
            add_operation(
                session,
                key="isolated-same-reply",
                scope=reply.scope,
                chat=reply.chat_id,
                kind="notify_chat",
                payload=reply.payload,
            )
            self.assertFalse(history_identity_proven(session, op))

    def test_missing_ids_recover_three_real_reminders_despite_clock_skew(self):
        report = json.loads(
            Path(
                "var/verification/attention-assistant/confirmed-private-delivery.json"
            ).read_text(encoding="utf-8-sig")
        )
        confirmed = {
            i["message_id"]
            for i in report["items"]
            if i["official_get_verified"] and i["private_history_matches"] == 1
        }
        self.assertEqual(len(confirmed), 3)
        with SessionLocal() as live:
            originals = [
                row_data(r)
                for r in live.scalars(
                    select(SyncOperation).where(
                        SyncOperation.scope == self.scope,
                        SyncOperation.chat_id.in_(self.settings.allowed_chat_ids),
                        SyncOperation.key.like("attention:%"),
                        SyncOperation.state == "succeeded",
                        SyncOperation.message_id.in_(confirmed),
                    )
                )
            ]
        self.assertEqual(len(originals), 3, "需要已核验的三项真实提醒批次")
        receipts = {r["key"]: r["message_id"] for r in originals}
        with self.factory.begin() as session:
            now = datetime.now(timezone.utc)
            session.execute(
                update(SyncOperation).values(next_attempt_at=now + timedelta(hours=1))
            )
            session.add_all(
                SyncOperation(
                    **{
                        **r,
                        "state": "sending",
                        "message_id": None,
                        "next_attempt_at": now - timedelta(seconds=1),
                    }
                )
                for r in originals
            )
        client = FeishuClient(self.settings)
        try:
            op = claim_operation(session_factory=self.factory)
            chat = private_delivery_target(
                client, self.settings, op, session_factory=self.factory
            )
            previous_start = (
                min(int(r["created_at"].timestamp()) for r in originals) - 5
            )
            visible_old = {
                m["message_id"]
                for m in client.messages(
                    chat,
                    previous_start,
                    int(datetime.now(timezone.utc).timestamp()) + 1,
                )
            }
            self.assertEqual(
                len(visible_old & confirmed), 1, "原实现漏掉有真实回执的两项"
            )
            for index in range(3):
                if index:
                    op = claim_operation(session_factory=self.factory)
                self.assertFalse(op["may_send"])
                self.assertEqual((op["state"], op["message_id"]), ("verifying", None))
                self.assertFalse(
                    reserve_external_write(op, session_factory=self.factory)
                )
                self.assertTrue(
                    op["payload"]["text"].endswith("[事项:" + op["key"][-20:] + "]")
                )
                chat = private_delivery_target(
                    client, self.settings, op, session_factory=self.factory
                )
                reconcile_chat_delivery(
                    op, client, self.settings, chat, session_factory=self.factory
                )
                with self.factory() as session:
                    recovered = session.get(SyncOperation, op["key"])
                    self.assertEqual(
                        (recovered.state, recovered.message_id),
                        ("succeeded", receipts[op["key"]]),
                    )
        finally:
            client.close()
        self.assertIsNone(claim_operation(session_factory=self.factory))

    def only_due(self, key):
        with self.factory.begin() as session:
            now = datetime.now(timezone.utc)
            session.execute(
                update(SyncOperation)
                .where(SyncOperation.key != key)
                .values(next_attempt_at=now + timedelta(hours=1))
            )
            session.get(SyncOperation, key).next_attempt_at = now - timedelta(seconds=1)

    def test_worker_before_token_and_before_send_failures_remain_retryable(self):
        key = "isolated-preflight"
        chat = next(iter(self.settings.allowed_chat_ids))
        with self.factory.begin() as session:
            add_operation(
                session,
                key=key,
                scope=self.scope,
                chat=chat,
                kind="notify_chat",
                payload={"text": "隔离验证凭证准备失败"},
            )
        self.only_due(key)
        # OS 保留但不监听该端口：真正的取 token 网络故障，不可能发出业务请求。
        with socket.socket() as closed_route:
            closed_route.bind(("127.0.0.1", 0))
            local = replace(
                self.settings, proxy=f"http://127.0.0.1:{closed_route.getsockname()[1]}"
            )
            self.assertTrue(
                process_bridge_operation(session_factory=self.factory, settings=local)
            )
        with self.factory() as session:
            row = session.get(SyncOperation, key)
            self.assertEqual(
                (row.state, row.attempted_at, row.attempts), ("ready", None, 1)
            )
            self.assertTrue(row.error_code)
        self.only_due(key)
        first = claim_operation(session_factory=self.factory)
        self.assertEqual(first["state"], "preparing")
        self.only_due(key)
        takeover = claim_operation(session_factory=self.factory)
        self.assertTrue(takeover["may_send"])
        self.assertFalse(reserve_external_write(first, session_factory=self.factory))
        client = FeishuClient(self.settings)
        try:
            # 本群成员清单的无效枚举触发真实的飞书读取错误，不申请写入。
            with self.assertRaises(FeishuAPIError) as raised:
                client.get(
                    f"im/v1/chats/{chat}/members",
                    {"member_id_type": "invalid_member_id_type"},
                )
            finish_transport_failure(
                takeover, raised.exception, session_factory=self.factory
            )
        finally:
            client.close()
        with self.factory() as session:
            row = session.get(SyncOperation, key)
            self.assertEqual(
                (row.state, row.error_code, row.attempted_at),
                ("ready", raised.exception.code, None),
            )
        self.only_due(key)
        retry = claim_operation(session_factory=self.factory)
        client = FeishuClient(self.settings)
        try:

            def reserve_for_safe_get():
                self.assertTrue(
                    reserve_external_write(retry, session_factory=self.factory)
                )

            # 相同的 HTTP 回调路径用于成功的授权 GET；无需向真实群发送消息。
            data = client.request(
                "GET",
                f"im/v1/chats/{chat}/members",
                params={"member_id_type": "open_id", "page_size": 1},
                before_send=reserve_for_safe_get,
            )
            self.assertIn("items", data)
        finally:
            client.close()
        with self.factory() as session:
            row = session.get(SyncOperation, key)
            self.assertEqual(row.state, "sending")
            self.assertIsNotNone(row.attempted_at)

    def test_existing_private_delivery_is_read_back_and_repeated_subscription_cannot_resend(
        self,
    ):
        with self.factory() as session:
            prior = session.scalar(
                select(SyncOperation)
                .where(
                    SyncOperation.scope == self.scope,
                    SyncOperation.state == "succeeded",
                    SyncOperation.key.like("private-message:%"),
                    SyncOperation.payload.has_key("private_user_id"),
                    SyncOperation.message_id.is_not(None),
                )
                .order_by(SyncOperation.created_at)
            )
            self.assertIsNotNone(prior)
            user, chat = prior.payload["private_user_id"], prior.chat_id
            channel = session.get(PrivateChannel, (self.scope, user)).chat_id
        with self.factory.begin() as session:
            # 对已发生的真实投递重放“回执提交前中断”，绝不调用发送入口。
            row = session.get(SyncOperation, prior.key)
            row.state, row.message_id = "sending", None
        self.only_due(prior.key)
        recovery = claim_operation(session_factory=self.factory)
        self.assertFalse(recovery["may_send"])
        self.assertEqual(recovery["state"], "verifying")
        self.assertFalse(reserve_external_write(recovery, session_factory=self.factory))
        client = FeishuClient(self.settings)
        try:
            verify_delivery(
                client, prior.message_id, channel, prior.payload, self.settings.app_id
            )
            # 对方确实收到过完全相同的问候；没有原生回执或单据标记时仍不据此认领。
            reconcile_chat_delivery(
                recovery, client, self.settings, channel, session_factory=self.factory
            )
            with self.factory.begin() as session:
                row = session.get(SyncOperation, prior.key)
                self.assertEqual(
                    (row.state, row.message_id, row.error_code),
                    ("needs_confirmation", None, "MESSAGE_IDENTITY_UNPROVEN"),
                )
                row.message_id = prior.message_id
            self.only_due(prior.key)
            identified = claim_operation(session_factory=self.factory)
            self.assertFalse(identified["may_send"])
            reconcile_chat_delivery(
                identified, client, self.settings, channel, session_factory=self.factory
            )
        finally:
            client.close()
        with self.factory() as session:
            verified = session.get(SyncOperation, prior.key)
            self.assertEqual(
                (verified.state, verified.message_id), ("succeeded", prior.message_id)
            )
        set_subscription(chat, user, True, session_factory=self.factory)
        plan_attention(session_factory=self.factory)
        with self.factory.begin() as session:
            notice = session.scalar(
                select(SyncOperation).where(SyncOperation.key.like("attention:%"))
            )
            self.assertIsNotNone(notice)
            # 只在隔离账本验证终态的去重规则，不把其他私聊回执当成这个提醒的回执。
            notice.state = verified.state
            key, token = notice.key, notice.client_token
        set_subscription(chat, user, False, session_factory=self.factory)
        set_subscription(chat, user, True, session_factory=self.factory)
        plan_attention(session_factory=self.factory)
        self.only_due(key)
        self.assertIsNone(claim_operation(session_factory=self.factory))
        with self.factory() as session:
            row = session.get(SyncOperation, key)
            self.assertEqual((row.state, row.client_token), ("succeeded", token))
