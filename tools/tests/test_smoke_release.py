"""The smoke test must observe the packaged artifacts and the actual sample runs."""

import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("smoke_release", ROOT / "tools/smoke_release.py")
smoke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(smoke)


class ReleaseSmokeTests(unittest.TestCase):
    def test_evidence_contains_the_observed_value_not_the_baseline_literal(self):
        run = subprocess.CompletedProcess([], 1, "test_ac01 [-2, -7]\ntest_ac01 [0, 0]\ntest_ac01 [2, 2]\n",
                                          "test_ac01 ... FAIL\nFAILED (failures=1)\n")
        self.assertIn("| B1 | FAIL | test_ac01, -2 → -7 |", smoke.acceptance_evidence(run))
        run.stdout = run.stdout.replace("[2, 2]", "[0, 0]")
        with self.assertRaisesRegex(RuntimeError, "test_ac01"):
            smoke.acceptance_evidence(run)

    def test_partial_or_skipped_execution_cannot_record_a_passing_report(self):
        for variant in ("skip", "partial", "none"):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                smoke.make_corpus(root, "implementation", "01-requirements/01-system/as-billing.md")
                change = root / "openspec/changes/credits"
                smoke.write(change / "tasks.md", "## 1. Test\n- [ ] Apply lower bound TP:B1 TP:R1\n")
                test = root / "test_credits.py"
                verdicts = []

                def action(verb, *args, **kwargs):
                    if verb == "begin":
                        return {"report_inputs": {"verify": "checked"}}
                    if verb == "record":
                        verdicts.append(args[-1])
                        if args[-1] == "fail":
                            if variant == "skip":
                                smoke.replace(test, "class Acceptance", '@unittest.skip("fixture")\nclass Acceptance')
                            elif variant == "partial":
                                smoke.replace(test, "with self.subTest", "if value == 2: continue\n            with self.subTest")
                            else:
                                smoke.replace(test, "def test_ac01(self):", "def test_ac01(self):\n        return")
                        return {"checks": {"verify": args[-1]}}

                with self.assertRaisesRegex(RuntimeError, "test_ac01"):
                    smoke.implementation(root, change, action)
                self.assertEqual(verdicts, ["fail"])
                self.assertNotIn("VERDICT: PASS", (change / "implementation-verification.md").read_text(encoding="utf-8"))

    def test_incomplete_archive_stops_before_running_fixture_projects(self):
        required = ("commands/mspx-test-plan.md", "skills/test-plan/SKILL.md",
                    "skills/test-plan/templates/test-plan.md", "skills/test-plan/examples/pagination.md",
                    "skills/test-plan/examples/spec-only.md", "skills/init/assets/masterspec-v4/templates/test-plan.md")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "missing.zip"
            for missing in required:
                with self.subTest(missing=missing):
                    with ZipFile(path, "w") as archive:
                        for name in (*required, "skills/init/assets/masterspec-v4/schema.yaml", "gigacode-extension.json"):
                            if name != missing:
                                archive.write(ROOT / name, name)
                    with patch.object(sys, "argv", ["smoke_release.py", str(path)]), \
                            patch.object(smoke.shutil, "which", return_value="openspec"), \
                            patch.object(smoke, "exercise_cases") as cases, patch.object(smoke, "exercise") as exercise:
                        with self.assertRaisesRegex(RuntimeError, missing):
                            smoke.main()
                        cases.assert_not_called()
                        exercise.assert_not_called()
