"""真实群角色原文和真实完整人员清单的相对身份校验；不伪造外部响应。"""

import os
from unittest import skipUnless
from copy import deepcopy
import json
from pathlib import Path
from unittest import TestCase
from app.agent.delegation import duty_snapshot
from app.services.feishu_directory import display_directory


@skipUnless(os.environ.get("RUN_PRIVATE_FEISHU_REPLAYS") == "1", "Requires an authorized local database, Feishu group or retained verification files.")
class RemainingIdentityTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sample = json.loads(
            Path("var/verification/employee-graph/live.json").read_text(
                encoding="utf-8"
            )
        )
        cls.directory = display_directory(force_refresh=True)
        cls.chat = cls.sample["context"]["chat_id"]
        cls.recipient = next(
            b
            for b in cls.directory["bots"][cls.chat]
            if b["source"] == "operator_verified_mention"
        )

    def setUp(self):
        self.report = deepcopy(self.sample["result"]["conversation"])
        self.context = deepcopy(self.sample["context"])
        self.roster = deepcopy(self.directory)
        self.relative = next(
            d
            for t in self.report["topics"]
            for d in t.get("responsibilities", [])
            if d["subject"] == "剩下的一个"
        )
        self.relative.update(identity_basis="remaining", subject_id=None)

    def result(self):
        events = duty_snapshot(self.report, self.context, self.roster)
        return next(d for d in events if d["subject"] == "剩下的一个")

    def test_complete_roster_and_same_message_roles_resolve_remaining(self):
        event = self.result()
        self.assertEqual(event["person"]["id"], self.recipient["id"])
        self.assertEqual(event["person"]["kind"], "bot")
        self.assertEqual(len(event["resolution"]["excluded"]), 2)
        self.assertFalse(
            event["authorized"], "历史输入中的发布权限不能被当前环境配置悄悄改变"
        )

    def test_incomplete_roster_cannot_use_elimination(self):
        self.roster["groups"][self.chat]["unknown_bots"] = 1
        self.assertIsNone(self.result()["person"])

    def test_other_messages_cannot_supply_exclusion(self):
        for topic in self.report["topics"]:
            topic["responsibilities"] = [
                d for d in topic.get("responsibilities", []) if d is self.relative
            ]
        self.assertIsNone(self.result()["person"])

    def test_model_cannot_choose_an_excluded_identity(self):
        self.relative["subject_id"] = next(iter(self.roster["members"][self.chat]))
        with self.assertRaisesRegex(ValueError, "排除结果"):
            self.result()
