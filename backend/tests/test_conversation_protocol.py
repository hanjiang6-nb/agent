"""Exercise protocol boundaries with an actual successful Qwen tool trace."""

import os
from unittest import skipUnless
from copy import deepcopy
import json
from pathlib import Path
import unittest
from app.agent.conversation import next_conversation_tool


@skipUnless(os.environ.get("RUN_PRIVATE_FEISHU_REPLAYS") == "1", "Requires an authorized local database, Feishu group or retained verification files.")
class ConversationProtocolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sample = json.loads(
            Path("var/verification/dialogue-context/live-model.json").read_text(
                encoding="utf-8"
            )
        )
        cls.context = sample["input_data"]
        cls.trace = sample["result"]["tool_trace"][:6]
        assert [t["name"] for t in cls.trace] == [
            "get_group_participants",
            "get_conversation",
            "submit_topics",
            "get_task_candidates",
            "submit_bindings",
            "submit_dialogue",
        ]

    def test_actual_trace_requires_every_validated_stage_before_finishing(self):
        for index, event in enumerate(self.trace):
            self.assertEqual(
                next_conversation_tool(self.trace[:index], self.context), event["name"]
            )
        self.assertIsNone(next_conversation_tool(self.trace, self.context))

    def test_invalid_submission_cannot_advance_protocol(self):
        for index in (2, 4, 5):
            prefix = deepcopy(self.trace[: index + 1])
            prefix[-1]["result"]["ok"] = False
            self.assertEqual(
                next_conversation_tool(prefix, self.context), prefix[-1]["name"]
            )

    def test_revised_topics_invalidate_old_bindings_and_dialogue(self):
        changed = self.trace + [self.trace[2]]
        self.assertEqual(
            next_conversation_tool(changed, self.context), "get_task_candidates"
        )
        changed += self.trace[3:5]
        self.assertEqual(
            next_conversation_tool(changed, self.context), "submit_dialogue"
        )
