"""Actual Feishu readback and its adversarial identity/thread boundaries."""

import os
from unittest import skipUnless
from copy import deepcopy
import json
from pathlib import Path
import unittest
from sqlalchemy import select, func
from app.db.session import SessionLocal
from app.models.sync_operation import SyncOperation
from app.services.bot_dispatch import matches_outgoing
from app.repositories.project_analyses import config_scope


@skipUnless(os.environ.get("RUN_PRIVATE_FEISHU_REPLAYS") == "1", "Requires an authorized local database, Feishu group or retained verification files.")
class FeishuQuestionDeliveryLiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        report = json.loads(
            Path("var/verification/feishu-question-delivery/latest.json").read_text(
                encoding="utf-8"
            )
        )
        cls.turn = next(t for t in report["turns"] if t.get("readback_matches"))
        cls.message = cls.turn["readback"]["items"][0]
        cls.payload = cls.turn["delivery"]["payload"]
        cls.settings, cls.scope = config_scope()

    def test_real_reply_and_single_persisted_delivery(self):
        self.assertEqual(self.turn["status"], "succeeded")
        self.assertEqual(self.turn["delivery"]["state"], "succeeded")
        self.assertTrue(
            matches_outgoing(self.message, self.payload, self.settings.app_id)
        )
        self.assertEqual(self.message["parent_id"], self.turn["source_message_id"])
        with SessionLocal() as session:
            count = session.scalar(
                select(func.count())
                .select_from(SyncOperation)
                .where(
                    SyncOperation.scope == self.scope,
                    SyncOperation.payload["question_run_id"].as_string()
                    == self.turn["run_id"],
                )
            )
            self.assertEqual(count, 1)

    def test_other_sender_cannot_confirm_delivery(self):
        changed = deepcopy(self.message)
        changed["sender"]["id"] = "other-app"
        self.assertFalse(matches_outgoing(changed, self.payload, self.settings.app_id))

    def test_same_answer_under_wrong_question_cannot_confirm_delivery(self):
        changed = deepcopy(self.message)
        changed["parent_id"] = "different-question"
        self.assertFalse(matches_outgoing(changed, self.payload, self.settings.app_id))
