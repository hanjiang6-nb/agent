from uuid import uuid4
from sqlalchemy import select

from app.models.topic import OralTask
from app.models.task_workflow import TaskWorkflow
from app.repositories.analysis_reviews import digest
from app.services.project_board import BoardProblem
from app.services.task_candidates import select_task_candidates
from app.services.task_lifecycle import DecisionInput, decide, view
from app.services.task_bridge import plan_oral_sync
from tests.conversation_fixture import ConversationFixture


class CatalogTests(ConversationFixture):
    def test_partial_catalog_prioritizes_referenced_real_record(self):
        with self.factory() as db:
            all_rows, partial = select_task_candidates(db, self.scope, self.chat)
            self.assertFalse(partial)
            self.assertGreater(len(all_rows), 1)
            for target in all_rows:
                matches, partial = select_task_candidates(
                    db, self.scope, self.chat, texts=[target.fields["任务编号"]], limit=1
                )
                self.assertTrue(partial)
                self.assertEqual(matches[0].record_id, target.record_id)
            rows, _ = select_task_candidates(db, self.scope, "another-group", limit=1)
            self.assertEqual(rows, [])

    def test_partial_catalog_cannot_create_duplicate_without_explicit_decision(self):
        with self.factory.begin() as db:
            oral = db.scalars(select(OralTask)).first()
            rows, partial = select_task_candidates(db, self.scope, self.chat, limit=1)
            self.assertTrue(partial)
            token = digest([[t.record_id, t.version] for t in rows])
            oral.fields = {**oral.fields, "catalog_review": token}
            oral.remote_record_id = None
            oral.sync_state = "pending"
            workflow = db.get(TaskWorkflow, oral.id)
            plan_oral_sync(db, oral, self.settings)
            self.assertIsNone(oral.pending_key)
            self.assertIn("confirm_new_record", view(workflow, oral)["actions"])
            params = dict(expected_revision=workflow.revision, source_hash=oral.chat_source_hash,
                          action="confirm_new_record", reason="已核对当前项目完整的任务表")
            identifier = oral.id
        with self.assertRaises(BoardProblem) as rejected:
            decide(identifier, DecisionInput(**params, request_id=uuid4(), catalog_hash="0"*64), session_factory=self.factory)
        self.assertEqual(rejected.exception.code, "CATALOG_CHANGED")
        result = decide(identifier, DecisionInput(**params, request_id=uuid4(), catalog_hash=token), session_factory=self.factory)
        self.assertEqual(result["decision"]["confirmed_catalog"], token)
