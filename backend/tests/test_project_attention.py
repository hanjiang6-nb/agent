"""在一致的真实飞书/千问快照上验证独立授权、跨群拒绝、重试和撤销。"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from uuid import UUID
from sqlalchemy import select, update, func
from app.models.investigation import Investigation
from app.models.investigation import InvestigationEvidence
from app.models.conversation import ConversationState, AssociationFeedback
from app.models.bot_receiver import BotReceiver
from app.models.feishu import FeishuMessage
from app.models.task_sync import ProjectTask
from app.models.topic import ConversationTopic
from app.models.run import Run
from app.models.private_chat import PrivateChannel
from app.models.sync_operation import SyncOperation
from app.services.project_attention import (
    notice_key,
    notifications_enabled,
    plan_attention,
    resolve_attention,
    set_subscription,
    subscription_view,
    validate_attention_delivery,
)
from app.services.project_board import BoardProblem
from app.services.conversation_window import (
    adopt_published_history,
    published_observations,
)
from app.services.conversation_context import capture_conversation
from app.repositories.investigations import advance
from app.services.task_bridge import (
    claim_operation,
    finish_operation,
    reserve_external_write,
)
from tests.attention_fixture import AttentionFixture


class ProjectAttentionTests(AttentionFixture):
    def stage_backlog(self, session, chat):
        state = session.get(ConversationState, (self.scope, chat))
        latest = session.get(Run, state.published_run_id)
        current_ids = {m["message_id"] for m in latest.input_data["messages"]}
        runs = session.scalars(
            select(Run)
            .where(
                Run.kind == "conversation_link",
                Run.status == "succeeded",
                Run.input_data["scope"].as_string() == self.scope,
                Run.input_data["chat_id"].as_string() == chat,
            )
            .order_by(Run.created_at.desc())
        )
        prior = next(
            r
            for r in runs
            if {m["message_id"] for m in r.input_data["messages"]} < current_ids
            and all(
                r.input_data.get(field) == latest.input_data[field]
                for field in ("publisher_policy", "receiver_policy")
            )
        )
        # 已完成的真实群整理保留原文和模型输出，只登记其真实输入消息的分页进度。
        # 数据库还保留稍后真实到达的群消息，由生产选页器自动发现积压。
        adopt_published_history(session, state, self.settings.app_id, prior.input_data)
        observations = published_observations(prior.input_data)
        prior.input_data = {
            **prior.input_data,
            "window": {
                "version": 1,
                "changed_message_ids": sorted(observations),
                "context_ids": sorted(observations),
                "observations": observations,
            },
        }
        state.published_run_id = prior.id
        state.active_run_id = None
        session.flush()
        page = capture_conversation(session, state, self.settings)["window"]
        self.assertTrue(page["pending"])
        self.assertTrue(
            current_ids.difference(observations).intersection(
                page["changed_message_ids"]
            )
        )

    def test_asking_about_a_verified_snapshot_during_catchup_cannot_trigger_delivery(
        self,
    ):
        view = subscription_view(session_factory=self.factory)
        channel = next(
            s for s in view["subscriptions"] if s["channel_state"] == "active"
        )
        chat, user = channel["project_chat_id"], channel["user_open_id"]
        items = [
            i
            for i in view["items"]
            if i["project_chat_id"] == chat and i["kind"] == "evidence_needed"
        ]
        self.assertGreaterEqual(len(items), 1)
        set_subscription(chat, user, True, session_factory=self.factory)
        plan_attention(session_factory=self.factory)
        notices = {
            o.payload["attention_id"]: {
                c.name: getattr(o, c.name) for c in o.__table__.columns
            }
            for o in self.notices()
        }
        with self.factory.begin() as session:
            for item in items:
                self.assertEqual(
                    resolve_attention(
                        session,
                        self.scope,
                        chat,
                        item["attention_id"],
                        allow_last_verified=True,
                    )["evidence_status"],
                    "current",
                )
            self.stage_backlog(session, chat)
            for item in items:
                identifier = item["attention_id"]
                case = session.get(Investigation, UUID(item["investigation_id"]))
                advance(session, case, self.settings)
                self.assertEqual(
                    (case.status, case.error_code),
                    ("source_unavailable", "ASSOCIATION_PENDING"),
                )
                with self.subTest(task=item["task_code"]):
                    result = resolve_attention(
                        session, self.scope, chat, identifier, allow_last_verified=True
                    )
                    self.assertEqual(result["evidence_status"], "catching_up")
                    self.assertEqual(result["evidence"], item["evidence"])
                    with self.assertRaises(BoardProblem):
                        resolve_attention(session, self.scope, chat, identifier)
                    with self.assertRaises(BoardProblem):
                        validate_attention_delivery(
                            session, notices[identifier], self.settings
                        )

    def test_catchup_rechecks_text_table_grant_and_topic_binding(self):
        view = subscription_view(session_factory=self.factory)
        with self.factory.begin() as session:
            item, case, frozen = next(
                (i, c, f)
                for i in view["items"]
                if i.get("investigation_id")
                for c in [session.get(Investigation, UUID(i["investigation_id"]))]
                for f in [
                    session.get(InvestigationEvidence, (c.id, c.published_version))
                ]
                if f.context["messages"]
            )
            chat, identifier = item["project_chat_id"], item["attention_id"]
            self.stage_backlog(session, chat)
            advance(session, case, self.settings)
            self.assertEqual(
                resolve_attention(
                    session, self.scope, chat, identifier, allow_last_verified=True
                )["evidence_status"],
                "catching_up",
            )
            quote = frozen.context["messages"][0]
            for boundary in (
                "retraction",
                "task_version",
                "recipient_permission",
                "topic_unlinked",
                "topic_feedback",
            ):
                with self.subTest(boundary=boundary):
                    checkpoint = session.begin_nested()
                    if boundary == "retraction":
                        session.get(
                            FeishuMessage, (self.settings.app_id, quote["message_id"])
                        ).deleted = True
                    elif boundary == "task_version":
                        session.get(
                            ProjectTask, (self.scope, case.task_record_id)
                        ).version += 1
                    elif boundary == "recipient_permission":
                        receiver = session.scalar(
                            select(BotReceiver).where(
                                BotReceiver.app_id == self.settings.app_id,
                                BotReceiver.chat_id == chat,
                            )
                        )
                        self.assertIsNotNone(receiver)
                        receiver.enabled = not receiver.enabled
                    elif boundary == "topic_unlinked":
                        topic = session.get(
                            ConversationTopic,
                            UUID(frozen.context["associations"][0]["topic_id"]),
                        )
                        topic.payload = {
                            **topic.payload,
                            "binding": {**topic.payload["binding"], "links": []},
                        }
                    else:
                        topic_id = frozen.context["associations"][0]["topic_id"]
                        revision = (
                            session.scalar(
                                select(func.max(AssociationFeedback.revision)).where(
                                    AssociationFeedback.scope == self.scope,
                                    AssociationFeedback.chat_id == chat,
                                    AssociationFeedback.message_id == topic_id,
                                )
                            )
                            or 0
                        )
                        session.add(
                            AssociationFeedback(
                                id=(
                                    session.scalar(
                                        select(func.max(AssociationFeedback.id))
                                    )
                                    or 0
                                )
                                + 1,
                                scope=self.scope,
                                chat_id=chat,
                                message_id=topic_id,
                                revision=revision + 1,
                                source_hash=frozen.fingerprint,
                                run_id=UUID(frozen.context["association_run_id"]),
                                decision={
                                    "operation": "reconsider_topic",
                                    "topic_id": topic_id,
                                },
                                reason="隔离库复核本条真实关联",
                            )
                        )
                    session.flush()
                    with self.assertRaises(BoardProblem):
                        resolve_attention(
                            session,
                            self.scope,
                            chat,
                            identifier,
                            allow_last_verified=True,
                        )
                    checkpoint.rollback()
            with self.assertRaises(BoardProblem):
                resolve_attention(
                    session,
                    self.scope,
                    "other-project",
                    identifier,
                    allow_last_verified=True,
                )

    def notices(self):
        with self.factory() as session:
            return session.scalars(
                select(SyncOperation).where(SyncOperation.key.like("attention:%"))
            ).all()

    def test_real_current_alert_subscription_routing_and_withdrawal(self):
        view = subscription_view(session_factory=self.factory)
        channel = next(
            s for s in view["subscriptions"] if s["channel_state"] == "active"
        )
        chat, user = channel["project_chat_id"], channel["user_open_id"]
        item = next(
            i
            for i in view["items"]
            if i["project_chat_id"] == chat and i["kind"] == "evidence_needed"
        )
        self.assertTrue(item["questions"] and item["evidence"])
        self.assertEqual(item["priority"], "normal")
        self.assertFalse(channel["enabled"])
        self.assertFalse(notifications_enabled(session_factory=self.factory))
        plan_attention(session_factory=self.factory)
        self.assertEqual(self.notices(), [])
        set_subscription(chat, user, True, session_factory=self.factory)
        self.assertTrue(notifications_enabled(session_factory=self.factory))
        with ThreadPoolExecutor(max_workers=3) as workers:
            list(
                workers.map(
                    lambda _: plan_attention(session_factory=self.factory), range(3)
                )
            )
        key = notice_key(self.scope, chat, user, item)
        ops = [o for o in self.notices() if o.key == key]
        self.assertEqual(len(ops), 1)
        op = ops[0]
        self.assertEqual(
            (op.kind, op.chat_id, op.payload["private_user_id"]),
            ("notify_chat", chat, user),
        )
        self.assertIn("待补证", op.payload["text"])
        self.assertEqual(
            key,
            notice_key(
                self.scope, chat, user, {**item, "summary": "同一原始证据的另一种总结"}
            ),
        )
        with self.factory() as session:
            payload = {c.name: getattr(op, c.name) for c in op.__table__.columns}
            validate_attention_delivery(session, payload, self.settings)
            with self.assertRaises(BoardProblem):
                resolve_attention(
                    session, self.scope, "other-chat", item["attention_id"]
                )
            with self.assertRaises(BoardProblem):
                validate_attention_delivery(
                    session,
                    {
                        **payload,
                        "payload": {**payload["payload"], "private_user_id": None},
                    },
                    self.settings,
                )
        set_subscription(chat, user, False, session_factory=self.factory)
        with self.factory() as session, self.assertRaises(BoardProblem) as error:
            validate_attention_delivery(session, payload, self.settings)
        self.assertEqual(error.exception.code, "ATTENTION_UNSUBSCRIBED")
        set_subscription(chat, user, True, session_factory=self.factory)
        with self.factory.begin() as session:
            case = session.get(Investigation, UUID(item["investigation_id"]))
            case.evidence_version += 1
        with self.factory() as session, self.assertRaises(BoardProblem):
            validate_attention_delivery(session, payload, self.settings)
        with self.factory.begin() as session:
            session.get(PrivateChannel, (self.scope, user)).verified_at = datetime.now(
                timezone.utc
            ) - timedelta(hours=1)
        with self.assertRaises(BoardProblem):
            set_subscription(chat, user, True, session_factory=self.factory)

    def test_unsubscribe_before_send_and_unknown_delivery_are_fenced(self):
        channels = subscription_view(session_factory=self.factory)["subscriptions"]
        recipient = next(s for s in channels if s["channel_state"] == "active")
        chat, user = recipient["project_chat_id"], recipient["user_open_id"]
        set_subscription(chat, user, True, session_factory=self.factory)
        plan_attention(session_factory=self.factory)
        chosen = self.notices()[0].key
        with self.factory.begin() as session:
            session.execute(
                update(SyncOperation)
                .where(SyncOperation.key != chosen)
                .values(next_attempt_at=datetime.now(timezone.utc) + timedelta(hours=1))
            )
        first = claim_operation(session_factory=self.factory)
        self.assertEqual(first["key"], chosen)
        set_subscription(chat, user, False, session_factory=self.factory)
        with self.assertRaises(BoardProblem) as error:
            reserve_external_write(
                first, settings=self.settings, session_factory=self.factory
            )
        self.assertEqual(error.exception.code, "ATTENTION_UNSUBSCRIBED")
        finish_operation(
            first,
            state="superseded",
            error=error.exception.code,
            session_factory=self.factory,
        )
        set_subscription(chat, user, True, session_factory=self.factory)
        plan_attention(session_factory=self.factory)
        second = claim_operation(session_factory=self.factory)
        self.assertTrue(
            reserve_external_write(
                second, settings=self.settings, session_factory=self.factory
            )
        )
        finish_operation(
            second,
            state="needs_confirmation",
            error="MESSAGE_RESULT_UNKNOWN",
            session_factory=self.factory,
        )
        plan_attention(session_factory=self.factory)
        with self.factory.begin() as session:
            row = session.get(SyncOperation, chosen)
            self.assertEqual(row.state, "needs_confirmation")
            row.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        recovered = claim_operation(session_factory=self.factory)
        self.assertFalse(recovered["may_send"])
        self.assertFalse(
            reserve_external_write(
                recovered, settings=self.settings, session_factory=self.factory
            )
        )
