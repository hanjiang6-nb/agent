"""真实消息作为输入，验证确定性事件投影边界；不替换任何外部客户端。"""

import os
from unittest import SkipTest, skipUnless
from copy import deepcopy
from unittest import TestCase
from uuid import UUID
from pydantic import ValidationError
from app.db.session import SessionLocal
from app.models.run import Run
from app.agent.task_events import normalize_events, verify_projection
from app.agent.topic_contracts import CheckedTopicReport, validate_topics


@skipUnless(os.environ.get("RUN_PRIVATE_FEISHU_REPLAYS") == "1", "Requires an authorized local database, Feishu group or retained verification files.")
class TaskEventTests(TestCase):
    @classmethod
    def setUpClass(cls):
        run_id = os.environ.get("FEISHU_ASSIGNMENT_RUN_ID")
        cls.assignment_message = os.environ.get("FEISHU_ASSIGNMENT_MESSAGE_ID")
        cls.assignee = os.environ.get("FEISHU_ASSIGNMENT_ASSIGNEE")
        if not (run_id and cls.assignment_message and cls.assignee):
            raise SkipTest("Requires the run ID, message ID and assignee from an authorized assignment example.")
        with SessionLocal() as session:
            run = session.get(Run, UUID(run_id))
            cls.context = deepcopy(run.input_data)
            cls.report = {"topics": deepcopy(run.result["conversation"]["topics"])}

    def proposal(self):
        report = deepcopy(self.report)
        topic = next(t for t in report["topics"] if t["kind"] == "task")
        contribution = next(
            c for c in topic["contributions"] if c["message_id"] == self.assignment_message
        )
        contribution["role"] = "assignment"
        topic["task"]["events"] = [
            {
                "kind": "assignment",
                "value": self.assignee,
                "evidence": {
                    "message_id": contribution["message_id"],
                    "quote": contribution["quote"],
                },
            }
        ]
        for field in ("assignee", "due_date", "completion"):
            topic["task"].pop(field, None)
        return report, topic

    def test_one_event_drives_both_field_and_summary(self):
        report, topic = self.proposal()
        result = normalize_events(report, self.context)
        normalized = next(t for t in result["topics"] if t["key"] == topic["key"])
        self.assertEqual(normalized["task"]["assignee"]["value"], self.assignee)
        self.assertIn(f"责任主体：{self.assignee}", normalized["summary"])
        self.assertIsNone(normalized["task"]["due_date"])
        self.assertIsNone(normalized["task"]["completion"])
        verify_projection(normalized, self.context)

    def test_assignment_intent_cannot_omit_event(self):
        report, topic = self.proposal()
        topic["task"]["events"] = []
        with self.assertRaisesRegex(ValueError, "静默丢弃"):
            normalize_events(report, self.context)

    def test_announcement_uses_its_declaration_as_evidence(self):
        report, topic = self.proposal()
        topic["task"].update(reported_status="announced", status_evidence=None)
        result = normalize_events(report, self.context)
        task = next(t["task"] for t in result["topics"] if t["key"] == topic["key"])
        self.assertEqual(task["status_evidence"], task["declaration"])
        validate_topics(result, self.context)

    def test_progress_cannot_reuse_declaration_without_evidence(self):
        for status in ("in_progress", "completed"):
            with self.subTest(status=status):
                report, topic = self.proposal()
                topic["task"].update(reported_status=status, status_evidence=None)
                result = normalize_events(report, self.context)
                with self.assertRaisesRegex(ValueError, "status_evidence"):
                    validate_topics(result, self.context)

    def test_cannot_use_other_topic_message(self):
        report, topic = self.proposal()
        other = next(t for t in report["topics"] if t["kind"] == "chitchat")
        topic["task"]["events"][0]["evidence"] = deepcopy(other["anchor"])
        with self.assertRaises(ValueError):
            normalize_events(report, self.context)

    def test_nonexistent_quote_is_rejected(self):
        report, topic = self.proposal()
        topic["task"]["events"][0]["evidence"]["quote"] = "原文没有这条指令"
        with self.assertRaises(ValueError):
            normalize_events(report, self.context)

    def test_deleted_evidence_cannot_create_assignment(self):
        report, topic = self.proposal()
        context = deepcopy(self.context)
        identifier = topic["task"]["events"][0]["evidence"]["message_id"]
        next(m for m in context["messages"] if m["message_id"] == identifier)[
            "deleted"
        ] = True
        with self.assertRaises(ValueError):
            normalize_events(report, context)

    def test_task_projection_cannot_be_tampered(self):
        report, _ = self.proposal()
        topic = next(
            t
            for t in normalize_events(report, self.context)["topics"]
            if t["kind"] == "task"
        )
        topic["task"]["assignee"] = None
        with self.assertRaisesRegex(ValueError, "投影不一致"):
            verify_projection(topic, self.context)

    def test_summary_cannot_disagree_with_fields(self):
        report, _ = self.proposal()
        topic = next(
            t
            for t in normalize_events(report, self.context)["topics"]
            if t["kind"] == "task"
        )
        topic["summary"] = "任务未指定任何负责人"
        with self.assertRaisesRegex(ValueError, "摘要"):
            verify_projection(topic, self.context)

    def test_model_cannot_double_write_derived_fields(self):
        report, topic = self.proposal()
        CheckedTopicReport.model_validate(report)
        topic["task"]["assignee"] = None
        with self.assertRaises(ValidationError):
            CheckedTopicReport.model_validate(report)

    def test_same_message_cannot_supply_competing_values(self):
        report, topic = self.proposal()
        second = deepcopy(topic["task"]["events"][0])
        second["value"] = "机器"
        topic["task"]["events"].append(second)
        with self.assertRaisesRegex(ValueError, "互相矛盾"):
            normalize_events(report, self.context)
