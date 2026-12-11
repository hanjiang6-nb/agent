"""实际 API → Worker → 千问的两轮结果与检查点，不替换模型或网络。"""
import os
from unittest import skipUnless
import asyncio
from copy import deepcopy
import json
from pathlib import Path
from unittest import TestCase
from uuid import UUID
from app.db.session import SessionLocal
from app.models.run import Run
from app.agent.project_question import ProjectQuestionRuntime
from app.core.errors import CheckpointRecoveryError


@skipUnless(os.environ.get("RUN_PRIVATE_FEISHU_REPLAYS") == "1", "Requires an authorized local database, Feishu group or retained verification files.")
class ProjectQuestionLiveTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.live = json.loads(Path("var/verification/dialogue-context/native-history-answers.json").read_text(encoding="utf-8"))
        assert len(cls.live["turns"]) == 2
        assert all(t["status"] == "succeeded" for t in cls.live["turns"])
        with SessionLocal() as session:
            run = session.get(Run, UUID(cls.live["turns"][1]["run_id"]))
            cls.context, cls.goal, cls.checkpoint, cls.result = deepcopy(run.input_data), run.goal, deepcopy(run.checkpoint), deepcopy(run.result)

    def test_real_followup_retains_subject_and_does_not_invent_acceptance(self):
        first, second = self.live["turns"]
        self.assertEqual(self.context["history"][-1]["answer"], first["answer"])
        person = next(d["person"]["name"] for d in self.context["business_context"]["responsibilities"] if d["work_type"] == "测试")
        self.assertIn(person, second["answer"]["answer"])
        self.assertIsNone(second["answer"]["follow_up"], "已知上一轮对象，不应再次追问他是谁")
        self.assertNotIn("指代不明", second["answer"]["answer"])
        self.assertTrue(any(word in second["answer"]["answer"] for word in ("未", "没有", "待确认")))
        self.assertTrue(any(key.startswith("assistant:") for key in second["answer"]["source_ids"]))

    def test_completed_checkpoint_replays_same_answer_without_model(self):
        result = asyncio.run(ProjectQuestionRuntime(self.context).run(self.goal, checkpoint_data=self.checkpoint))
        self.assertEqual(result["project_answer"], self.result["project_answer"])

    def test_same_question_with_different_history_rejects_checkpoint(self):
        changed = deepcopy(self.context)
        changed["history"] = []
        with self.assertRaises(CheckpointRecoveryError):
            asyncio.run(ProjectQuestionRuntime(changed).run(self.goal, checkpoint_data=self.checkpoint))
