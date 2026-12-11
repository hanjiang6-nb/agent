"""真实千问/飞书快照 + 对抗式输入 + PostgreSQL；不替换外部客户端。"""

import os
from unittest import skipUnless
import asyncio
from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
import unittest
from uuid import uuid4
from sqlalchemy import select, func

from app.agent.delegation import duty_snapshot, resolve_subject, validate_assignments
from app.agent.employee_graph import EmployeeGraphRuntime, EmployeeCheckpoint
from app.agent.topic_contracts import validate_topics
from app.core.errors import CheckpointRecoveryError
from app.models.responsibility import Responsibility, ResponsibilityVersion
from app.models.run import Run
from app.repositories.topics import publish_topics
from app.repositories.run_execution import claim_next_run
from app.repositories.run_checkpoint import save_checkpoint
from app.repositories.runs import create_run
from tests.conversation_fixture import ConversationFixture


def live_sample():
    data = json.loads(
        Path("var/verification/employee-graph/live.json").read_text(encoding="utf-8")
    )
    assert (
        data["context"]["employee_graph_version"] == 4
    ), "先完成带成员工具的真实千问验证"
    return data


@skipUnless(os.environ.get("RUN_PRIVATE_FEISHU_REPLAYS") == "1", "Requires authorized local Feishu verification data.")
class EmployeeGraphTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.live = live_sample()

    def setUp(self):
        self.context = deepcopy(self.live["context"])
        self.result = deepcopy(self.live["result"])
        self.report = self.result["conversation"]
        self.state = deepcopy(self.live["checkpoints"][-1]["state"])
        self.directory = self.state["directory"]
        self.duties = duty_snapshot(self.report, self.context, self.directory)
        self.chat = self.context["chat_id"]
        self.members = self.directory["members"][self.chat]
        self.sender = next(iter(self.members))
        self.message = next(
            m for m in self.context["messages"] if m["sender_id"] == self.sender
        )

    def choices(self):
        return {
            "assignments": [
                {
                    k: v
                    for k, v in a.items()
                    if k in ("topic_key", "strategy", "duty_id", "reason")
                }
                for a in self.result["employee_graph"]["assignments"]
            ]
        }

    def validate(self, choices, duties=None, report=None):
        return validate_assignments(
            choices,
            report or self.report,
            self.context,
            self.duties if duties is None else duties,
            self.directory,
        )

    def test_real_participant_tool_precedes_topic_submission(self):
        trace = [t["name"] for t in self.result["tool_trace"] if t["result"].get("ok")]
        self.assertLess(
            trace.index("get_group_participants"), trace.index("submit_topics")
        )
        roster = self.result["participants"]
        self.assertEqual(roster["counts"]["human_count"], len(roster["members"]))
        self.assertEqual(
            roster["counts"]["bot_count"],
            len(roster["bots"]) + roster["counts"]["unknown_bots"],
        )

    def test_first_person_binds_sender_not_position(self):
        value = resolve_subject("我", self.message, self.members)
        self.assertEqual(value["id"], self.sender)
        self.assertNotIn("publisher", value)

    def test_unknown_remaining_member_not_guessed(self):
        value = resolve_subject("剩下的一个", self.message, self.members, self.sender)
        self.assertIsNone(value)
        self.assertTrue(
            all(
                d["person"] is None for d in self.duties if d["subject"] == "剩下的一个"
            )
        )

    def test_duplicate_display_name_not_resolved(self):
        name = self.members[self.sender]
        members = {**self.members, "adversarial_duplicate_identity": name}
        self.assertIsNone(resolve_subject(name, self.message, members))

    def test_foreign_identity_cannot_be_injected(self):
        name = self.members[self.sender]
        self.assertIsNone(
            resolve_subject(name, self.message, self.members, "foreign_open_id")
        )

    def test_bot_identity_separate_from_human(self):
        bots = self.directory["bots"][self.chat]
        self.assertTrue(bots)
        result = resolve_subject(
            bots[0]["name"], self.message, self.members, bots[0]["id"], bots
        )
        self.assertEqual(result["kind"], "bot")

    def test_duties_are_not_task_announcements(self):
        self.assertTrue(
            [t for t in self.report["topics"] if t["kind"] == "responsibility"]
        )
        for topic in self.report["topics"]:
            if topic["kind"] == "responsibility":
                self.assertIsNone(topic["task"])
        validate_topics({"topics": self.report["topics"]}, self.context)

    def test_historical_assignment_cannot_be_promoted_to_duty(self):
        failed = json.loads(
            Path(
                "var/verification/employee-graph/failed-scope-reclassification.json"
            ).read_text(encoding="utf-8")
        )
        with self.assertRaises(ValueError):
            validate_topics(
                {"topics": failed["result"]["conversation"]["topics"]}, self.context
            )

    def test_future_duty_cannot_reassign_old_task(self):
        report = deepcopy(self.report)
        task = next(t for t in report["topics"] if t["kind"] == "task")
        task["task"]["assignee"] = None
        payload = self.choices()
        next(a for a in payload["assignments"] if a["topic_key"] == task["key"]).update(
            strategy="responsibility", duty_id=self.duties[0]["id"]
        )
        with self.assertRaisesRegex(ValueError, "生效|替换"):
            self.validate(payload, report=report)

    def test_cross_group_duty_rejected(self):
        report = deepcopy(self.report)
        task = next(t for t in report["topics"] if t["kind"] == "task")
        task["task"]["assignee"] = None
        duties = deepcopy(self.duties)
        duties[0]["chat_id"] = "foreign_group"
        payload = self.choices()
        next(a for a in payload["assignments"] if a["topic_key"] == task["key"]).update(
            strategy="responsibility", duty_id=duties[0]["id"]
        )
        with self.assertRaisesRegex(ValueError, "范围"):
            self.validate(payload, duties, report)

    def test_missing_or_duplicate_plan_rejected(self):
        with self.assertRaises(ValueError):
            self.validate({"assignments": []})
        payload = self.choices()
        payload["assignments"].append(deepcopy(payload["assignments"][0]))
        with self.assertRaises(ValueError):
            self.validate(payload)

    def test_completed_checkpoint_reuses_real_result(self):
        result = asyncio.run(
            EmployeeGraphRuntime(self.context).run(
                self.live["goal"], checkpoint_data=self.live["checkpoints"][-1]
            )
        )
        self.assertEqual(result, self.result)

    def test_validation_boundary_resumes_without_repeating_agents(self):
        checkpoint = next(
            c for c in self.live["checkpoints"] if c["stage"] == "validate"
        )
        result = asyncio.run(
            EmployeeGraphRuntime(self.context).run(
                self.live["goal"], checkpoint_data=checkpoint
            )
        )
        self.assertEqual(result, self.result)

    def test_altered_goal_and_result_cannot_resume(self):
        checkpoint = deepcopy(self.live["checkpoints"][-1])
        with self.assertRaises(CheckpointRecoveryError):
            asyncio.run(
                EmployeeGraphRuntime(self.context).run(
                    "不同任务目标", checkpoint_data=checkpoint
                )
            )
        checkpoint["state"]["result"]["employee_graph"]["assignments"][0]["person"] = {
            "id": "foreign"
        }
        with self.assertRaises(CheckpointRecoveryError):
            asyncio.run(
                EmployeeGraphRuntime(self.context).run(
                    self.live["goal"], checkpoint_data=checkpoint
                )
            )


