"""The smoke test must observe the packaged artifacts and the actual sample runs."""

import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("smoke_release", ROOT / "tools/smoke_release.py")
smoke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(smoke)

KERNEL = "skills/masterspec/"
DEMO = KERNEL + "examples/evidence-md-v1/"
PROFILE = [KERNEL + "references/evidence-md-v1.md", KERNEL + "scripts/evidence_profile.py",
           KERNEL + "scripts/evidence_review.py",
           *(path.relative_to(ROOT).as_posix() for path in sorted((ROOT / DEMO).rglob("*.md")))]


def smoke_archive(path, *, missing=(), edits=None):
    files = {"commands/mspx-test-plan.md", "skills/test-plan/SKILL.md", "skills/test-plan/templates/test-plan.md",
             "skills/test-plan/examples/pagination.md", "skills/test-plan/examples/spec-only.md",
             "skills/init/assets/masterspec-v4/templates/test-plan.md", "skills/init/assets/masterspec-v4/schema.yaml",
             KERNEL + "references/artifact-routing.md", *PROFILE}
    files.update(p.relative_to(ROOT).as_posix() for p in (ROOT / KERNEL / "scripts").glob("*.py"))
    with ZipFile(path, "w") as archive:
        for name in sorted(files.difference(missing)):
            if edits and name in edits:
                archive.writestr(name, edits[name])
            else:
                archive.write(ROOT / name, name)


