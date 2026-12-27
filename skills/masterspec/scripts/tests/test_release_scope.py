"""Ordered changes must see the preceding package before anything is written."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from change_projection import SCOPE, project_plan
from release_scope import assessment
from scenario_coverage import affected_scenarios, check_completeness
from case_index import read_snapshot

EXAMPLE = Path(__file__).resolve().parents[2] / "examples/operational-envelope-factory"
FAULT = "02-specifications/08-test-cases/tc-flt-send-notification.md"


class ProjectionTest(unittest.TestCase):
    def test_second_package_edits_an_unpublished_addition(self):
        target = "02-specifications/02-scenarios/scn-new.md"
        with TemporaryDirectory() as temp:
            root = Path(temp)
            specs = root / "openspec/specs"
            specs.mkdir(parents=True)
            changes = root / "openspec/changes"
            first, second = changes / "add", changes / "edit"
            (first / "new").mkdir(parents=True)
            second.mkdir()
            (first / "new/scn-new.md").write_text(
                "---\ntype: scenario\nslug: scn-new\nnotation: yaml-graph\n---\n# S\n## Цель\nРезерв\n",
                encoding="utf-8")
            row = ("| # | Тип | Slug | Путь | Описание |\n|---|---|---|---|---|\n"
                   f"| 1 | scenario | scn-new | {target} | Цель |\n")
            for folder in (first, second):
                modified, added = (row, "") if folder == second else ("", row)
                diff = (f"### 4.1. change\n**Файл**: `{target}`\n**Раздел**: `## Цель`\n"
                        "**Тип правки**: replace-section\nПОСЛЕ:\n```\nРезерв выдачи\n```"
                        if folder == second else "Нет изменений.")
                new = "- `new/scn-new.md` — добавить" if folder == first else "Нет изменений."
                (folder / "change.md").write_text(
                    "# Change\n> **Область**: spec-only\n## 2. Затронутые артефакты\n"
                    f"### 2.1. MODIFIED\n{modified}\n### 2.2. ADDED\n{added}\n### 2.3. REMOVED\n"
                    f"\n## 4. MODIFIED\n{diff}\n## 5. ADDED\n{new}\n", encoding="utf-8")
            flow = SimpleNamespace(branch={"order": ["add", "edit"]}, name="add", root=root,
                                   specs=specs, change=first, release_progress=lambda: ({}, False, None))
            SCOPE.check(first, specs)
            snapshot = project_plan(first, specs, {}, review=True)
            with self.assertRaisesRegex(ValueError, "missing MODIFIED"):
                SCOPE.check(second, specs)
            try:
                result = assessment(flow, {}, snapshot)
            except ValueError as exc:
                self.fail(f"Valid ordered change rejected: {exc}")
            self.assertEqual(result["affected"], ["scn-new"])
            self.assertFalse((specs / target).exists())
            with self.assertRaisesRegex(ValueError, "missing MODIFIED"):
                assessment(flow, {}, {})

    def test_write_modes_are_independent(self):
        tree = read_snapshot(EXAMPLE)
        events = tree[FAULT].decode().splitlines(keepends=True)
        for mode in ("unknown-outcome", "duplicate", "restart"):
            with self.subTest(mode=mode):
                rows = "".join(line for line in events if f"| {mode} |" not in line)
                errors, _ = check_completeness(tree | {FAULT: rows.encode()})
                self.assertIn(f"has no mandatory mode {mode}", "\n".join(errors))

    def test_rule_owners_survive_removal_of_the_last_reference(self):
        rule = "01-requirements/04-rules/rules-fee.md"
        algorithm = "02-specifications/03-algorithms/alg-prices.md"
        scenario = "02-specifications/02-scenarios/scn-pay.md"
        before = {rule: b"old", algorithm: b"---\nbasis: business\nbasis_ref: rules-fee#R-1\n---\n",
                  scenario: b"# Payment\n-> alg-prices\n"}
        self.assertEqual(affected_scenarios(before, before | {rule: b"new"}), {"scn-pay"})
        self.assertEqual(affected_scenarios(before, before | {algorithm: b"retired"}), {"scn-pay"})
