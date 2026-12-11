"""Use an isolated PostgreSQL copy of the project's real investigations and messages."""

from uuid import UUID

from app.models.dialogue import QuestionSession
from app.models.investigation import Investigation
from app.services.project_attention import subscription_view
from app.services.project_questions import create_session, question_context
from app.services.question_overview import INDEX_SOURCE, overview_current
from tests.attention_fixture import AttentionFixture


class WorkbenchOverviewTests(AttentionFixture):
    def test_free_question_uses_the_same_investigations_as_the_workbench(self):
        view = subscription_view(session_factory=self.factory)
        group = view["items"][0]["project_chat_id"]
        items = [item for item in view["items"] if item["project_chat_id"] == group]
        user = "operator:overview"
        row = create_session(group, user, session_factory=self.factory)
        with self.factory.begin() as db:
            chat = db.get(QuestionSession, UUID(row["id"]))
            before = question_context(db, chat, question="有哪些事项需要跟进？")
            overview = before["attention_overview"]
            self.assertEqual(overview["total"], len(items))
            self.assertEqual(overview["shown"], len(overview["item_sources"]))
            for key, item in zip(overview["item_sources"], items):
                detail = before["sources"][key]
                self.assertIn(item["title"], detail["text"])
                self.assertIn(item["summary"], detail["text"])
                self.assertEqual(detail["version"], item["evidence_version"])
            case = next(i for i in items if i.get("investigation_id"))
            db.get(Investigation, UUID(case["investigation_id"])).status = "monitoring"
            db.flush()
            after = question_context(db, chat)
            self.assertEqual(after["attention_overview"]["total"], len(items) - 1)
            self.assertFalse(overview_current(before, after, {"source_ids": [INDEX_SOURCE]}))
            table = next(k for k in before["sources"] if k.startswith("table:"))
            self.assertTrue(overview_current(before, after, {"source_ids": [table]}))

    def test_group_questions_do_not_get_the_management_overview(self):
        group = next(iter(self.settings.allowed_chat_ids))
        group_session = create_session(
            group, "feishu:reader", channel="feishu", session_factory=self.factory
        )
        with self.factory() as db:
            chat = db.get(QuestionSession, UUID(group_session["id"]))
            context = question_context(db, chat)
            self.assertNotIn("attention_overview", context)
            self.assertNotIn(INDEX_SOURCE, context["sources"])
