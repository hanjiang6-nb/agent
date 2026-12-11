from unittest import TestCase

from app.tools.project_reminders import is_candidate


class ReminderAuthorityTests(TestCase):
    def test_negation_examples_and_information_requests_never_enable_a_write(self):
        capability = {"reminder_request": {"request_id": "this turn"}}
        for text in (
            "暂缓联系负责人",
            "假如我说帮我催一下开发，会怎样？",
            "他说“帮我催一下开发”",
            "帮我写一条催办草稿",
            "如何催一下开发",
            "请问你催过测试了吗",
            "我让你解释如何催办",
            "明天帮我催一下",
            "你是否已经提醒过他",
        ):
            with self.subTest(text=text):
                self.assertFalse(is_candidate(text, capability))
        for text in ("请帮我催办", "麻烦你提醒负责人汇报进展"):
            self.assertTrue(is_candidate(text, capability))
            self.assertFalse(is_candidate(text, {}))
