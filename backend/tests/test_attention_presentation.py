"""从真实飞书快照规划提醒，在隔离 PostgreSQL 中检查工作台读投影，不调用外部发送。"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import update

from app.models.private_chat import PrivateChannel
from app.models.sync_operation import SyncOperation
from app.services.project_attention import notice_key, plan_attention, set_subscription, subscription_view
from app.services.project_board import BoardProblem
from app.services.task_bridge import claim_operation, finish_operation, reserve_external_write
from tests.attention_fixture import AttentionFixture


class AttentionPresentationTests(AttentionFixture):
    def setUp(self):
        super().setUp()
        view = subscription_view(session_factory=self.factory)
        member = next(row for row in view["subscriptions"] if row["can_enable"])
        self.chat, self.user = member["project_chat_id"], member["user_open_id"]
        item = next(i for i in view["items"] if i["project_chat_id"] == self.chat)
        self.attention_id = item["attention_id"]
        self.key = notice_key(self.scope, self.chat, self.user, item)
        self.subscribe(True)
        plan_attention(session_factory=self.factory)
        with self.factory.begin() as session:
            session.execute(update(SyncOperation).where(SyncOperation.key != self.key)
                            .values(next_attempt_at=datetime.now(timezone.utc) + timedelta(hours=1)))

    def subscribe(self, enabled):
        return set_subscription(self.chat, self.user, enabled, session_factory=self.factory)

    def current(self):
        view = subscription_view(session_factory=self.factory)
        item = next(i for i in view["items"] if i["attention_id"] == self.attention_id)
        member = next(s for s in view["subscriptions"]
                      if (s["project_chat_id"], s["user_open_id"]) == (self.chat, self.user))
        return member, item["delivery"][0]

    def test_unsubscribed_queue_and_cancellation_keep_their_real_reason(self):
        self.assertEqual(self.current()[1]["display_state"], "ready")
        self.subscribe(False)
        self.assertEqual(self.current()[1]["display_state"], "held_unsubscribed")
        op = claim_operation(session_factory=self.factory)
        self.assertEqual(op["key"], self.key)
        with self.assertRaises(BoardProblem) as denied:
            reserve_external_write(op, settings=self.settings, session_factory=self.factory)
        finish_operation(op, state="superseded", error=denied.exception.code, session_factory=self.factory)
        receipt = self.current()[1]
        self.assertEqual((receipt["state"], receipt["display_state"]), ("superseded", "cancelled_unsubscribed"))

    def test_unknown_delivery_is_still_verified_after_unsubscribing(self):
        op = claim_operation(session_factory=self.factory)
        self.assertEqual(self.current()[1]["display_state"], "preparing")
        self.assertTrue(reserve_external_write(op, settings=self.settings, session_factory=self.factory))
        self.assertEqual(self.current()[1]["display_state"], "sending")
        finish_operation(op, state="needs_confirmation", error="MESSAGE_RESULT_UNKNOWN", session_factory=self.factory)
        self.subscribe(False)
        self.assertEqual(self.current()[1]["display_state"], "needs_confirmation")
        with self.factory.begin() as session:
            session.get(SyncOperation, self.key).next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        verify = claim_operation(session_factory=self.factory)
        self.assertFalse(verify["may_send"])
        self.assertEqual(self.current()[1]["display_state"], "verifying")

    def test_expired_member_verification_preserves_preference_but_pauses_delivery(self):
        with self.factory.begin() as session:
            channel = session.get(PrivateChannel, (self.scope, self.user))
            channel.verified_at = datetime.now(timezone.utc) - timedelta(minutes=2)
        member, receipt = self.current()
        self.assertEqual((member["channel_state"], member["availability"]), ("active", "verification_pending"))
        self.assertTrue(member["enabled"])
        self.assertFalse(member["can_enable"])
        self.assertEqual(receipt["display_state"], "held_eligibility")
        self.subscribe(False)
        with self.assertRaises(BoardProblem) as denied:
            self.subscribe(True)
        self.assertEqual(denied.exception.code, "PRIVATE_ACCESS_STALE")