class EmployeePersistenceTests(ConversationFixture):
    def test_real_duties_commit_and_replay_without_duplicates(self):
        data = live_sample()
        with self.factory.begin() as session:
            run = Run(
                id=uuid4(),
                kind="conversation_link",
                title="真实图结果隔离发布",
                goal=data["goal"],
                input_data=data["context"],
                result=data["result"],
                status="succeeded",
            )
            session.add(run)
            session.flush()
            publish_topics(session, run)
            session.flush()
            first_versions = session.scalar(
                select(func.count()).select_from(ResponsibilityVersion)
            )
            for _ in range(2):
                publish_topics(session, run)
            count = session.scalar(select(func.count()).select_from(Responsibility))
            versions = session.scalar(
                select(func.count()).select_from(ResponsibilityVersion)
            )
            self.assertEqual(count, len(data["result"]["employee_graph"]["duties"]))
            self.assertEqual(
                versions,
                first_versions,
                "再次发布同一真实结果不得生成新版本；首次更换真实样本允许产生版本",
            )

    def test_graph_checkpoint_rejects_expired_worker_after_takeover(self):
        data = live_sample()
        created = create_run(data["goal"], session_factory=self.factory)
        task = claim_next_run("graph-worker-a", session_factory=self.factory)
        self.assertEqual(task["id"], created["id"])
        cp = EmployeeCheckpoint.model_validate(data["checkpoints"][-1]).model_copy(
            update={"sequence": 1}
        )
        self.assertTrue(
            save_checkpoint(
                task["id"],
                "graph-worker-a",
                task["execution_version"],
                cp,
                session_factory=self.factory,
            )
        )
        with self.factory.begin() as session:
            session.get(Run, task["id"]).lease_expires_at = func.now() - timedelta(
                seconds=1
            )
        replacement = claim_next_run("graph-worker-b", session_factory=self.factory)
        cp = cp.model_copy(update={"sequence": 2})
        self.assertFalse(
            save_checkpoint(
                task["id"],
                "graph-worker-a",
                task["execution_version"],
                cp,
                session_factory=self.factory,
            )
        )
        self.assertTrue(
            save_checkpoint(
                task["id"],
                "graph-worker-b",
                replacement["execution_version"],
                cp,
                session_factory=self.factory,
            )
        )
