"""Exercise the real Worker clock and outbox against an isolated copy of the project data."""

import asyncio
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path

from sqlalchemy import func, select

from app.models.private_chat import PrivateChannel
from app.models.sync_operation import SyncOperation
from app.models.task_sync import ProjectTask, TaskSyncState
from app.services.deadline_triggers import PROJECT_TIME, current_deadlines, deadline_item
from app.services.project_attention import plan_attention, set_subscription, validate_attention_delivery
from app.services.project_board import BoardProblem
from app.worker import poll_job
from tests.attention_fixture import AttentionFixture


class DeadlineTriggerTests(AttentionFixture):
    def setUp(self):
        super().setUp()
        with self.factory.begin() as session:
            channel = session.scalars(select(PrivateChannel).where(
                PrivateChannel.scope == self.scope, PrivateChannel.state == "active",
                PrivateChannel.project_chat_id.in_(self.settings.allowed_chat_ids),
                PrivateChannel.chat_id.is_not(None),
            )).first()
            self.assertIsNotNone(channel, "需要已接通的真实项目私聊")
            self.chat, self.user = channel.project_chat_id, channel.user_id
            task = session.scalars(select(ProjectTask).where(
                ProjectTask.scope == self.scope, ProjectTask.deleted.is_(False),
                ProjectTask.fields["来源群ID"].as_string() == self.chat,
                ProjectTask.fields["状态"].as_string() == "进行中",
            )).first()
            self.assertIsNotNone(task, "需要当前群内正在进行的任务")
            self.record = task.record_id
            self.fields = dict(task.fields)
            session.get(TaskSyncState, self.scope).deadline_mode = "datetime"
        set_subscription(self.chat, self.user, True, session_factory=self.factory)

    def update_task(self, **fields):
        with self.factory.begin() as session:
            task = session.get(ProjectTask, (self.scope, self.record))
            task.fields = {**task.fields, **fields}
            task.version += 1

    def receipts(self):
        with self.factory() as session:
            return session.scalars(select(SyncOperation).where(
                SyncOperation.scope == self.scope, SyncOperation.chat_id == self.chat,
                SyncOperation.payload["attention_id"].as_string() == "deadline:" + self.record,
                SyncOperation.payload["private_user_id"].as_string() == self.user,
            ).order_by(SyncOperation.created_at)).all()

    def test_wall_clock_drives_worker_without_page_then_revalidates(self):
        with self.factory() as session:
            now = session.scalar(select(func.now()))
        # Set a test deadline on the cloned, real business row. No client, clock or transport is mocked.
        self.update_task(截止日期=int((now + timedelta(seconds=4)).timestamp() * 1000))
        plan = partial(plan_attention, session_factory=self.factory)
        async def observe_worker():
            stop = asyncio.Event()
            job = asyncio.create_task(poll_job(stop, plan))
            try:
                async with asyncio.timeout(18):
                    while len(await asyncio.to_thread(self.receipts)) < 2:
                        await asyncio.sleep(.25)
            finally:
                stop.set()
                await job
        asyncio.run(observe_worker())
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: plan(), range(2)))
        early, due = self.receipts()
        self.assertIn("截止前提醒", early.payload["text"])
        self.assertIn("截止节点提醒", due.payload["text"])
        self.assertEqual((early.state, due.state), ("ready", "ready"))
        self.assertIsNone(due.message_id)
        current = {"key": due.key, "payload": due.payload, "scope": self.scope, "chat_id": self.chat}
        with self.factory() as session:
            validate_attention_delivery(session, current, self.settings)
            with self.assertRaises(BoardProblem):
                validate_attention_delivery(session, {**current, "key": early.key, "payload": early.payload}, self.settings)
        self.update_task(状态="已完成")
        with self.factory() as session, self.assertRaises(BoardProblem) as completed:
            validate_attention_delivery(session, current, self.settings)
        if report := os.getenv("DEADLINE_VERIFICATION_REPORT"):
            Path(report).write_text(json.dumps({
                "source": "同库隔离 schema 内的一条真实在办任务；仅在副本设置测试截止时刻",
                "task": self.fields["任务名称"],
                "webpage_open": False,
                "clock": "PostgreSQL now()",
                "worker_loop": "app.worker.poll_job -> plan_attention",
                "deadline": (now + timedelta(seconds=4)).isoformat(),
                "outbox": [{"kind": label, "recorded": row.created_at.isoformat(),
                            "state": row.state, "attempts": row.attempts, "message_id": row.message_id}
                           for label, row in (("截止前", early), ("截止节点", due))],
                "after_two_concurrent_scans": len(self.receipts()),
                "after_completion": completed.exception.code,
            }, ensure_ascii=False, indent=2), encoding="utf-8")

    def test_restart_emits_current_phase_only_and_withdraws_stale_task(self):
        now = datetime.now(timezone.utc)
        self.update_task(截止日期=int((now - timedelta(days=3)).timestamp() * 1000))
        plan_attention(session_factory=self.factory)
        row, = self.receipts()
        self.assertIn("逾期跟进", row.payload["text"])
        self.assertIsNone(row.message_id)
        self.update_task(截止日期=int((now + timedelta(days=5)).timestamp() * 1000))
        with self.factory() as session:
            self.assertFalse(current_deadlines(session, self.scope, self.chat, record_id=self.record))
            with self.assertRaises(BoardProblem):
                validate_attention_delivery(session, {"key": row.key, "payload": row.payload,
                    "scope": self.scope, "chat_id": self.chat}, self.settings)
        self.update_task(截止日期=int(now.timestamp() * 1000))
        with self.factory.begin() as session:
            session.get(TaskSyncState, self.scope).last_success_at = now - timedelta(minutes=5)
        plan_attention(session_factory=self.factory)
        self.assertEqual(len(self.receipts()), 1)

    def test_date_only_and_no_deadline(self):
        cutoff = datetime(2026, 12, 11, 9, tzinfo=PROJECT_TIME)
        fields = {**self.fields, "截止日期": int(cutoff.replace(hour=0).timestamp()*1000)}
        for offset, expected in [
            (timedelta(days=-1, microseconds=-1), None),
            (timedelta(days=-1), "deadline_approaching"),
            (timedelta(), "deadline_due"),
            (timedelta(days=1), "deadline_overdue"),
        ]:
            with self.subTest(offset=offset):
                item = deadline_item(self.record, fields, self.chat, cutoff + offset, mode="date")
                self.assertEqual(item and item["kind"], expected)
        midnight = cutoff.replace(hour=0)
        self.assertEqual(deadline_item(self.record, fields, self.chat, midnight, mode="datetime")["kind"], "deadline_due")
        self.assertIsNone(deadline_item(self.record, {**fields, "截止日期": None}, self.chat, cutoff, mode="date"))
        self.assertIsNone(deadline_item(self.record, fields, "", cutoff, mode="date"))
        self.assertIsNone(deadline_item(self.record, fields, self.chat, cutoff, mode="unknown"))