class ReleaseSmokeTests(unittest.TestCase):
    def test_entire_publication_has_an_oracle_independent_of_the_installed_parser(self):
        for route, passport in (("implementation", "01-requirements/01-system/as-billing.md"),
                                ("spec-only", "01-requirements/01-system/asn-factory.md")):
            with self.subTest(route=route), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                smoke.make_corpus(root, route, passport)
                specs = root / "openspec/specs"
                smoke.replace(specs / smoke.FN, smoke.OLD, smoke.NEW)
                tc = specs / smoke.TC
                smoke.replace(tc, smoke.OLD_EXPECTED, smoke.NEW_EXPECTED)
                index = specs / "00-masterspec-index.md"
                title = f"[fn-credits]({smoke.FN})"
                smoke.replace(index, title, title + " — AC-01 lower bound")
                smoke.check_publication(specs, passport)
                original = tc.read_text(encoding="utf-8")
                for variant in (
                    original + "\n   | Вход | Результат |\n   |---|---|\n   | 2 | 99 |\n",
                    original + "\n   <div>2 → 99</div>\n",
                    original.replace("Отображаются", "\n\n   <div hidden>\n\n   Отображаются") + "\n   </div>\n",
                    original.replace("2. **Действие:**", "<h2>Постусловия</h2>\n\n2. **Действие:**"),
                    original + "\n<!-- Unreviewed extra material -->\n",
                ):
                    smoke.write(tc, variant)
                    with self.assertRaisesRegex(RuntimeError, "Unexpected published document"):
                        smoke.check_publication(specs, passport)
                tc.write_bytes(original.replace("\n", "\r\n").encode())
                smoke.check_publication(specs, passport)
                for path in (specs / smoke.FN, index, specs / passport):
                    saved = path.read_bytes()
                    path.write_bytes(saved + b"\nextra\n")
                    with self.assertRaisesRegex(RuntimeError, "Unexpected published document"):
                        smoke.check_publication(specs, passport)
                    path.write_bytes(saved)
                smoke.write(specs / "unreviewed.md", "Extra outcome")
                with self.assertRaisesRegex(RuntimeError, "Unexpected publication paths"):
                    smoke.check_publication(specs, passport)

    @unittest.skipUnless(smoke.shutil.which("openspec"), "requires the OpenSpec CLI for the full release workflow")
    def test_implementation_rejects_bad_published_data_before_recording_a_pass(self):
        write = smoke.write
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "implementation"

            def wrong_example(path, body):
                if path == project / "openspec/specs" / smoke.TC:
                    body = body.replace("Отображаются 0 и 2", "Отображаются 0 и 99")
                write(path, body)

            with patch.object(smoke, "write", side_effect=wrong_example):
                with self.assertRaisesRegex(RuntimeError, "R1 #nonnegative: published outcome"):
                    smoke.exercise(ROOT, project, "implementation", smoke.shutil.which("openspec"))
            report = project / "openspec/changes/bound-credits/implementation-verification.md"
            self.assertFalse(report.exists())

    def test_hidden_fixture_rows_cannot_replace_the_registered_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            scripts = ROOT / "skills/masterspec/scripts"
            smoke.make_corpus(project, "spec-only", "01-requirements/01-system/as-billing.md")
            change = project / "openspec/changes/credits"
            spec = project / "openspec/specs"
            smoke.replace(spec / smoke.FN, smoke.OLD, smoke.NEW)
            smoke.replace(spec / smoke.TC, smoke.OLD_EXPECTED, smoke.NEW_EXPECTED)
            valid = smoke.fixture_plan(ROOT)
            for old, new in (("R1", "R2"), ("A2,", "A1,"), ("Запросить балансы", "Изменить балансы"),
                             ("соответственно 0 и 2", "соответственно 0 и 99"), ("Блокер", "Важное")):
                with self.subTest(field=old):
                    smoke.write(change / "test-plan.md", valid.replace(old, new) + "\n```md\n" + valid + "\n```\n")
                    with self.assertRaisesRegex(RuntimeError, "B1|R1"):
                        smoke.spec_evidence(project, change, scripts)

    def test_documentary_evidence_requires_the_published_data_and_both_expected_outcomes(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            scripts = ROOT / "skills/masterspec/scripts"
            smoke.make_corpus(project, "spec-only", "01-requirements/01-system/as-billing.md")
            change = project / "openspec/changes/credits"
            plan = change / "test-plan.md"
            smoke.write(plan, smoke.fixture_plan(ROOT))
            root = project / "openspec/specs"
            fn, tc = root / smoke.FN, root / smoke.TC
            smoke.replace(fn, smoke.OLD, smoke.NEW)
            smoke.replace(tc, smoke.OLD_EXPECTED, smoke.NEW_EXPECTED)
            evidence = smoke.spec_evidence(project, change, scripts)
            self.assertIn("#zero, -2 → 0", evidence)
            self.assertIn("#nonnegative, 0 → 0, 2 → 2", evidence)
            steps = tc.read_text(encoding="utf-8").split("## Шаги выполнения\n", 1)[1]
            for path, old, new, issue in (
                (tc, steps, "\n" + textwrap.indent(steps, "    "), "Expected exactly one published step #zero"),
                (tc, "## Шаги выполнения\n", "## Шаги выполнения\n\nПостусловия\n-----------\n\n",
                 "Expected exactly one published step #zero"),
                (tc, "2. **Действие:**", "Постусловия\n===========\n\n2. **Действие:**",
                 "Expected exactly one published step #nonnegative"),
                (tc, "Отображаются 0 и 2", "Отображаются 0 и 99", "R1"),
                (tc, "Баланс 0 и 2", "Баланс 0 и 7", "R1"),
                (tc, smoke.NEW_EXPECTED, smoke.OLD_EXPECTED, "B1"),
                (tc, "step:nonnegative", "step:other", "nonnegative"),
                (fn, smoke.NEW, smoke.OLD, "AC-01"),
                (plan, "соответственно 0 и 2", "соответственно 0 и 3", "R1"),
            ):
                with self.subTest(old=old):
                    saved = path.read_bytes()
                    smoke.replace(path, old, new)
                    with self.assertRaisesRegex(RuntimeError, issue):
                        smoke.spec_evidence(project, change, scripts)
                    path.write_bytes(saved)

    def test_shipped_parser_checks_the_real_template_before_any_fixture(self):
        template = "skills/test-plan/templates/test-plan.md"
        original = (ROOT / template).read_text(encoding="utf-8")
        table = original[original.index("| ID"):original.index("## Восстановление")].strip()
        filled = smoke.fixture_plan(ROOT).split("### Нижняя граница")[1].split("## Восстановление")[0]
        wrong = filled.replace("соответственно 0 и 2", "соответственно 0 и 99")
        for old, new, reason in (("Ожидаемый результат", "Факт", "Expected columns"),
                                 ("|---|---|---|---|---|", "|---|---|bad|---|---|", "Invalid table divider"),
                                 (table, wrong + "\n```md\n" + table + "\n```", "R1")):
            with self.subTest(change=new), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "changed.zip"
                smoke_archive(path, edits={template: original.replace(old, new)})
                with patch.object(sys, "argv", ["smoke_release.py", str(path)]), \
                        patch.object(smoke.shutil, "which", return_value="openspec"), \
                        patch.object(smoke, "exercise_cases") as cases, patch.object(smoke, "exercise") as exercise:
                    with self.assertRaisesRegex(RuntimeError, reason):
                        smoke.main()
                    cases.assert_not_called()
                    exercise.assert_not_called()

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

    def test_smoke_checks_the_installed_observation_bindings_and_deadline(self):
        nfr = DEMO + "01-requirements/03-nfr/nfr-demo.md"
        case = DEMO + "02-specifications/08-test-cases/tc-int-demo.md"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "changed.zip"
            for name, old, new in ((nfr, "deadline_s: 5", "deadline_s: 6"),
                                   (case, " (зависит от response)", ""), (case, "- response:", "- reject:")):
                text = (ROOT / name).read_text(encoding="utf-8").replace(old, new)
                if new == "- reject:":
                    text = text.replace("зависит от response", "зависит от reject")
                with self.subTest(old=old), patch.object(sys, "argv", ["smoke_release.py", str(path)]), \
                        patch.object(smoke.shutil, "which", return_value="openspec"), \
                        patch.object(smoke, "exercise_cases") as cases, patch.object(smoke, "exercise") as exercise:
                    smoke_archive(path, edits={name: text})
                    with self.assertRaisesRegex(RuntimeError, "md-v1"):
                        smoke.main()
                    cases.assert_not_called()
                    exercise.assert_not_called()

    def test_incomplete_archive_stops_before_running_fixture_projects(self):
        required = ("commands/mspx-test-plan.md", "skills/test-plan/SKILL.md",
                    "skills/test-plan/templates/test-plan.md", "skills/test-plan/examples/pagination.md",
                    "skills/test-plan/examples/spec-only.md", "skills/init/assets/masterspec-v4/templates/test-plan.md")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "missing.zip"
            self.assertEqual(len(PROFILE), 10)
            for missing in (*required, *PROFILE):
                with self.subTest(missing=missing):
                    smoke_archive(path, missing={missing})
                    with patch.object(sys, "argv", ["smoke_release.py", str(path)]), \
                            patch.object(smoke.shutil, "which", return_value="openspec"), \
                            patch.object(smoke, "exercise_cases") as cases, patch.object(smoke, "exercise") as exercise:
                        with self.assertRaisesRegex(RuntimeError, missing):
                            smoke.main()
                        cases.assert_not_called()
                        exercise.assert_not_called()
