from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from sqlalchemy import select, func
from app.models.investigation import Investigation
from app.models.project_analysis import ProjectAnalysis
from app.models.run import Run
from app.models.task_sync import TaskSyncState
from app.repositories.investigations import advance, ensure_case
from tests.conversation_fixture import ConversationFixture


class InvestigationTests(ConversationFixture):
    def start(self):
        with self.factory.begin() as session:
            case = ensure_case(session, self.scope, self.record_id)
            advance(session, case, self.settings)
            return case.id, case.active_run_id

    def test_same_name_oral_task_not_injected_into_existing_risk_task(self):
        _, run_id = self.start()
        with self.factory() as session:
            self.assertFalse(session.get(Run, run_id).input_data["messages"])

    def test_concurrent_starts_and_repeated_observation_reuse_one_run(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.start(), range(4)))
        self.assertEqual(len(set(results)), 1)
        self.assertIsNotNone(results[0][1])
        self.assertEqual(self.start(), results[0])

    def test_sync_outage_holds_result_until_source_recovers(self):
        case_id, run_id = self.start()
        with self.factory.begin() as session:
            case, run = session.get(Investigation, case_id), session.get(Run, run_id)
            run.status, run.result = "succeeded", self.analysis_result
            state = session.get(TaskSyncState, self.scope)
            state.last_success_at = datetime.now(timezone.utc) - timedelta(seconds=200)
            session.flush()
            advance(session, case, self.settings)
            self.assertIsNone(case.published_run_id)
            state.last_success_at = datetime.now(timezone.utc)
            session.flush()
            advance(session, case, self.settings)
            self.assertEqual(case.published_run_id, run_id)

    def test_transaction_rollback_preserves_no_orphan_case(self):
        with self.assertRaises(RuntimeError):
            with self.factory.begin() as session:
                case = ensure_case(session, self.scope, self.record_id)
                advance(session, case, self.settings)
                raise RuntimeError("rollback")
        with self.factory() as session:
            self.assertEqual(
                session.scalar(select(func.count()).select_from(Investigation)), 0
            )
            self.assertEqual(
                session.scalar(select(func.count()).select_from(ProjectAnalysis)), 0
            )
