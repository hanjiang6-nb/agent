import os
from unittest import skipUnless
from collections import defaultdict
from unittest import TestCase

from app.agent.dialogue_contracts import CoordinationBlocker, check_coordination, validate_dialogue
from app.db.session import SessionLocal
from app.repositories.conversations import current_associations
from app.repositories.project_analyses import config_scope
from app.services.message_evidence import load_messages


@skipUnless(os.environ.get("RUN_PRIVATE_FEISHU_REPLAYS") == "1", "Requires an authorized local database, Feishu group or retained verification files.")
class CoordinationEvidenceTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.settings, cls.scope = config_scope()
        cls.chat = next(iter(sorted(cls.settings.allowed_chat_ids)))
        with SessionLocal() as session:
            cls.context, run, _ = current_associations(session, cls.scope, cls.chat, cls.settings)
            cls.report = run.result["conversation"]
            cls.dialogue = run.result["dialogue"]
        cls.messages = {m["message_id"]: m for m in cls.context["messages"] if not m["deleted"]}

    def test_repeated_messages_from_one_person_cannot_establish_team_disagreement(self):
        for topic in self.report["topics"]:
            if topic["kind"] not in {"task", "coordination", "uncertain"}:
                continue
            by_sender = defaultdict(dict)
            for contribution in topic["contributions"]:
                m = self.messages[contribution["message_id"]]
                if m["sender_type"] == "user":
                    by_sender[m["sender_id"]][m["message_id"]] = {
                        "message_id": m["message_id"], "quote": contribution["quote"]
                    }
            for citations in by_sender.values():
                if len(citations) < 2:
                    continue
                positions = list(citations.values())[:2]
                candidate = CoordinationBlocker(topic_key=topic["key"], positions=positions, impact=positions[0],
                                                summary=topic["summary"], decision_needed=topic["title"])
                with self.assertRaisesRegex(ValueError, "不同成员"):
                    check_coordination([candidate], self.report, self.messages)
                return
        self.fail("验收需要同一人在真实工作话题中的两条发言")

    def test_legacy_report_and_current_report_without_escalation(self):
        legacy = {k: v for k, v in self.context.items() if k != "coordination_signal_version"}
        report = {k: v for k, v in self.dialogue.items() if k != "coordination_blockers"}
        self.assertNotIn("coordination_blockers", validate_dialogue(report, legacy, self.report))
        current = validate_dialogue({**report, "coordination_blockers": []},
                                    {**legacy, "coordination_signal_version": 1}, self.report)
        self.assertEqual(current["coordination_blockers"], [])

    def test_original_message_lookup_is_limited_to_its_group(self):
        ids = list(self.messages)[:2]
        with SessionLocal() as session:
            actual = load_messages(session, self.settings.app_id, self.chat, ids)
            self.assertEqual(set(actual), set(ids))
            self.assertFalse(load_messages(session, self.settings.app_id, "different-group", ids))
