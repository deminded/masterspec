"""Migrate real historical cases without mutating a release or guessing missing facts."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml


SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import case_migration
from case_catalog import catalogue
from case_index import CaseIndex, check_changes, read_snapshot
from case_migration import change_section, migrate_cases, prepare, step_ids
from case_model import parse_case
from change_projection import apply_block, diff_blocks
from norm_coverage import TC_DIRS
import release_flow
import workflow
sys.path.pop(0)


PRICING = SCRIPTS.parents[1] / "import-from-openspec/examples/code-factory/after/openspec/specs"
DECISIONS = SCRIPTS.parent / "examples/pricing-case-decisions.yaml"
FACTORY = SCRIPTS.parent / "examples/operational-envelope-factory"
TAXED = "tc-acc-taxed-quote"
BREAKDOWN = "tc-acc-quote-breakdown"
CASE = TC_DIRS[0] + TAXED + ".md"
OTHER = TC_DIRS[0] + BREAKDOWN + ".md"
FUNCTION = "01-requirements/02-functions/fn-calculate-quote.md"


class CaseMigrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.specs = self.root / "openspec/specs"
        shutil.copytree(PRICING, self.specs)
        self.case = self.specs / CASE
        self.original = self.case.read_bytes()

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True).stdout

    def init(self):
        self.git("init", "-q")
        self.git("config", "core.autocrlf", "false")
        self.git("add", "openspec")
        self.git("-c", "user.name=Migration", "-c", "user.email=migration@localhost", "commit", "-qm", "root")

    def migrate(self, *slugs, **options):
        return migrate_cases(workflow, self.root, selected=slugs, **options)

    def cli(self, *args, expected=0):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = release_flow.main(["--root", str(self.root), "migrate-cases", *args])
        self.assertEqual(code, expected, out.getvalue() + err.getvalue())
        return err.getvalue() if code else out.getvalue()

    def decisions(self, data):
        file = self.root / "decisions.yaml"
        file.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
        return file

    def test_preview_keeps_the_legacy_fixture_and_never_guesses_evidence(self):
        source = read_snapshot(self.specs)
        plan = self.migrate()
        self.assertEqual(plan["status"], "planned")
        self.assertTrue(plan["reindex_required"])
        self.assertEqual(plan["changed"], 2)
        self.assertEqual(plan, self.migrate())
        self.assertEqual(read_snapshot(self.specs), source)
        self.assertEqual(set(plan["needs_review"]), {BREAKDOWN, TAXED})
        self.assertEqual(sum(len(item["steps"]) for item in plan["files"]), 3)
        for entry in plan["files"]:
            diff = entry["diff"]
            self.assertIn("+status: draft", diff)
            self.assertIn("- scope: OPEN", diff)
            self.assertNotIn("-> fn-calculate-quote#AC-", diff)
            self.assertNotIn("## Поверхности", diff)
            self.assertTrue(any("participant-visible" in msg for msg in entry["issues"]))
        check = workflow.compatibility.preflight(workflow, self.root)
        self.assertTrue(check["compatible"])
        self.assertCountEqual(check["cases"]["legacy"], [BREAKDOWN, TAXED])

    def test_reviewed_decisions_round_trip_through_both_delivery_modes(self):
        self.init()
        before = read_snapshot(self.specs)
        parameters = ("--decisions", str(DECISIONS))
        plan = json.loads(self.cli(*parameters))
        self.assertTrue(all(not item["issues"] for item in plan["files"]), plan)
        section = self.cli(*parameters, "--format", "change")
        self.assertEqual(read_snapshot(self.specs), before)
        projected = dict(before)
        blocks = diff_blocks(section, review=True)
        self.assertEqual(len(blocks), 6)
        for block in blocks:
            path = block["path"]
            projected[path] = apply_block(projected[path], block)
        self.assertEqual(check_changes(before, projected, ""), [])
        self.assertIn(b"status: actual", projected[CASE])
        self.assertNotIn(b"synthetic", projected[CASE])
        result = json.loads(self.cli(*parameters, "--apply", plan["fingerprint"]))
        self.assertEqual(result["status"], "migrated")
        after = read_snapshot(self.specs)
        self.assertEqual(after[CASE], projected[CASE].replace(b"status: actual", b"status: draft"))
        self.assertEqual(after[FUNCTION], before[FUNCTION])
        self.assertEqual(self.git("diff", "--name-only").decode().splitlines(),
                         ["openspec/specs/" + OTHER, "openspec/specs/" + CASE])
        report = catalogue(CaseIndex(after))
        self.assertFalse(report["issues"])
        self.assertFalse(report["inventory"]["without_step"])
        self.assertEqual(len(report["inventory"]["by_source"]), 3)
        self.assertEqual(self.migrate()["status"], "unchanged")
        self.assertEqual(self.migrate()["needs_review"], [])
        self.assertFalse(workflow.compatibility.preflight(workflow, self.root)["cases"]["legacy"])
        fn = self.specs / FUNCTION
        fn.write_bytes(fn.read_bytes().replace(b"AC-03:", b"AC-93:"))
        self.assertEqual(workflow.compatibility.preflight(workflow, self.root)["cases"]["invalid"], [BREAKDOWN])

    def test_draft_can_be_completed_but_authored_values_are_protected(self):
        self.init()
        first = self.migrate(TAXED)
        self.migrate(TAXED, approval=first["fingerprint"])
        self.assertEqual((self.specs / OTHER).read_bytes(), (PRICING / OTHER).read_bytes())
        draft = self.migrate(TAXED)
        self.assertEqual(draft["files"][0]["action"], "review")
        self.assertEqual(draft["files"][0]["steps"], first["files"][0]["steps"])
        choice = yaml.safe_load(DECISIONS.read_bytes())[TAXED]
        choice["revision"] = draft["files"][0]["revision"]
        decisions = self.decisions({TAXED: choice})
        second = self.migrate(TAXED, decisions=decisions)
        self.assertFalse(second["files"][0]["issues"])
        self.migrate(TAXED, decisions=decisions, approval=second["fingerprint"])
        self.assertEqual(self.migrate(TAXED)["files"][0]["action"], "current")
        choice["revision"] = self.migrate(TAXED)["files"][0]["revision"]
        choice["classification"]["scope"] = "e2e"
        plan = self.migrate(TAXED, decisions=self.decisions({TAXED: choice}))
        self.assertIn("cannot overwrite", plan["files"][0]["issues"][0])

    def test_fingerprint_covers_decisions_and_basis_and_rejects_stale_input(self):
        selected = self.migrate()
        approved = self.migrate(decisions=DECISIONS)
        self.assertNotEqual(selected["fingerprint"], approved["fingerprint"])
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            self.migrate(approval=approved["fingerprint"])
        fn = self.specs / FUNCTION
        fn.write_bytes(fn.read_bytes() + b"\nChanged criterion\n")
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            self.migrate(approval=selected["fingerprint"])
        self.assertEqual(self.original, self.case.read_bytes())
        self.case.write_bytes(self.original + b"\nChange\n")
        self.assertEqual(self.migrate(decisions=DECISIONS)["blocked"], [CASE])
        with self.assertRaisesRegex(ValueError, "unknown or ambiguous"):
            self.migrate("tc-acc-nothing")
        with self.assertRaisesRegex(ValueError, "selected case"):
            self.migrate(TAXED, decisions=DECISIONS)

    def test_bom_crlf_marked_steps_and_historical_tags_are_preserved(self):
        text = self.original.decode().replace("status: actual", 'status: "actual" # agreed\ntags: [manual, regression]')
        text = text.replace("1. **Действие:**", "1. **Действие:** <!-- step:existing -->")
        raw = b"\xef\xbb\xbf" + text.replace("\r\n", "\n").replace("\n", "\r\n").encode()
        candidate, details = prepare(parse_case(CASE, raw), raw, {})
        self.assertTrue(candidate.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\n", candidate.replace(b"\r\n", b""))
        self.assertIn(b'status: "draft" # agreed', candidate)
        self.assertEqual(details["steps"][0], "existing")
        self.assertEqual(details["original_tags"], ["manual", "regression"])
        self.assertEqual(candidate.count(b"step:existing"), 1)
        self.assertNotIn("manual", parse_case(CASE, candidate).tags)

    def test_duplicate_actions_are_distinct_and_renumbering_keeps_ids(self):
        text = self.original.decode()
        first = list(step_ids(text).values())
        self.assertEqual(list(step_ids(text.replace("1. **", "7. **")).values()), first)
        other = (PRICING / OTHER).read_text(encoding="utf-8")
        block = other.split("## Шаги выполнения")[1].split("## Постусловия")[0]
        ids = list(step_ids(other.replace(block, block + block)).values())
        self.assertEqual(len(ids), 2)
        self.assertEqual(ids[1], ids[0] + "-2")

    def test_ambiguous_or_malformed_steps_block_the_batch_without_partial_writes(self):
        for old, replacement in (("Запросите расчёт предложения.", "Запросите. <!-- step:same -->"),
                                 ("1. **Действие:**", "1. Произвольный шаг"),
                                 ("1. **Действие:**", "1. **Действие:** <!-- step:BAD -->"),
                                 ("**Тестовые данные:**", "Данные:"),
                                 ("## Шаги выполнения", "## Шаги выполнения\n## Шаги выполнения")):
            with self.subTest(replacement=replacement):
                self.case.write_bytes(self.original.replace(old.encode(), replacement.encode()))
                plan = self.migrate()
                self.assertEqual(plan["blocked"], [CASE])
                with self.assertRaisesRegex(ValueError, "blocked cases"):
                    self.migrate(approval=plan["fingerprint"])
                with self.assertRaisesRegex(ValueError, "blocked cases"):
                    change_section(plan)
                self.assertEqual((self.specs / OTHER).read_bytes(), (PRICING / OTHER).read_bytes())

    def test_deprecated_cases_are_skipped_even_in_a_subset(self):
        self.case.write_bytes(self.original.replace(b"status: actual", b"status: deprecated"))
        report = self.migrate(TAXED)
        self.assertEqual(report["files"][0]["action"], "deprecated")
        self.assertEqual(report["changed"], 0)
        self.assertFalse(report["needs_review"])
        with self.assertRaisesRegex(ValueError, "deprecated"):
            self.migrate(decisions=DECISIONS)

    def test_release_allows_preview_only_even_with_deleted_local_registry(self):
        registry = self.root / "openspec/.mspx-release.json"
        registry.write_text(json.dumps(dict(version=1, release="r1", branch="release/r1",
                                             base_commit="a" * 40, inherited=[])), encoding="utf-8")
        self.git("init", "-q")
        plan = self.migrate()
        with self.assertRaisesRegex(ValueError, "registered release"):
            self.migrate(approval=plan["fingerprint"])
        self.init()
        registry.unlink()
        error = self.cli("--apply", plan["fingerprint"], expected=1)
        self.assertIn("registered release", error)
        self.assertEqual(self.case.read_bytes(), self.original)
        self.assertTrue(diff_blocks(self.cli("--format", "change")))
        self.assertIn("preview only", self.cli("--format", "change", "--apply", plan["fingerprint"], expected=1))

    def test_failed_second_write_rolls_back_first_file(self):
        self.init()
        plan = self.migrate()
        write = case_migration.replace_file

        def fail_second(path, expected, data):
            if path == self.case:
                raise OSError("permission lost")
            write(path, expected, data)

        with patch.object(case_migration, "replace_file", side_effect=fail_second), self.assertRaisesRegex(
                OSError, "permission lost"):
            self.migrate(approval=plan["fingerprint"])
        self.assertEqual(self.git("status", "--porcelain"), b"")
        self.assertFalse(list(self.specs.rglob(".mspx-cases-*")))

    def test_refuse_hard_links_without_touching_original(self):
        linked = self.root / "copy.md"
        try:
            os.link(self.case, linked)
        except OSError as exc:
            self.skipTest(f"hard links unavailable: {exc}")
        with self.assertRaisesRegex(ValueError, "hard-linked"):
            self.migrate()
        self.assertEqual(self.original, linked.read_bytes())

    def test_refuse_redirected_directory_during_inventory_and_preview(self):
        destination = self.root / "elsewhere"
        destination.mkdir()
        redirected = self.case.parent / "redirected"
        if os.name == "nt":
            # Junctions, unlike Windows symlinks, do not require developer mode.
            import _winapi
            _winapi.CreateJunction(str(destination), str(redirected))
        else:
            redirected.symlink_to(destination, target_is_directory=True)
        try:
            with self.assertRaisesRegex(ValueError, "symlink/junction"):
                self.migrate()
        finally:
            if os.name == "nt":
                redirected.rmdir()
            else:
                redirected.unlink()

    def test_refuse_an_input_replaced_before_open(self):
        from case_index import _read_file

        with self.assertRaisesRegex(ValueError, "replaced during read"):
            _read_file(self.case, (self.specs / OTHER).lstat())

    def test_migration_of_an_integration_case_preserves_the_order_and_all_prior_markers(self):
        path = TC_DIRS[1] + "tc-int-channel-unavailable.md"
        document = (FACTORY / path).read_text(encoding="utf-8")
        original = (document.split("## Классификация")[0] + "## Шаги выполнения"
                    + document.split("## Шаги выполнения")[1]).encode()
        case = parse_case(path, original)
        draft, info = prepare(case, original, {})
        self.assertEqual(info["steps"], ["isolate", "submit", "pending", "diagnostic", "release"])
        self.assertEqual(draft.count(b"| OPEN | OPEN | OPEN |"), 5)
        pending = parse_case(path, draft)
        choice = dict(revision=pending.revision, classification=dict(scope="integration",
                      objectives=["resilience", "observability"], path="fault",
                      techniques=["fault-injection"], impact="disruptive"),
                      limits=dict(scope="Только группа G", stop="Затронута другая группа",
                                  restore="Восстановить режим даже после сбоя и сверить"),
                      surfaces={s["step"]: {field: s[field] for field in ("role", "target", "condition")}
                                for s in parse_case(path, document.encode()).surfaces})
        final, _ = prepare(pending, draft, choice)
        self.assertNotIn(b"OPEN", final)
        index = CaseIndex({**read_snapshot(FACTORY), path: final})
        self.assertFalse(index.case(path).errors)
        self.assertEqual([s["step"] for s in index.case(path).surfaces], info["steps"])
        with self.assertRaisesRegex(ValueError, "unknown surface step"):
            prepare(pending, draft, {**choice, "surfaces": {"other": {}}})

    def test_invalid_decisions_never_delete_old_step_data(self):
        current = parse_case(CASE, self.original)
        for choice in ({"evidence": {"unknown": ["fn-quote#AC-01"]}}, {"surfaces": {}},
                       {"observation": "x\n## imported"}, {"classification": {"scope": "spec"}},
                       {"classification": {"objectives": ["functional", "functional"]}}, {"extra": "value"}):
            with self.subTest(choice=choice), self.assertRaises(ValueError):
                prepare(current, self.original, dict(choice, revision=current.revision))
        self.assertEqual(self.original, self.case.read_bytes())


if __name__ == "__main__":
    unittest.main()
