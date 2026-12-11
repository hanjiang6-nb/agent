"""Real PostgreSQL transactions, real project fixtures, real recorded Qwen output."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from uuid import uuid4
import json
from sqlalchemy import func, select
from pydantic import ValidationError
from tests.conversation_fixture import ConversationFixture
from app.models.engineering import (
    EngineeringSkill,
    EngineeringSkillVersion,
    EngineeringExecution,
)
from app.models.run import Run
from app.schemas.engineering import (
    SkillInput,
    DocumentInput,
    ExecutionInput,
    PublishInput,
)
from app.services import engineering as service
from app.services.project_board import BoardProblem
from app.agent.engineering import validate_artifact
from scripts.bootstrap_engineering import CATALOG
from app.agent.engineering_contracts import ChecklistSelection, CHECKS, render_checklist


class EngineeringTests(ConversationFixture):
    business_sample = True

    def test_controlled_checklist_preserves_recovery_and_rejects_missing_coverage(self):
        evidence = json.loads(
            Path("var/verification/engineering/latest.json").read_text(encoding="utf-8")
        )
        run = next(
            r
            for r in evidence["runs"]
            if r["snapshot"].get("artifact_contract") == "test_plan_v1"
            and r["status"] == "succeeded"
        )
        selection = ChecklistSelection(
            ordered_checks=list(CHECKS),
            source_ids=run["snapshot"]["knowledge_keys"][:1],
        )
        artifact = render_checklist(selection, run["snapshot"])
        validate_artifact(artifact, run["snapshot"])
        text = "\n".join(x["content"] for x in artifact["sections"])
        self.assertIn("工具阶段进入人工处理", text)
        self.assertIn("同项目已授权共享事实可以相同", text)
        duplicate = selection.model_copy(update={"ordered_checks": ["follow_up"] * 6})
        with self.assertRaises(ValueError):
            render_checklist(duplicate, run["snapshot"])

    def setUp(self):
        super().setUp()
        self.actor = "operator:engineering-transaction-audit"
        self.skill = service.save_skill(
            SkillInput(**CATALOG[1], expected_revision=0),
            self.actor,
            session_factory=self.factory,
        )
        self.document_id = uuid4()
        self.document = DocumentInput(
            chat_id=self.chat,
            title="运行流程与检查点",
            content=Path("docs/EXECUTION_FLOW.md").read_text(encoding="utf-8"),
            expected_revision=0,
        )
        service.save_document(
            self.document_id, self.document, self.actor, session_factory=self.factory
        )

    def payload(self):
        return ExecutionInput(
            request_id=uuid4(),
            skill_id=self.skill["id"],
            version=1,
            chat_id=self.chat,
            goal="针对 Worker 检查点恢复设计测试方案，标注真实依据。",
        )

    def test_concurrent_duplicate_request_creates_one_execution(self):
        payload = self.payload()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(
                    lambda _: service.start_execution(
                        payload, self.actor, session_factory=self.factory
                    ),
                    range(4),
                )
            )
        self.assertEqual(len({r["run_id"] for r in results}), 1)
        with self.factory() as session:
            self.assertEqual(
                session.scalar(select(func.count()).select_from(EngineeringExecution)),
                1,
            )
        with self.assertRaises(BoardProblem) as conflict:
            service.start_execution(
                payload.model_copy(update={"goal": "改变了执行参数的另一项真实要求"}),
                self.actor,
                session_factory=self.factory,
            )
        self.assertEqual(conflict.exception.status, 409)

    def test_prompt_versions_are_immutable_and_stale_edit_rejected(self):
        with self.factory() as session:
            old = session.get(EngineeringSkillVersion, (self.skill["id"], 1)).prompt
        data = {**CATALOG[1], "prompt": CATALOG[1]["prompt"] + "列出待补充的证据。"}
        service.save_skill(
            SkillInput(**data, expected_revision=1),
            self.actor,
            session_factory=self.factory,
        )
        with self.factory() as session:
            self.assertEqual(
                session.get(EngineeringSkillVersion, (self.skill["id"], 1)).prompt, old
            )
        with self.assertRaises(BoardProblem):
            service.save_skill(
                SkillInput(**data, expected_revision=1),
                self.actor,
                session_factory=self.factory,
            )

    def test_unreviewed_skill_cannot_publish(self):
        with self.assertRaises(BoardProblem) as error:
            service.publish_skill(
                self.skill["id"],
                PublishInput(version=1, expected_revision=1),
                session_factory=self.factory,
            )
        self.assertEqual(error.exception.code, "RELEASE_GATE")

    def test_knowledge_update_and_archive_do_not_change_execution_snapshot(self):
        result = service.start_execution(
            self.payload(), self.actor, session_factory=self.factory
        )
        before = service.get_execution(
            result["run_id"], self.actor, session_factory=self.factory
        )
        self.assertTrue(before["snapshot"]["knowledge_keys"])
        changed = self.document.model_copy(
            update={
                "expected_revision": 1,
                "state": "archived",
                "content": self.document.content + "\n归档：后续执行不检索本版本。",
            }
        )
        service.save_document(
            self.document_id, changed, self.actor, session_factory=self.factory
        )
        after = service.get_execution(
            result["run_id"], self.actor, session_factory=self.factory
        )
        self.assertEqual(before["snapshot"], after["snapshot"])
        old = service.get_document(self.document_id, 1, session_factory=self.factory)
        self.assertEqual(old["content"], self.document.content)
        with self.factory() as session:
            self.assertEqual(
                service.knowledge_snapshot(
                    session, self.scope, self.chat, "Worker 检查点"
                ),
                {},
            )

    def test_cross_actor_and_cross_project_are_rejected(self):
        payload = self.payload()
        result = service.start_execution(
            payload, self.actor, session_factory=self.factory
        )
        with self.assertRaises(BoardProblem) as error:
            service.get_execution(
                result["run_id"], "operator:another", session_factory=self.factory
            )
        self.assertEqual(error.exception.status, 404)
        with self.assertRaises(BoardProblem) as error:
            service.start_execution(
                payload.model_copy(update={"chat_id": "outside-allowlist"}),
                self.actor,
                session_factory=self.factory,
            )
        self.assertEqual(error.exception.status, 403)

    def test_real_model_artifact_rejects_forged_citations_and_missing_sections(self):
        evidence = json.loads(
            Path("var/verification/engineering/latest.json").read_text(encoding="utf-8")
        )
        run = next(r for r in evidence["runs"] if r["status"] == "succeeded")
        actual = run["result"]["artifact"]
        validate_artifact(actual, run["snapshot"])
        forged = deepcopy(actual)
        forged["sections"][0]["source_ids"] = ["message:nonexistent-evidence"]
        with self.assertRaises(ValueError):
            validate_artifact(forged, run["snapshot"])
        missing = deepcopy(actual)
        missing["sections"] = missing["sections"][:-1]
        with self.assertRaises(ValueError):
            validate_artifact(missing, run["snapshot"])
