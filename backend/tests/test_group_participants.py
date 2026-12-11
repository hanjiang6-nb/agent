"""人员清单真实飞书读取与授权边界；不使用替身客户端。"""

import os
from unittest import skipUnless
import asyncio
import unittest
from app.integrations.feishu.settings import FeishuSettings
from app.tools.group_participants import group_participants_tool
from app.tools.executor import ToolExecutor
from app.tools.registry import ToolRegistry


@skipUnless(os.environ.get("RUN_PRIVATE_FEISHU_REPLAYS") == "1", "Requires an authorized local database, Feishu group or retained verification files.")
class GroupParticipantsTests(unittest.TestCase):
    def executor(self, chat):
        self.records = []

        def record(result):
            self.records.append(result)
            return result

        return ToolExecutor(ToolRegistry([group_participants_tool(chat, record)]))

    def test_real_people_and_bots_are_counted_separately(self):
        chat = sorted(FeishuSettings.from_env().allowed_chat_ids)[0]
        result = asyncio.run(
            self.executor(chat).execute("get_group_participants", "{}")
        )
        self.assertTrue(result["ok"])
        data = result["result"]
        self.assertEqual(data["chat_id"], chat)
        self.assertEqual(data["unavailable"], [])
        self.assertEqual(len(data["members"]), data["counts"]["human_count"])
        self.assertEqual(
            len(data["bots"]) + data["counts"]["unknown_bots"],
            data["counts"]["bot_count"],
        )
        self.assertEqual(self.records, [result])

    def test_model_cannot_supply_another_chat(self):
        chat = sorted(FeishuSettings.from_env().allowed_chat_ids)[0]
        result = asyncio.run(
            self.executor(chat).execute(
                "get_group_participants", '{"chat_id":"foreign"}'
            )
        )
        self.assertEqual(result["error"]["code"], "INVALID_ARGUMENTS")
        self.assertFalse(self.records)

    def test_revoked_or_unapproved_chat_is_denied(self):
        result = asyncio.run(
            self.executor("unapproved_scope").execute("get_group_participants", "{}")
        )
        self.assertEqual(result["error"]["code"], "SOURCE_DENIED")
