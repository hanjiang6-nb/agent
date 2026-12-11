from uuid import UUID, uuid4

from sqlalchemy import select

from app.models.feishu import FeishuMessage
from app.services.project_attention import subscription_view
from app.services.project_questions import create_session, enqueue_question, list_sessions
from tests.attention_fixture import AttentionFixture


class AssistantSessionTests(AttentionFixture):
    def test_recent_conversation_names_and_repeat_creation_are_scoped_to_reader(self):
        item = subscription_view(session_factory=self.factory)["items"][0]
        chat = item["project_chat_id"]
        reader = "operator:history-reader"
        request = uuid4()
        def open_chat(actor):
            return create_session(chat, actor, client_request_id=request, session_factory=self.factory)

        ordinary = open_chat(reader)
        self.assertEqual(ordinary["id"], open_chat(reader)["id"])
        self.assertNotEqual(ordinary["id"], open_chat("operator:other-reader")["id"])
        with self.factory() as db:
            first_question = db.scalar(
                select(FeishuMessage.text)
                .where(FeishuMessage.chat_id == chat, FeishuMessage.sender_type == "user",
                       FeishuMessage.deleted.is_(False), FeishuMessage.text != "")
                .order_by(FeishuMessage.create_time_ms.desc()).limit(1)
            )
        self.assertTrue(first_question)
        enqueue_question(UUID(ordinary["id"]), reader, uuid4(), first_question, 0, session_factory=self.factory)
        focused = create_session(chat, reader, alert_id=item["attention_id"], session_factory=self.factory)
        enqueue_question(UUID(focused["id"]), reader, uuid4(), "这项工作需要跟进什么？", 0,
                         session_factory=self.factory)
        latest = list_sessions(reader, chat, session_factory=self.factory)
        self.assertEqual([row["id"] for row in latest], [focused["id"], ordinary["id"]])
        self.assertEqual([row["title"] for row in latest], [item["title"], first_question[:160]])
        self.assertGreaterEqual(latest[0]["updated_at"], latest[1]["updated_at"])
