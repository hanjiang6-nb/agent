"""真实群和私聊快照上的问答与引用路由。所有状态转换局限于独立 PostgreSQL schema。"""

from uuid import UUID, uuid4
from sqlalchemy import select
from app.agent.project_question import source_excerpt, validate_answer
from app.models.dialogue import QuestionSession
from app.models.feishu import FeishuMessage
from app.models.investigation import Investigation
from app.models.private_chat import PrivateChannel
from app.models.run import Run
from app.models.sync_operation import SyncOperation
from app.services.private_chats import private_question_target
from app.services.project_attention import notice_key, subscription_view
from app.services.project_board import BoardProblem
from app.services.project_questions import (
    create_session,
    enqueue_question,
    get_session,
    question_context,
)
from tests.attention_fixture import AttentionFixture


class AttentionQuestionTests(AttentionFixture):
    def setUp(self):
        super().setUp()
        view = subscription_view(session_factory=self.factory)
        channel = next(
            s for s in view["subscriptions"] if s["channel_state"] == "active"
        )
        self.chat, self.user = channel["project_chat_id"], channel["user_open_id"]
        self.item = next(
            i
            for i in view["items"]
            if i["project_chat_id"] == self.chat and i["kind"] == "evidence_needed"
        )
        self.alert = self.item["attention_id"]
        self.version = self.item["evidence_version"]

    def web(self, actor="operator:a", **kwargs):
        return create_session(
            self.chat,
            actor,
            alert_id=self.alert,
            session_factory=self.factory,
            **kwargs
        )

    def test_web_same_actor_reopens_one_version_and_other_actor_has_separate_history(
        self,
    ):
        opened = self.web(evidence_version=self.version)
        self.assertEqual(opened["id"], self.web()["id"])
        self.assertNotEqual(opened["id"], self.web(actor="operator:b")["id"])
        with self.assertRaises(BoardProblem) as err:
            get_session(opened["id"], "operator:b", session_factory=self.factory)
        self.assertEqual(err.exception.code, "SESSION_NOT_FOUND")
        with self.assertRaises(BoardProblem) as err:
            self.web(evidence_version=self.version + 1)
        self.assertEqual(err.exception.code, "ATTENTION_CHANGED")
        turn = enqueue_question(
            opened["id"],
            "operator:a",
            uuid4(),
            "这件事还差什么证据？",
            0,
            session_factory=self.factory,
        )
        with self.factory() as session:
            context = session.get(Run, UUID(turn["run_id"])).input_data
        focus = context["alert_context"]
        self.assertEqual(focus["evidence_revision"], self.version)
        self.assertEqual(focus["sources"], self.item["evidence"])
        self.assertFalse(focus["delivery"]["recipient_receipt"])
        citation = focus["source_ids"][0]
        self.assertEqual(
            context["sources"][citation]["text"], self.item["evidence"][0]["quote"]
        )
        with self.assertRaisesRegex(ValueError, "当前证据"):
            validate_answer(
                {"answer": "任务已完成", "source_ids": [], "follow_up": None}, context
            )
        for text in (
            "系统已发出提醒。",
            "已向你推送这条提醒。",
            "机器人通知了负责人。",
        ):
            with self.subTest(text=text), self.assertRaisesRegex(
                ValueError, "飞书送达"
            ):
                validate_answer(
                    {"answer": text, "source_ids": [citation], "follow_up": None},
                    context,
                )
        validate_answer(
            {
                "answer": "工作台已记录，无法确认提醒已经送达。",
                "source_ids": [focus["delivery_source_id"]],
                "follow_up": None,
            },
            context,
        )
        self.assertIn(
            "工作台会话记录",
            source_excerpt(context["sources"][focus["delivery_source_id"]]),
        )
        with self.assertRaisesRegex(ValueError, "delivery_source_id"):
            validate_answer(
                {
                    "answer": "目前无法确认。",
                    "source_ids": [citation],
                    "follow_up": None,
                },
                context,
                question="那条送达了吗？",
            )
        for key in focus["source_ids"]:
            field = context["sources"][key]
            if field.get("source") == "task" and not field["text"]:
                self.assertEqual(source_excerpt(field), field["label"] + "：未填写")
        task = next(v for k, v in context["sources"].items() if k.startswith("table:"))
        self.assertNotIn("来源群ID", source_excerpt(task))
        self.assertNotIn(self.chat, source_excerpt(task))
        self.assertEqual(
            source_excerpt({"label": "截止日期", "source": "task", "text": ""}),
            "截止日期：未填写",
        )

    def test_withdrawn_subject_uses_no_old_alert_quote_or_soft_rebinding(self):
        opened = self.web()
        with self.factory.begin() as session:
            case = session.get(Investigation, UUID(self.item["investigation_id"]))
            case.status = "monitoring"
        detail = get_session(opened["id"], "operator:a", session_factory=self.factory)
        self.assertEqual(detail["alert_context"]["state"], "unavailable")
        turn = enqueue_question(
            opened["id"],
            "operator:a",
            uuid4(),
            "还是原来的问题吗？",
            0,
            session_factory=self.factory,
        )
        with self.factory() as session:
            context = session.get(Run, UUID(turn["run_id"])).input_data
            self.assertEqual(
                context["alert_context"]["source_ids"],
                [context["alert_context"]["delivery_source_id"]],
            )
            self.assertEqual(context["alert_context"]["alert_id"], self.alert)
            self.assertNotIn("recent_reminders", context)

    def delivered(self, session, op, alert, version):
        # Exercise persisted receipt routing with a real verified receipt in an isolated
        # database; no external send, invented Feishu response or model substitution.
        key = notice_key(
            self.scope,
            self.chat,
            self.user,
            {"attention_id": alert, "evidence_version": version},
        )
        op.key = key
        op.payload = {
            **op.payload,
            "attention_id": alert,
            "attention_version": version,
            "attention_fingerprint": key.removeprefix("attention:"),
        }
        session.flush()

    def test_private_quote_large_version_requires_its_recipient_and_active_binding(
        self,
    ):
        large = (1 << 47) + 17
        with self.factory.begin() as session:
            channel = session.get(PrivateChannel, (self.scope, self.user))
            chat = channel.chat_id
            message = session.scalar(
                select(FeishuMessage).where(
                    FeishuMessage.chat_id == chat, FeishuMessage.sender_id == self.user
                )
            )
            receipt = session.scalar(
                select(SyncOperation)
                .where(
                    SyncOperation.payload["private_user_id"].as_string() == self.user,
                    SyncOperation.state == "succeeded",
                    SyncOperation.message_id.is_not(None),
                )
                .limit(1)
            )
            self.delivered(session, receipt, self.alert, large)
            message.parent_id = receipt.message_id
            self.assertEqual(
                private_question_target(session, self.scope, channel, message),
                (None, self.alert, large),
            )
            receipt.state = "ready"
            session.flush()
            self.assertIsNone(
                private_question_target(session, self.scope, channel, message)[1]
            )
            receipt.state = "succeeded"
        create = lambda: create_session(
            self.chat,
            "feishu:" + self.user,
            channel="feishu_private",
            delivery_chat_id=chat,
            alert_id=self.alert,
            evidence_version=large,
            session_factory=self.factory,
        )
        opened = create()
        self.assertEqual(opened["alert_context"]["state"], "updated")
        self.assertTrue(opened["alert_context"]["delivery"]["recipient_receipt"])
        self.assertEqual(opened["alert_context"]["evidence_revision"], self.version)
        with self.factory.begin() as session:
            self.assertEqual(
                session.get(QuestionSession, opened["id"]).alert_evidence_version, large
            )
            channel = session.get(PrivateChannel, (self.scope, self.user))
            channel.state = "revoked"
        with self.assertRaises(BoardProblem) as err:
            create()
        self.assertEqual(err.exception.code, "PRIVATE_PROJECT_DENIED")

    def test_no_reference_multiple_private_receipts_do_not_bind_and_other_recipient_cannot_be_followed(
        self,
    ):
        with self.factory.begin() as session:
            channel = session.get(PrivateChannel, (self.scope, self.user))
            msg = session.scalar(
                select(FeishuMessage).where(
                    FeishuMessage.chat_id == channel.chat_id,
                    FeishuMessage.sender_id == self.user,
                )
            )
            rows = session.scalars(
                select(SyncOperation)
                .where(
                    SyncOperation.payload["private_user_id"].as_string() == self.user,
                    SyncOperation.state == "succeeded",
                    SyncOperation.message_id.is_not(None),
                )
                .limit(2)
            ).all()
            self.assertEqual(len(rows), 2, "需要实际留存的两条已核验私聊回执")
            self.delivered(session, rows[0], self.alert, self.version)
            self.delivered(
                session, rows[1], "investigation:" + str(uuid4()), self.version
            )
            msg.parent_id = msg.root_id = None
            self.assertIsNone(
                private_question_target(session, self.scope, channel, msg)[1]
            )
            msg.parent_id = rows[0].message_id
            rows[0].payload = {**rows[0].payload, "private_user_id": "different-user"}
            session.flush()
            self.assertIsNone(
                private_question_target(session, self.scope, channel, msg)[1]
            )

    def test_unquoted_followup_respects_selection_and_receipt_timeline(
        self,
    ):
        with self.factory.begin() as session:
            channel = session.get(PrivateChannel, (self.scope, self.user))
            private_chat = channel.chat_id
            msg = session.scalar(
                select(FeishuMessage).where(
                    FeishuMessage.chat_id == private_chat,
                    FeishuMessage.sender_id == self.user,
                )
            )
            receipts = session.scalars(
                select(SyncOperation)
                .where(
                    SyncOperation.payload["private_user_id"].as_string() == self.user,
                    SyncOperation.state == "succeeded",
                    SyncOperation.message_id.is_not(None),
                )
                .order_by(SyncOperation.updated_at, SyncOperation.key)
                .limit(2)
            ).all()
            self.delivered(session, receipts[0], self.alert, self.version)
            msg.parent_id, msg.root_id = receipts[0].message_id, None
            message_id, question, second_receipt = (
                msg.message_id,
                msg.text,
                receipts[1].key,
            )
        actor = "feishu:" + self.user
        opened = create_session(
            self.chat,
            actor,
            channel="feishu_private",
            delivery_chat_id=private_chat,
            alert_id=self.alert,
            evidence_version=self.version,
            session_factory=self.factory,
        )
        enqueue_question(
            opened["id"],
            actor,
            uuid4(),
            question,
            0,
            source_message_id=message_id,
            session_factory=self.factory,
        )
        with self.factory.begin() as session:
            channel = session.get(PrivateChannel, (self.scope, self.user))
            msg = session.get(FeishuMessage, (self.settings.app_id, message_id))
            followup = FeishuMessage(
                **{c.name: getattr(msg, c.name) for c in msg.__table__.columns}
            )
            followup.message_id, followup.text = (
                "local-followup-" + uuid4().hex,
                "那应该找谁确认？",
            )
            followup.parent_id = followup.root_id = None
            followup.create_time_ms = msg.create_time_ms + 10
            session.add(followup)
            session.flush()
            self.assertEqual(
                private_question_target(session, self.scope, channel, followup),
                (UUID(opened["id"]), self.alert, self.version),
            )
            session_row = session.get(QuestionSession, opened["id"])
            direct = question_context(
                session, session_row, source_message_id=msg.message_id
            )
            general = question_context(
                session,
                session_row,
                source_message_id=followup.message_id,
                question=followup.text,
            )
            self.assertIn("alert_context", direct)
            self.assertNotIn("alert_context", general)
            self.assertIn("business_context", general)
            self.assertEqual(general["recent_reminders"][0]["alert_id"], self.alert)
            self.assertEqual(
                general["previously_selected_reminder"]["alert_id"], self.alert
            )
            second = session.get(SyncOperation, second_receipt)
            other_message = session.get(
                FeishuMessage, (self.settings.app_id, second.message_id)
            )
            self.delivered(
                session,
                second,
                "investigation:" + str(uuid4()),
                self.version,
            )
            for timing, expected in ((-5, self.alert), (5, None), (15, self.alert)):
                with self.subTest(other_delivery_ms_relative_to_selection=timing):
                    other_message.create_time_ms = msg.create_time_ms + timing
                    session.flush()
                    result = private_question_target(
                        session, self.scope, channel, followup
                    )
                    self.assertEqual(result[1], expected)
            other_message.create_time_ms = msg.create_time_ms - 5
            followup.text = "换个话题，其他项目进展如何？"
            session.flush()
            self.assertIsNone(
                private_question_target(session, self.scope, channel, followup)[1]
            )
            followup.text = "那怎么办？"
            receipt = session.get(FeishuMessage, (self.settings.app_id, msg.parent_id))
            receipt.deleted = True
            session.flush()
            self.assertIsNone(
                private_question_target(session, self.scope, channel, followup)[1]
            )
            receipt.deleted = False
            msg.deleted = True
            session.flush()
            self.assertIsNone(
                private_question_target(session, self.scope, channel, followup)[1]
            )
            msg.deleted = False
            followup.create_time_ms += 8 * 86400 * 1000
            session.flush()
            self.assertIsNone(
                private_question_target(session, self.scope, channel, followup)[1]
            )
