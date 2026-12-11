"""Boundary checks use real repository text; no model or external API is mocked."""

import unittest
from pathlib import Path
from pydantic import ValidationError
from app.schemas.engineering import SkillInput, DocumentInput
from app.services.engineering import terms, revision_matches
from app.services.project_board import BoardProblem
from scripts.bootstrap_engineering import CATALOG
from app.agent.engineering_contracts import ChecklistSelection, CHECKS


class EngineeringContractTests(unittest.TestCase):
    def test_model_cannot_submit_invented_check(self):
        with self.assertRaises(ValidationError):
            ChecklistSelection(
                ordered_checks=["invented_success"] * 6, source_ids=["contract:runtime"]
            )

    def test_model_cannot_add_passing_results_to_proposal(self):
        with self.assertRaises(ValidationError):
            ChecklistSelection(
                ordered_checks=list(CHECKS),
                source_ids=["contract:runtime"],
                passed=True,
            )

    def test_catalog_has_valid_unique_specs(self):
        specs = [SkillInput(**x, expected_revision=0) for x in CATALOG]
        self.assertEqual(len({s.slug for s in specs}), len(specs))

    def test_reject_duplicate_or_empty_sections(self):
        for sections in (["范围", "范围"], ["范围", " "]):
            with self.assertRaises(ValidationError):
                SkillInput(**{**CATALOG[0], "sections": sections}, expected_revision=0)

    def test_reject_extra_tool_authority(self):
        with self.assertRaises(ValidationError):
            SkillInput(**CATALOG[0], expected_revision=0, tools=["shell"])

    def test_reject_script_like_slug(self):
        with self.assertRaises(ValidationError):
            SkillInput(**{**CATALOG[0], "slug": "../../execute"}, expected_revision=0)

    def test_search_terms_cover_real_chinese_and_english_docs(self):
        content = Path("docs/EXECUTION_FLOW.md").read_text(encoding="utf-8")
        self.assertTrue(terms("Worker 检查点") & terms(content))
        self.assertEqual(terms(" "), set())

    def test_document_limit_rejects_oversized_content(self):
        content = Path("docs/EXECUTION_FLOW.md").read_text(encoding="utf-8")
        with self.assertRaises(ValidationError):
            DocumentInput(
                chat_id="project",
                title="实际文档",
                content=(content * (80001 // len(content) + 1))[:80001],
                expected_revision=0,
            )

    def test_optimistic_edit_rejects_stale_version(self):
        revision_matches(2, 2)
        with self.assertRaises(BoardProblem) as error:
            revision_matches(2, 1)
        self.assertEqual(error.exception.status, 409)
