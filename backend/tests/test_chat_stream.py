import os
from unittest import skipUnless
import json
from pathlib import Path
from unittest import TestCase
from app.llm.chat_stream import ChatStream
from app.core.errors import ModelError


@skipUnless(os.environ.get("RUN_PRIVATE_FEISHU_REPLAYS") == "1", "Requires an authorized local database, Feishu group or retained verification files.")
class ChatStreamTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.live = json.loads(
            Path("var/verification/dialogue-context/real-stream.json").read_text(
                encoding="utf-8"
            )
        )

    def test_complete_real_stream_reassembles_tool_calls(self):
        decoder = ChatStream()
        for line in self.live["lines"]:
            decoder.accept(line)
        self.assertEqual(decoder.message(), self.live["message"])
        for call in decoder.message()["tool_calls"]:
            self.assertTrue(json.loads(call["function"]["arguments"]))

    def test_interruption_does_not_release_partial_tool_call(self):
        decoder = ChatStream()
        for line in self.live["lines"][: len(self.live["lines"]) // 2]:
            decoder.accept(line)
        with self.assertRaises(ModelError):
            decoder.message()

    def test_missing_done_marker_is_not_success(self):
        decoder = ChatStream()
        for line in self.live["lines"]:
            if line != "data: [DONE]":
                decoder.accept(line)
        with self.assertRaises(ModelError):
            decoder.message()
