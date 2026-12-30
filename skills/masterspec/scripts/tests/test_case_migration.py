"""Migrate real historical cases without mutating a release or guessing missing facts."""
from contextlib import redirect_stderr, redirect_stdout
import errno
import io
import json
import os
from pathlib import Path
import shutil
import stat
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
    def test_step_section_has_one_boundary_for_read_write_and_reparse(self):
        text = (PRICING / CASE).read_text(encoding="utf-8-sig")
        for heading in ("## Шаги выполнения", "## Шаги выполнения ##", "Шаги выполнения\n---"):
            with self.subTest(heading=heading):
                raw = text.replace("## Шаги выполнения", heading) + "\nПостусловия\n---\nСостояние восстановлено.\n"
                ids = step_ids(raw)
                self.assertEqual(list(ids.values()), ["s-c67c75f066", "s-b40ded0b9b"])
                marked = case_migration.marked_body(raw, ids, {})
                self.assertNotIn("Постусловия", marked)
                block = dict(path=CASE, section="## Шаги выполнения", operation="replace-section", after=marked)
                new = apply_block(raw.encode(), block).decode()
                self.assertEqual(step_ids(new), ids)
                self.assertEqual(case_migration.marked_body(new, ids, {}), marked)
                self.assertEqual(new.replace(" <!-- step:s-c67c75f066 -->", "").replace(
                    " <!-- step:s-b40ded0b9b -->", ""), raw)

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

    def test_preview_is_bound_to_the_factory_root_and_its_index(self):
        self.init()
        ticket = self.migrate()["fingerprint"]
        second = self.root / "other-project"
        shutil.copytree(self.specs, second / "openspec/specs")
        self.assertNotEqual(ticket, migrate_cases(workflow, second)["fingerprint"])
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            migrate_cases(workflow, second, approval=ticket)
        index = self.specs / "00-masterspec-index.md"
        index.write_bytes(index.read_bytes() + b"\nChanged index\n")
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            self.migrate(approval=ticket)
        self.assertEqual(self.original, self.case.read_bytes())
        self.assertEqual(self.original, (second / "openspec/specs" / CASE).read_bytes())
        index.unlink()
        missing = self.migrate()["fingerprint"]
        index.touch()
        self.assertNotEqual(missing, self.migrate()["fingerprint"])

    def test_read_only_file_does_not_leave_temporary_copies_or_lose_its_mode(self):
        self.init()
        self.case.chmod(0o444)
        self.addCleanup(self.case.chmod, 0o644)
        ticket = self.migrate()["fingerprint"]
        if os.name == "nt":
            with (patch.object(case_migration, "exchange", wraps=case_migration.exchange) as publish,
                  self.assertRaisesRegex(PermissionError, "read-only migration target")):
                self.migrate(approval=ticket)
            publish.assert_not_called()
            self.assertEqual(self.case.read_bytes(), self.original)
        else:
            self.assertEqual(self.migrate(approval=ticket)["status"], "migrated")
        self.assertEqual(stat.S_IMODE(self.case.stat().st_mode), 0o444)
        self.assertFalse(list(self.specs.rglob(".mspx-cases-*")))

    def test_duplicate_actions_are_distinct_and_renumbering_keeps_ids(self):
        text = self.original.decode()
        first = list(step_ids(text).values())
        self.assertEqual(list(step_ids(text.replace("1. **", "7. **")).values()), first)
        other = (PRICING / OTHER).read_text(encoding="utf-8")
        block = other.split("## Шаги выполнения")[1].split("## Постусловия")[0]
        ids = list(step_ids(other.replace(block, block + block)).values())
        self.assertEqual(len(ids), 2)
        self.assertEqual(ids[1], ids[0] + "-2")

    def test_migration_keeps_code_samples_untouched_and_marks_only_the_live_result(self):
        text = self.original.decode()
        sample = ("       3. **Действие:** Образец.\n       **Тестовые данные:** 1.\n"
                  "       **Ожидаемый результат:** Пример.")
        text = text.replace("## Постусловия", sample + "\n\n## Постусловия")
        ids = step_ids(text)
        self.assertEqual(len(ids), 2)
        key = "fn-calculate-quote#AC-02"
        payload = case_migration.marked_body(text, ids, {list(ids.values())[-1]: [key]})
        self.assertIn(sample, payload)
        self.assertIn("итоговая сумма 0. -> " + key, payload)
        self.assertEqual(payload.count("<!-- step:"), 2)

    def test_migration_adds_evidence_to_the_result_before_a_link_definition(self):
        source = self.original.decode()
        key = "fn-calculate-quote#AC-02"
        definition = f'   [архив]: ./old.md "Пример -> {key} в версии 4.1"'
        text = source.replace("## Постусловия", definition + "\n\n## Постусловия")
        ids = step_ids(text)
        self.assertEqual(ids, step_ids(source))
        payload = case_migration.marked_body(text, ids, {list(ids.values())[-1]: [key]})
        self.assertIn("итоговая сумма 0. -> " + key + "\n\n" + definition, payload)

    def test_free_text_steps_report_the_original_line_and_required_shape(self):
        source = self.original.decode("utf-8-sig")
        before, steps = source.split("## Шаги выполнения")
        after = "## Постусловия" + steps.split("## Постусловия")[1]
        prose = "1. Отправить заказ с налогом 20 %, ответ 200.\n2. Проверить сумму налога.\n"
        for heading in ("## Шаги", "Шаги\n---", "## Шаги выполнения"):
            with self.subTest(heading=heading):
                text = before + heading + "\n\n" + prose + "\n" + after
                self.case.write_text(text, encoding="utf-8-sig")
                original = self.case.read_bytes()
                plan = self.migrate(TAXED)
                self.assertEqual(plan["blocked"], [CASE])
                issue, = plan["files"][0]["issues"]
                if heading == "## Шаги выполнения":
                    line = text.splitlines().index(prose.splitlines()[0]) + 1
                    for field in ("1. **Действие:**", "**Тестовые данные:**", "**Ожидаемый результат:**"):
                        self.assertIn(field, issue)
                else:
                    line = text.splitlines().index(heading.splitlines()[0]) + 1
                    self.assertIn("## Шаги выполнения", issue)
                self.assertIn(f"line {line}:", issue)
                self.assertEqual(self.case.read_bytes(), original)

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

    def test_registered_nested_project_blocks_writes_on_release_source_and_fetched_refs(self):
        # A leading space belongs to the project path. The sibling project has no release.
        nested = self.root / " tenant"
        shutil.copytree(self.specs, nested / "openspec/specs")
        (nested / "openspec/changes").mkdir()
        self.init()
        self.git("add", "--all")
        self.git("-c", "user.name=Migration", "-c", "user.email=migration@localhost", "commit", "-qm", "tenant")
        source = release_flow.branch_name(self.root)
        release_flow.start(nested, "one")
        self.git("add", "--all")
        self.git("-c", "user.name=Migration", "-c", "user.email=migration@localhost", "commit", "-qm", "release")
        registry = nested / release_flow.REGISTRY
        registry.unlink()
        original = read_snapshot(nested / "openspec/specs")

        def guarded():
            preview = migrate_cases(workflow, nested)
            self.assertTrue(diff_blocks(change_section(preview)))
            with self.assertRaisesRegex(ValueError, "registered release"):
                migrate_cases(workflow, nested, approval=preview["fingerprint"])
            self.assertEqual(read_snapshot(nested / "openspec/specs"), original)

        with self.subTest("registry missing from worktree"):
            guarded()
        self.git("restore", "--", " tenant/openspec")
        self.git("switch", "-q", source)
        with self.subTest("back on source branch"):
            guarded()
        self.git("restore", "--", " tenant/openspec/specs")
        self.git("remote", "add", "origin", str(self.root))
        self.git("update-ref", "refs/remotes/origin/release/one", "refs/heads/release/one")
        self.git("branch", "-D", "release/one")
        with self.subTest("fetched release only"):
            guarded()
        # The same repository can contain a different, unregistered project.
        self.assertEqual(self.migrate(approval=self.migrate()["fingerprint"])["status"], "migrated")

    def test_persistent_disk_full_never_publishes_an_incomplete_batch(self):
        self.init()
        preview = self.migrate()
        before = read_snapshot(self.specs)
        allocate = tempfile.NamedTemporaryFile
        attempts = 0

        def full(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts >= 2:
                raise OSError(errno.ENOSPC, "disk full")
            return allocate(*args, **kwargs)

        with (patch.object(case_migration.tempfile, "NamedTemporaryFile", side_effect=full),
              patch.object(case_migration, "exchange", wraps=case_migration.exchange) as publish,
              self.assertRaisesRegex(OSError, "disk full")):
            self.migrate(approval=preview["fingerprint"])
        publish.assert_not_called()
        self.assertEqual(read_snapshot(self.specs), before)
        self.assertFalse(list(self.specs.rglob(".mspx-cases-*")))

    def test_preserve_file_mode_after_apply_and_rollback_without_further_allocation(self):
        self.init()
        target = self.specs / OTHER
        target.chmod(0o640)
        original = target.read_bytes()
        mode = stat.S_IMODE(target.stat().st_mode)
        ticket = self.migrate()["fingerprint"]
        replace, create, chmod = case_migration.exchange, tempfile.NamedTemporaryFile, Path.chmod
        published = []

        def track(source, dest):
            if dest == self.case:
                raise OSError(errno.ENOSPC, "publish failed")
            published.append(stat.S_IMODE(Path(source).stat().st_mode))
            return replace(source, dest)

        def allocate(*args, **kwargs):
            if published:
                raise OSError(errno.ENOSPC, "cannot allocate during rollback")
            return create(*args, **kwargs)

        with (patch.object(case_migration, "exchange", side_effect=track),
              patch.object(case_migration.tempfile, "NamedTemporaryFile", side_effect=allocate),
              self.assertRaisesRegex(OSError, "publish failed")):
            self.migrate(approval=ticket)
        self.assertEqual(published, [mode, mode])
        self.assertEqual((target.read_bytes(), stat.S_IMODE(target.stat().st_mode)), (original, mode))
        self.assertFalse(list(self.specs.rglob(".mspx-cases-*")))
        # Windows regular files often share a mode, even if chmod was omitted.
        with patch.object(Path, "chmod", autospec=True, side_effect=chmod) as permissions:
            self.migrate(approval=ticket)
            self.assertTrue(any(stat.S_IMODE(call.args[1]) == mode for call in permissions.call_args_list))
        self.assertNotEqual(target.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), mode)

    def apply_with_directory_failure(self, limit):
        self.init()
        ticket = self.migrate()["fingerprint"]
        replace, unlink = case_migration.exchange, Path.unlink
        published, attempts = [], []

        def publish(source, dest):
            if not Path(source).name.startswith(".mspx-cases-"):
                return replace(source, dest)
            if len(published) == limit:
                raise PermissionError(errno.EACCES, "rename denied", str(dest))
            saved = replace(source, dest)
            published.append(dest)
            return saved

        def cleanup(path, *args, **kwargs):
            if path.name.startswith(".mspx-cases-") and len(published) == limit:
                attempts.append(str(path))
                raise PermissionError(errno.EACCES, "cleanup denied", str(path))
            return unlink(path, *args, **kwargs)

        with (patch.object(case_migration, "exchange", side_effect=publish),
              patch.object(Path, "unlink", autospec=True, side_effect=cleanup)):
            report = json.loads(self.cli("--apply", ticket, expected=1 if limit == 1 else 0))
        self.assertEqual(len(published), limit)
        self.assertIn("cleanup_errors", report)
        self.assertCountEqual(attempts, [entry["file"] for entry in report["cleanup_errors"]])
        self.assertTrue(all("cleanup denied" in item["error"] for item in report["cleanup_errors"]))
        self.assertIn("preview changed", self.cli("--apply", ticket, expected=1))
        return report

    def test_cleanup_cannot_hide_a_failed_rollback_or_its_backup(self):
        first = self.specs / OTHER
        original = first.read_bytes()
        report = self.apply_with_directory_failure(1)
        self.assertEqual(report["status"], "partial")
        self.assertIn("rename denied", report["error"])
        self.assertIn("rollback failed", report["error"])
        self.assertIn("rename denied", report["rollback_errors"][OTHER])
        self.assertEqual(report["published"], [OTHER])
        self.assertEqual(report["unrestored"], [OTHER])
        self.assertNotEqual(first.read_bytes(), original)
        self.assertEqual(self.case.read_bytes(), self.original)
        self.assertEqual(Path(report["backups"][OTHER]).read_bytes(), original)
        self.assertEqual(Path(report["backups"][CASE]).read_bytes(), self.original)
        self.assertCountEqual([(e["path"], e["kind"]) for e in report["cleanup_errors"]],
                              [(CASE, "draft"), (CASE, "backup"), (OTHER, "displaced")])
        retained = set(report["backups"].values()) | {e["file"] for e in report["cleanup_errors"]}
        self.assertEqual(retained, {str(p) for p in self.specs.rglob(".mspx-cases-*")})

    def test_complete_publish_with_locked_backups_is_successful_with_warnings(self):
        originals = {path: (self.specs / path).read_bytes() for path in (OTHER, CASE)}
        report = self.apply_with_directory_failure(2)
        self.assertEqual(report["status"], "migrated")
        self.assertCountEqual(report["published"], originals)
        self.assertCountEqual([(e["path"], e["kind"]) for e in report["cleanup_errors"]],
                              [(path, kind) for path in originals for kind in ("displaced", "backup")])
        for path, data in originals.items():
            self.assertNotEqual((self.specs / path).read_bytes(), data)
            self.assertEqual(Path(report["backups"][path]).read_bytes(), data)
        self.assertEqual(self.migrate()["status"], "unchanged")

    def test_cleanup_attempts_remaining_files_after_a_single_error(self):
        self.init()
        ticket = self.migrate()["fingerprint"]
        unlink = Path.unlink
        blocked = []

        def fail_once(path, *args, **kwargs):
            if path.name.startswith(".mspx-cases-") and not blocked:
                blocked.append(str(path))
                raise PermissionError("locked backup")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", autospec=True, side_effect=fail_once):
            result = json.loads(self.cli("--apply", ticket))
        self.assertEqual(result["status"], "migrated")
        self.assertEqual([e["file"] for e in result["cleanup_errors"]], blocked)
        self.assertEqual([str(p) for p in self.specs.rglob(".mspx-cases-*")], blocked)

    def test_partial_stage_is_never_reported_as_a_backup(self):
        self.init()
        ticket = self.migrate()["fingerprint"]
        unlink, sync = Path.unlink, os.fsync
        writes = []

        def fail_second_sync(fd):
            writes.append(fd)
            if len(writes) == 2:
                raise OSError("backup sync failed")
            return sync(fd)

        def fail_cleanup(path, *args, **kwargs):
            if path.name.startswith(".mspx-cases-"):
                raise PermissionError("locked temporary")
            return unlink(path, *args, **kwargs)

        with (patch.object(case_migration.os, "fsync", side_effect=fail_second_sync),
              patch.object(Path, "unlink", autospec=True, side_effect=fail_cleanup)):
            report = json.loads(self.cli("--apply", ticket, expected=1))
        self.assertIn("backup sync failed", report["error"])
        self.assertEqual(report["status"], "not-applied")
        self.assertFalse(report["published"])
        self.assertFalse(report["backups"])
        self.assertCountEqual([e["kind"] for e in report["cleanup_errors"]], ["draft", "incomplete"])
        self.assertEqual(self.migrate()["fingerprint"], ticket)

    def test_failed_second_write_rolls_back_first_file(self):
        self.init()
        ticket = self.migrate()["fingerprint"]
        write = case_migration.replace_file
        first = self.specs / OTHER
        initial = first.read_bytes(), stat.S_IMODE(first.stat().st_mode)

        def fail_second(path, expected, data):
            if path == self.case:
                raise OSError("permission lost")
            write(path, expected, data)

        for attempt in range(2):
            with self.subTest(attempt=attempt):
                with patch.object(case_migration, "replace_file", side_effect=fail_second), self.assertRaisesRegex(
                        OSError, "permission lost"):
                    self.migrate(approval=ticket)
                self.assertEqual(self.git("status", "--porcelain"), b"")
                self.assertEqual((first.read_bytes(), stat.S_IMODE(first.stat().st_mode)), initial)
                self.assertFalse(list(self.specs.rglob(".mspx-cases-*")))
                self.assertEqual(self.migrate()["fingerprint"], ticket)
        self.assertEqual(self.migrate(approval=ticket)["status"], "migrated")
        self.assertEqual(self.migrate()["status"], "unchanged")

    def test_intervening_edit_is_preserved_with_the_original_on_failed_rollback(self):
        self.init()
        ticket = self.migrate()["fingerprint"]
        first = self.specs / OTHER
        before, replace = first.read_bytes(), case_migration.exchange

        def intervene(source, dest):
            if dest == self.case:
                first.write_bytes(b"edited concurrently")
                raise OSError("second publish failed")
            return replace(source, dest)

        with (patch.object(case_migration, "exchange", side_effect=intervene),
              self.assertRaisesRegex(ValueError, "second publish failed.*rollback failed.*changed during migration")
              as caught):
            self.migrate(approval=ticket)
        backup, = self.specs.rglob(".mspx-cases-*")
        self.assertIn(str(backup), str(caught.exception))
        self.assertEqual(backup.read_bytes(), before)
        self.assertEqual(first.read_bytes(), b"edited concurrently")
        self.assertEqual(self.case.read_bytes(), self.original)

    def test_save_in_last_read_window_restores_the_actual_file_and_rolls_back_batch(self):
        self.init()
        originals = read_snapshot(self.specs)
        ticket = self.migrate()["fingerprint"]
        swap = case_migration.exchange
        with_save = self.original + b"\nAnother editor\n"
        for atomic_save in (False, True):
            attempted = []

            def race(source, dest):
                if dest == self.case and not attempted:
                    attempted.append(dest)
                    if atomic_save:
                        other = self.root / "new-version"
                        other.write_bytes(with_save)
                        os.replace(other, dest)
                    else:
                        dest.write_bytes(with_save)
                return swap(source, dest)

            with (self.subTest(atomic_save=atomic_save),
                  patch.object(case_migration, "exchange", side_effect=race),
                  self.assertRaisesRegex(ValueError, "concurrent save restored")):
                self.migrate(approval=ticket)
            self.assertEqual(attempted, [self.case])
            self.assertEqual(read_snapshot(self.specs), {**originals, CASE: with_save})
            self.assertFalse(list(self.specs.rglob(".mspx-cases-*")))
            self.case.write_bytes(self.original)

    def test_conflicting_recovery_keeps_both_external_saves(self):
        self.init()
        ticket = self.migrate()["fingerprint"]
        swap, writes = case_migration.exchange, iter((b"first", b"second"))

        def race(source, dest):
            if dest == self.case:
                dest.write_bytes(next(writes))
            return swap(source, dest)

        with patch.object(case_migration, "exchange", side_effect=race):
            report = json.loads(self.cli("--apply", ticket, expected=1))
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["unrestored"], [CASE])
        self.assertEqual(self.case.read_bytes(), b"first")
        saved = Path(report["backups"][CASE])
        self.assertEqual(saved.read_bytes(), b"second")
        self.assertEqual(list(self.specs.rglob(".mspx-cases-*")), [saved])

    def test_save_during_rollback_keeps_original_as_reported_backup(self):
        self.init()
        first = self.specs / OTHER
        original = first.read_bytes()
        ticket = self.migrate()["fingerprint"]
        swap, attempted = case_migration.exchange, []

        def race(source, dest):
            if dest == self.case:
                raise OSError("second publish failed")
            if len(attempted) == 1:
                dest.write_bytes(b"edited during rollback")
            attempted.append(dest)
            return swap(source, dest)

        with patch.object(case_migration, "exchange", side_effect=race):
            report = json.loads(self.cli("--apply", ticket, expected=1))
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["unrestored"], [OTHER])
        self.assertEqual(first.read_bytes(), b"edited during rollback")
        backup = Path(report["backups"][OTHER])
        self.assertEqual(backup.read_bytes(), original)
        self.assertEqual(list(self.specs.rglob(".mspx-cases-*")), [backup])

    def test_final_index_change_rolls_back_every_published_file(self):
        self.init()
        ticket = self.migrate()["fingerprint"]
        originals = read_snapshot(self.specs)
        index, swap = self.specs / "00-masterspec-index.md", case_migration.exchange

        def race(source, dest):
            previous = swap(source, dest)
            index.write_bytes(b"concurrent save")
            return previous

        with (patch.object(case_migration, "exchange", side_effect=race),
              self.assertRaisesRegex(ValueError, "specifications changed")):
            self.migrate(approval=ticket)
        self.assertEqual(read_snapshot(self.specs), originals)
        self.assertEqual(index.read_bytes(), b"concurrent save")
        self.assertFalse(list(self.specs.rglob(".mspx-cases-*")))

    def test_index_edit_during_preparation_cancels_the_batch(self):
        self.init()
        ticket = self.migrate()["fingerprint"]
        index, stage = self.specs / "00-masterspec-index.md", case_migration.stage

        def edit(*args):
            index.write_bytes(b"new index")
            return stage(*args)

        with (patch.object(case_migration, "stage", side_effect=edit),
              patch.object(case_migration, "exchange", wraps=case_migration.exchange) as publish,
              self.assertRaisesRegex(ValueError, "specifications changed")):
            self.migrate(approval=ticket)
        publish.assert_not_called()
        self.assertFalse(list(self.specs.rglob(".mspx-cases-*")))
        self.assertEqual(index.read_bytes(), b"new index")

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
