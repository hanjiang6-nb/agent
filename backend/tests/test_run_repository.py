"""真实 PostgreSQL 验证。使用独立临时 schema，不改动业务任务。"""
import unittest
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from sqlalchemy import create_engine, delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from app.db.base import Base
from app.db.connection import database_url
from app.models.run import Run
from app.repositories.runs import create_run, get_run
from app.repositories.run_execution import claim_next_run, finish_run
from app.repositories.run_lease import LEASE_SECONDS, renew_lease
from app.agent.checkpoint import AgentCheckpoint
from app.repositories.run_checkpoint import save_checkpoint


class RunRepositoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = "test_orm_" + uuid4().hex
        cls.engine = create_engine(
            database_url,
            execution_options={"schema_translate_map": {"app": cls.schema}},
        )
        with cls.engine.begin() as connection:
            connection.execute(CreateSchema(cls.schema))
            Base.metadata.create_all(connection)
        cls.factory = sessionmaker(cls.engine, expire_on_commit=False)

    @classmethod
    def tearDownClass(cls):
        try:
            if not cls.schema.startswith("test_orm_"):
                raise RuntimeError("拒绝清理非测试 schema")
            with cls.engine.begin() as connection:
                connection.execute(DropSchema(cls.schema, cascade=True))
        finally:
            cls.engine.dispose()

    def setUp(self):
        with self.factory.begin() as session:
            session.execute(delete(Run))

    def create(self, goal="任务存储验证"):
        return create_run(goal, session_factory=self.factory)

    def claim(self, worker="worker-a"):
        return claim_next_run(worker, session_factory=self.factory)

    def finish(self, run, **changes):
        values = {
            "run_id": run["id"], "worker_id": run["worker_id"],
            "execution_version": run["execution_version"],
            "status": "succeeded", "result": {"answer": "事务测试结果"},
        }
        values.update(changes)
        return finish_run(**values, session_factory=self.factory)

    def test_create_get_and_sql_null(self):
        created = self.create("中文与引号 ' ; -- 原样保存")
        self.assertEqual(created, get_run(created["id"], session_factory=self.factory))
        self.assertEqual(created["status"], "pending")
        with self.factory() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(Run).where(Run.result.is_(None))), 1)

    def test_missing_task(self):
        self.assertIsNone(get_run(uuid4(), session_factory=self.factory))

    def test_empty_queue_and_worker_validation(self):
        self.assertIsNone(self.claim())
        with self.assertRaises(ValueError):
            self.claim(" ")

    def test_two_claimers_twenty_tasks(self):
        expected = {self.create(str(i))["id"] for i in range(20)}
        barrier = Barrier(2)

        def drain(worker):
            barrier.wait(timeout=10)
            claimed = []
            while (run := self.claim(worker)) is not None:
                claimed.append(run)
            return claimed

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(drain, name) for name in ("worker-a", "worker-b")]
            claimed = [run for future in futures for run in future.result(timeout=30)]
        self.assertEqual(len(claimed), 20)
        self.assertEqual({run["id"] for run in claimed}, expected)
        self.assertTrue(all(run["status"] == "running" and run["execution_version"] == 1 for run in claimed))

    def test_locked_row_is_skipped(self):
        first, second = self.create("first"), self.create("second")
        with self.factory.begin() as holder:
            holder.scalars(select(Run).where(Run.id == first["id"]).with_for_update()).one()
            self.assertEqual(self.claim()["id"], second["id"])
        self.assertEqual(self.claim()["id"], first["id"])

    def test_finish_requires_owner_version_and_running(self):
        self.create()
        claimed = self.claim()
        self.assertFalse(self.finish(claimed, worker_id="other-worker"))
        self.assertFalse(self.finish(claimed, execution_version=0))
        self.assertTrue(self.finish(claimed))
        self.assertFalse(self.finish(claimed))
        saved = get_run(claimed["id"], session_factory=self.factory)
        self.assertEqual(saved["result"], {"answer": "事务测试结果"})
        self.assertEqual(saved["status"], "succeeded")

    def test_old_version_cannot_overwrite_new_version(self):
        self.create()
        claimed = self.claim()
        with self.factory.begin() as session:
            session.execute(update(Run).where(Run.id == claimed["id"]).values(execution_version=2))
        self.assertFalse(self.finish(claimed))
        self.assertTrue(self.finish(claimed, execution_version=2))

    def test_failure_and_unknown_result_states(self):
        for status in ("failed", "needs_attention"):
            with self.subTest(status=status):
                self.create()
                claimed = self.claim()
                self.assertTrue(self.finish(claimed, status=status, result=None, error="需要核验"))
                saved = get_run(claimed["id"], session_factory=self.factory)
                self.assertEqual(saved["status"], status)
                self.assertIsNone(saved["result"])
                with self.factory() as session:
                    self.assertIsNotNone(session.scalar(select(Run.id).where(Run.id == claimed["id"], Run.result.is_(None))))

    def test_invalid_completion_does_not_change_task(self):
        self.create()
        claimed = self.claim()
        for changes in ({"status": "pending"}, {"result": None}, {"result": {"value": float("nan")}}, {"status": "failed", "error": " "}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.finish(claimed, **changes)
        self.assertEqual(get_run(claimed["id"], session_factory=self.factory)["status"], "running")

    def test_database_constraint_rolls_back(self):
        with self.assertRaises(IntegrityError):
            self.create(" ")
        self.create("有效目标")
        with self.factory() as session:
            self.assertEqual(session.scalar(select(func.count()).select_from(Run)), 1)

    def renew(self, run, **changes):
        values = {
            "run_id": run["id"], "worker_id": run["worker_id"],
            "execution_version": run["execution_version"],
        }
        values.update(changes)
        return renew_lease(**values, session_factory=self.factory)

    def test_claim_and_renew_lease(self):
        self.create()
        run = self.claim()
        duration = (run["lease_expires_at"] - run["heartbeat_at"]).total_seconds()
        self.assertAlmostEqual(duration, LEASE_SECONDS, delta=1)
        self.assertTrue(self.renew(run))
        with self.factory() as session:
            saved = session.get(Run, run["id"])
            self.assertGreater(saved.heartbeat_at, run["heartbeat_at"])
            self.assertGreater(saved.lease_expires_at, run["lease_expires_at"])

    def test_renew_requires_owner_and_version(self):
        self.create()
        run = self.claim()
        self.assertFalse(self.renew(run, worker_id="wrong-worker"))
        self.assertFalse(self.renew(run, execution_version=0))
        with self.factory() as session:
            self.assertEqual(session.get(Run, run["id"]).heartbeat_at, run["heartbeat_at"])

    def test_expired_lease_cannot_renew_or_finish(self):
        self.create()
        run = self.claim()
        with self.factory.begin() as session:
            session.execute(update(Run).where(Run.id == run["id"]).values(
                lease_expires_at=func.clock_timestamp() - timedelta(seconds=1)
            ))
        self.assertFalse(self.renew(run))
        self.assertFalse(self.finish(run))
        self.assertEqual(get_run(run["id"], session_factory=self.factory)["status"], "running")

    def test_finish_clears_lease_and_blocks_heartbeat(self):
        self.create()
        run = self.claim()
        self.assertTrue(self.finish(run))
        self.assertFalse(self.renew(run))
        with self.factory() as session:
            saved = session.get(Run, run["id"])
            self.assertIsNone(saved.lease_expires_at)
            self.assertIsNotNone(saved.heartbeat_at)

    def test_expiration_while_waiting_for_row_lock(self):
        # 真实行锁竞争：请求发起时有效，拿到锁时已过期。
        for operation in (self.renew, self.finish, self.save):
            with self.subTest(operation=operation.__name__):
                self.create()
                run = self.claim()
                with self.factory.begin() as session:
                    session.execute(update(Run).where(Run.id == run["id"]).values(
                        lease_expires_at=func.clock_timestamp() + timedelta(seconds=2)
                    ))
                with ThreadPoolExecutor(max_workers=1) as pool:
                    with self.factory.begin() as holder:
                        holder.execute(select(Run.id).where(Run.id == run["id"]).with_for_update()).one()
                        future = pool.submit(operation, run)
                        holder.execute(select(func.pg_sleep(3)))
                        self.assertFalse(future.done(), "请求应在等待真实数据库行锁")
                    self.assertFalse(future.result(timeout=10), "取得行锁后必须重新检查租约期限")

    def save(self, run, sequence=1, **changes):
        checkpoint = AgentCheckpoint(
            sequence=sequence, phase="model_ready", round_number=1,
            max_model_rounds=5, messages=[{"role": "user", "content": run["goal"]}],
            steps=[], tool_trace=[],
        )
        values = dict(run_id=run["id"], worker_id=run["worker_id"],
                      execution_version=run["execution_version"], checkpoint=checkpoint)
        values.update(changes)
        return save_checkpoint(**values, session_factory=self.factory)

    def test_checkpoint_sequence_and_committed_visibility(self):
        self.create()
        run = self.claim()
        self.assertFalse(self.save(run, sequence=2))
        self.assertTrue(self.save(run))
        self.assertFalse(self.save(run))
        self.assertFalse(self.save(run, sequence=3))
        self.assertTrue(self.save(run, sequence=2))
        with self.factory() as session:
            checkpoint = session.get(Run, run["id"]).checkpoint
            self.assertEqual(checkpoint["sequence"], 2)
            self.assertEqual(checkpoint["messages"][0]["content"], run["goal"])

    def test_checkpoint_requires_owner_version_and_lease(self):
        self.create()
        run = self.claim()
        self.assertFalse(self.save(run, worker_id="old-worker"))
        self.assertFalse(self.save(run, execution_version=0))
        with self.factory.begin() as session:
            session.execute(update(Run).where(Run.id == run["id"]).values(
                lease_expires_at=func.clock_timestamp() - timedelta(seconds=1)
            ))
        self.assertFalse(self.save(run))
        with self.factory() as session:
            self.assertIsNone(session.get(Run, run["id"]).checkpoint)

    def test_checkpoint_not_updated_after_finish(self):
        self.create()
        run = self.claim()
        self.assertTrue(self.save(run))
        self.assertTrue(self.finish(run))
        self.assertFalse(self.save(run, sequence=2))
        with self.factory() as session:
            self.assertEqual(session.get(Run, run["id"]).checkpoint["sequence"], 1)

    def test_concurrent_checkpoint_writes_have_one_winner(self):
        self.create()
        run = self.claim()
        barrier = Barrier(2)

        def submit():
            barrier.wait(timeout=10)
            return self.save(run)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit) for _ in range(2)]
            self.assertEqual(sorted(f.result(timeout=10) for f in futures), [False, True])

    def expire(self, run):
        with self.factory.begin() as session:
            session.execute(update(Run).where(Run.id == run["id"]).values(
                lease_expires_at=func.clock_timestamp() - timedelta(seconds=1)
            ))

    def test_takeover_preserves_checkpoint_and_first_start(self):
        self.create()
        old = self.claim("worker-a")
        self.assertEqual(old["claim_kind"], "new")
        self.assertTrue(self.save(old))
        with self.factory() as session:
            snapshot = session.get(Run, old["id"]).checkpoint
        self.expire(old)
        new = self.claim("worker-b")
        self.assertEqual(new["id"], old["id"])
        self.assertEqual(new["claim_kind"], "recovered")
        self.assertEqual(new["worker_id"], "worker-b")
        self.assertEqual(new["execution_version"], old["execution_version"] + 1)
        self.assertEqual(new["started_at"], old["started_at"])
        self.assertEqual(new["checkpoint"], snapshot)
        self.assertGreater(new["lease_expires_at"], old["lease_expires_at"])

    def test_takeover_does_not_claim_valid_lease_or_terminal_tasks(self):
        self.create()
        active = self.claim()
        self.assertIsNone(self.claim("worker-b"))
        self.assertTrue(self.finish(active))
        self.expire(active)
        self.assertIsNone(self.claim("worker-b"))

    def test_two_workers_racing_for_expired_run_have_one_winner(self):
        self.create()
        old = self.claim()
        self.expire(old)
        barrier = Barrier(2)

        def take(worker):
            barrier.wait(timeout=10)
            return self.claim(worker)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(take, worker) for worker in ("worker-b", "worker-c")]
            winners = [run for future in futures if (run := future.result(timeout=10)) is not None]
        self.assertEqual(len(winners), 1)
        self.assertEqual(winners[0]["id"], old["id"])
        self.assertEqual(winners[0]["execution_version"], 2)

    def test_old_execution_cannot_write_after_takeover(self):
        self.create()
        old = self.claim("worker-a")
        self.assertTrue(self.save(old))
        self.expire(old)
        new = self.claim("worker-b")
        self.assertFalse(self.renew(old))
        self.assertFalse(self.save(old, sequence=2))
        self.assertFalse(self.finish(old))
        self.assertTrue(self.renew(new))
        self.assertTrue(self.save(new, sequence=2))
        self.assertTrue(self.finish(new))

    def test_locked_expired_task_is_skipped(self):
        self.create("expired")
        old = self.claim()
        self.expire(old)
        new_task = self.create("pending")
        with self.factory.begin() as holder:
            holder.execute(select(Run.id).where(Run.id == old["id"]).with_for_update()).one()
            self.assertEqual(self.claim("worker-b")["id"], new_task["id"])
        self.assertEqual(self.claim("worker-b")["id"], old["id"])

    def test_renewed_task_is_not_taken_over(self):
        self.create()
        old = self.claim()
        self.assertTrue(self.renew(old))
        self.assertIsNone(self.claim("worker-b"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
