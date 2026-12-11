"""Private intent decisions against archived real model answers and their actual reminder candidates."""

import os
from unittest import skipUnless
from copy import deepcopy
import json
from pathlib import Path
from uuid import UUID
from unittest import TestCase
from sqlalchemy import text
from app.agent.private_question import PrivateQuestionIntent, interpret
from app.db.session import SessionLocal
from app.models.run import Run


@skipUnless(os.environ.get("RUN_PRIVATE_FEISHU_REPLAYS") == "1", "Requires an authorized local database, Feishu group or retained verification files.")
class PrivateQuestionIntentTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = json.loads(
            Path(
                "var/verification/project-attention/private-question-intent.json"
            ).read_text(encoding="utf-8")
        )
        with SessionLocal() as session:
            session.execute(text("SET TRANSACTION READ ONLY"))
            run = session.get(Run, UUID(cls.report["archived_run_id"]))
            cls.context = deepcopy(run.input_data)
            cls.original = run.goal
        cls.target = next(
            n
            for n in cls.context["recent_reminders"]
            if n["alert_id"] == cls.report["specific_alert_id"]
        )

    def test_two_actual_runs_clarify_and_ordinary_and_specific_controls_remain_answerable(
        self,
    ):
        self.assertTrue(self.report["original_checkpoint_equal"])
        cases = self.report["results"]
        for key in ("ambiguous", "ambiguous_repeat"):
            case = cases[key]
            self.assertEqual(case["question"], self.original)
            self.assertEqual(case["intent"]["kind"], "clarification")
            self.assertIsNone(case["intent"]["reminder_id"])
            self.assertTrue(case["answer"]["follow_up"])
            self.assertEqual(case["answer"]["source_ids"], [])
        general = cases["independent"]
        self.assertEqual(general["intent"]["kind"], "project_question")
        self.assertTrue(
            any(key.startswith("duty:") for key in general["answer"]["source_ids"])
        )
        specific = cases["specific"]
        self.assertEqual(specific["intent"]["reminder_id"], self.target["alert_id"])
        self.assertTrue(
            set(specific["answer"]["source_ids"]) & set(self.target["source_ids"])
        )
        self.assertTrue(
            all(case["completed_checkpoint_equal"] for case in cases.values())
        )

    def test_a_model_guess_with_a_real_quote_is_not_a_unique_reference(self):
        proposal = PrivateQuestionIntent(
            kind="reminder_question",
            request_quote=self.original,
            reminder_id=self.target["alert_id"],
            subject_quote=self.original,
            requested_fact_quote=self.original,
            clarification=None,
        )
        result = interpret(proposal, self.original, self.context)
        self.assertEqual(result["kind"], "clarification")
        self.assertIsNone(result["reminder_id"])
        missing_cue = proposal.model_copy(update={"subject_quote": None})
        self.assertEqual(
            interpret(missing_cue, self.original, self.context)["basis"],
            "no_unique_reference",
        )

    def test_identifying_a_task_and_expressing_an_information_need_are_separate(self):
        code = self.target["task_code"]
        goal = code + "还差什么？"
        specific = PrivateQuestionIntent(
            kind="reminder_question",
            request_quote=goal,
            reminder_id=self.target["alert_id"],
            subject_quote=code,
            requested_fact_quote="还差什么",
            clarification=None,
        )
        self.assertEqual(
            interpret(specific, goal, self.context)["kind"], "reminder_question"
        )
        name_only = specific.model_copy(
            update={"request_quote": code, "requested_fact_quote": None}
        )
        self.assertEqual(
            interpret(name_only, code, self.context)["basis"],
            "missing_information_request",
        )
        shared = deepcopy(self.context)
        other = next(
            n
            for n in shared["recent_reminders"]
            if n["alert_id"] != self.target["alert_id"]
        )
        other["title"] += code
        self.assertEqual(
            interpret(specific, goal, shared)["basis"], "no_unique_reference"
        )

    def test_previous_explicit_selection_resolves_an_elliptical_new_question(self):
        current = {
            **self.context,
            "previously_selected_reminder": {"alert_id": self.target["alert_id"]},
        }
        question = "那还差什么？"
        inferred = PrivateQuestionIntent(
            kind="reminder_question",
            request_quote=question,
            requested_fact_quote="还差什么",
            reminder_id=self.target["alert_id"],
            subject_quote=None,
            clarification=None,
        )
        self.assertEqual(
            interpret(inferred, question, current)["kind"], "reminder_question"
        )
