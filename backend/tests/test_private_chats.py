"""Real private-chat readback and PostgreSQL; no fabricated successful API responses."""

from copy import deepcopy
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
from uuid import uuid4
from sqlalchemy import select, func
from app.models.private_chat import PrivateChannel
from app.models.sync_operation import SyncOperation
from app.models.dialogue import QuestionSession
from app.models.feishu import FeishuMessage
from app.services.private_chats import (
    require_channel,
    private_ingest_allowed,
    queue_private_message,
)
from app.services.business_context import build_business_context
from app.services.project_questions import create_session, question_context
from app.services.project_board import BoardProblem
from app.integrations.feishu.events import ingest_message
from tests.conversation_fixture import ConversationFixture


class PrivateChatTests(ConversationFixture):
    business_sample = True

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        data = json.loads(
            Path("var/verification/private-chat/latest.json").read_text(
                encoding="utf-8"
            )
        )
        cls.binding = next(r for r in data["bindings"] if r["state"] == "active")
        cls.actual = next(
            m for m in data["messages"] if m["sender"]["sender_type"] == "app"
        )
        cls.delivery = next(d for d in data["deliveries"] if d.get("matches"))

    def setUp(self):
        super().setUp()
        binding = deepcopy(self.binding)
        binding["enabled_at"] = datetime.fromisoformat(binding["enabled_at"])
        binding["verified_at"] = datetime.now(timezone.utc)
        with self.factory.begin() as session:
            session.add(PrivateChannel(**binding))

    def test_event_readback_and_polling_share_deduplication(self):
        from app.integrations.feishu.client import FeishuClient
        from app.integrations.feishu.event_receiver import receive_hint

        client = FeishuClient(self.settings)
        try:
            first = receive_hint(
                client,
                self.settings,
                self.binding["chat_id"],
                self.actual["message_id"],
                session_factory=self.factory,
            )
            self.assertEqual(first, "saved")
            again = receive_hint(
                client,
                self.settings,
                self.binding["chat_id"],
                self.actual["message_id"],
                session_factory=self.factory,
            )
            self.assertIn(again, ("duplicate_message", "duplicate_observation"))
            self.assertIn(
                ingest_message(
                    self.actual,
                    self.settings,
                    requested_chat_id=self.binding["chat_id"],
                    session_factory=self.factory,
                ),
                ("duplicate_message", "duplicate_observation"),
            )
            self.assertEqual(
                receive_hint(
                    client,
                    self.settings,
                    self.chat,
                    self.actual["message_id"],
                    session_factory=self.factory,
                ),
                "rejected_source",
            )
            with self.factory.begin() as session:
                row = session.get(PrivateChannel, (self.scope, self.binding["user_id"]))
                row.state = "revoked"
            self.assertEqual(
                receive_hint(
                    client,
                    self.settings,
                    self.binding["chat_id"],
                    self.actual["message_id"],
                    session_factory=self.factory,
                ),
                "rejected_source",
            )
        finally:
            client.close()

    def test_actual_private_message_ingested_but_wrong_sender_rejected(self):
        private = self.binding["chat_id"]
        self.assertEqual(
            ingest_message(
                self.actual,
                self.settings,
                requested_chat_id=private,
                session_factory=self.factory,
            ),
            "saved",
        )
        self.assertIn(
            ingest_message(
                self.actual,
                self.settings,
                requested_chat_id=private,
                session_factory=self.factory,
            ),
            ("duplicate_message", "duplicate_observation"),
        )
        forged = deepcopy(self.actual)
        forged["sender"]["id"] = "outside-user"
        forged["sender"]["sender_type"] = "user"
        self.assertEqual(
            ingest_message(
                forged,
                self.settings,
                requested_chat_id=private,
                session_factory=self.factory,
            ),
            "rejected_source",
        )

    def test_private_outgoing_never_enters_shared_project_memory(self):
        with self.factory.begin() as session:
            before = build_business_context(session, self.scope, self.chat)
            session.add(
                SyncOperation(
                    key="private-audit",
                    scope=self.scope,
                    chat_id=self.chat,
                    kind="notify_chat",
                    state="succeeded",
                    payload=deepcopy(self.delivery["payload"]),
                    message_id=self.delivery["message_id"],
                )
            )
            session.flush()
            after = build_business_context(session, self.scope, self.chat)
            self.assertEqual(before["snapshot_hash"], after["snapshot_hash"])
            self.assertFalse(
                any(
                    n["message_id"] == self.delivery["message_id"]
                    for n in after["assistant_dialogue"]
                )
            )

    def test_stale_revoked_and_wrong_project_grants_rejected(self):
        with self.factory.begin() as session:
            row = session.get(PrivateChannel, (self.scope, self.binding["user_id"]))
            with self.assertRaises(BoardProblem):
                require_channel(
                    session,
                    self.settings,
                    self.scope,
                    row.user_id,
                    project="another-project",
                )
            row.verified_at = datetime.now(timezone.utc) - timedelta(seconds=100)
            with self.assertRaises(BoardProblem):
                require_channel(session, self.settings, self.scope, row.user_id)
            row.verified_at = datetime.now(timezone.utc)
            row.state = "revoked"
            session.flush()
            self.assertFalse(
                private_ingest_allowed(session, self.settings, row.chat_id)
            )

    def test_private_and_group_sessions_are_isolated_and_destination_checked(self):
        actor = "feishu:" + self.binding["user_id"]
        private = create_session(
            self.chat,
            actor,
            channel="feishu_private",
            delivery_chat_id=self.binding["chat_id"],
            session_factory=self.factory,
        )
        group = create_session(
            self.chat, actor, channel="feishu", session_factory=self.factory
        )
        self.assertNotEqual(private["id"], group["id"])
        with self.assertRaises(BoardProblem):
            create_session(
                self.chat,
                actor,
                channel="feishu",
                identifier=private["id"],
                session_factory=self.factory,
            )
        with self.factory() as session:
            row = session.get(QuestionSession, private["id"])
            sources = question_context(session, row)["sources"]
            self.assertNotIn("message:" + self.actual["message_id"], sources)

    def test_duplicate_operator_request_does_not_create_two_sends(self):
        identifier = uuid4()
        args = (
            self.chat,
            self.binding["user_id"],
            self.delivery["payload"]["text"],
            identifier,
        )
        first = queue_private_message(*args, session_factory=self.factory)
        second = queue_private_message(*args, session_factory=self.factory)
        self.assertEqual(first["operation_key"], second["operation_key"])
        with self.factory() as session:
            self.assertEqual(
                session.scalar(select(func.count()).select_from(SyncOperation)), 1
            )
        with self.assertRaises(BoardProblem):
            queue_private_message(
                self.chat,
                self.binding["user_id"],
                "不同内容",
                identifier,
                session_factory=self.factory,
            )
