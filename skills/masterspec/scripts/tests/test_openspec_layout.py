"""The v5 initializer, compatible masterspec-v4 schema and native OpenSpec integration."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
INIT = SCRIPTS.parents[1] / "init" / "scripts" / "init_project.py"
OPENSPEC = shutil.which("openspec")


class ProjectCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="mspx-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home = self.root / "openspec"

    def run_command(self, *args, code=0):
        env = dict(os.environ, DO_NOT_TRACK="1", PYTHONIOENCODING="utf-8")
        result = subprocess.run(args, cwd=self.root, env=env, capture_output=True,
                                encoding="utf-8", timeout=60)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout

    def init(self, *args, code=0):
        return json.loads(self.run_command(sys.executable, INIT, "--project", self.root,
                                           *args, code=code))

    def tree(self):
        return {p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                for p in self.root.rglob("*")}


class InitProjectTests(ProjectCase):
    def test_dry_run_and_repeatable_install(self):
        plan = self.init("--dry-run")
        self.assertEqual(plan["status"], "planned")
        self.assertEqual(self.tree(), {})
        done = self.init()
        self.assertEqual(done["add"], plan["add"])
        self.assertEqual(done["status"], "installed")
        schema = self.home / "schemas/masterspec-v4/schema.yaml"
        self.assertTrue(schema.is_file())
        self.assertFalse((schema.parent / "templates/summary.md").exists())
        self.assertTrue((self.home / "specs").is_dir())
        self.assertFalse((self.home / "specs/00-masterspec-index.md").exists())
        self.assertTrue((self.home / "changes").is_dir())
        snapshot = self.tree()
        self.assertEqual(self.init()["status"], "unchanged")
        self.assertEqual(self.tree(), snapshot)

    def test_explicit_adoption_only_changes_schema_value(self):
        config = self.home / "config.yml"
        change = self.home / "changes" / "existing"
        change.mkdir(parents=True)
        meta = change / ".openspec.yaml"
        meta.write_bytes(b"schema: spec-driven\ncreated: 2025-12-31\n")
        config.write_bytes(("# owner comment\r\nschema: 'foreign' # team default\r\n"
                            "context: |\r\n  Это описание.\r\n"
                            "rules: {proposal: [Review]}\r\n").encode("utf-8-sig"))
        before = self.tree()
        refused = self.init(code=2)
        self.assertIn("-schema: 'foreign' # team default", refused["config_diff"])
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.init("--adopt-schema", "--dry-run")["status"], "planned")
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.init("--adopt-schema")["status"], "installed")
        self.assertEqual(config.read_bytes(), before[config.relative_to(self.root)].replace(
            b"'foreign'", b"masterspec-v4"))
        self.assertFalse((self.home / "config.yaml").exists())
        self.assertEqual(meta.read_bytes(), before[meta.relative_to(self.root)])

    def test_upgrade_exact_v4_schema_preserves_customizations_and_existing_packages(self):
        self.init()
        folder = self.home / "schemas/masterspec-v4"
        schema = folder / "schema.yaml"
        current = schema.read_text(encoding="utf-8")
        change = self.home / "changes/probe"
        change.mkdir()
        (change / ".openspec.yaml").write_bytes(b"schema: masterspec-v4\n")
        (change / "change.md").write_bytes(b"Reviewed proposal")
        fixtures = Path(__file__).with_name("fixtures")
        for version, missing in (("test-plan", ("test-plan",)), ("summary", ()), ("red-tests", ()), ("5", ())):
            with self.subTest(before=version):
                previous_schema = fixtures / f"masterspec-v4-before-{version}.yaml"
                previous = previous_schema.read_text(encoding="utf-8").replace("\n", "\r\n").encode()
                templates = [folder / f"templates/{name}.md" for name in missing]
                for template in templates:
                    template.unlink()
                schema.write_bytes(previous + b"# custom\n")
                snapshot = self.tree()
                self.assertEqual(self.init("--adopt-schema", code=2)["status"], "conflict")
                self.assertEqual(self.tree(), snapshot)
                schema.write_bytes(previous)
                snapshot = self.tree()
                dry = self.init("--dry-run")
                self.assertEqual(dry["upgrade"], ["openspec/schemas/masterspec-v4/schema.yaml"])
                self.assertCountEqual(dry["add"], [t.relative_to(self.root).as_posix() for t in templates])
                self.assertEqual(self.tree(), snapshot)
                self.assertEqual(self.init()["status"], "installed")
                self.assertEqual(schema.read_bytes(), current.replace("\n", "\r\n").encode())
                self.assertTrue(all(t.is_file() for t in templates))
                self.assertEqual((change / "change.md").read_bytes(), b"Reviewed proposal")
                self.assertFalse((change / "test-plan.md").exists())
                self.assertFalse((change / "summary.md").exists())
                self.assertEqual(self.init()["status"], "unchanged")

    def test_exact_v43_context_upgrades_preserving_crlf_and_custom_context(self):
        self.init()
        config = self.home / "config.yaml"
        fixture = Path(__file__).with_name("fixtures") / "masterspec-v4-default-config.yaml"
        previous = fixture.read_text(encoding="utf-8").replace("\n", "\r\n").encode()
        current = config.read_text(encoding="utf-8").replace("\n", "\r\n").encode()
        config.write_bytes(previous + b"  # user context\r\n")
        self.assertEqual(self.init()["status"], "unchanged")
        self.assertEqual(config.read_bytes(), previous + b"  # user context\r\n")
        config.write_bytes(previous)
        self.assertTrue(self.init("--dry-run")["config_diff"])
        self.assertEqual(config.read_bytes(), previous)
        self.assertEqual(self.init()["status"], "installed")
        self.assertEqual(config.read_bytes(), current)
        self.assertEqual(self.init()["status"], "unchanged")

    def test_existing_schema_without_default_and_repair_of_missing_template(self):
        self.home.mkdir()
        config = self.home / "config.yaml"
        config.write_bytes(b"# team\ncontext: foo\n")
        self.assertEqual(self.init()["status"], "installed")
        self.assertEqual(config.read_bytes(), b"# team\nschema: masterspec-v4\ncontext: foo\n")
        template = self.home / "schemas/masterspec-v4/templates/review.md"
        expected = template.read_bytes()
        template.unlink()
        repaired = self.init()
        self.assertEqual(repaired["add"], [template.relative_to(self.root).as_posix()])
        self.assertEqual(template.read_bytes(), expected)

    def test_modified_local_schema_is_a_conflict_even_with_adoption(self):
        self.init()
        template = self.home / "schemas/masterspec-v4/templates/review.md"
        template.write_text("# Local review", encoding="utf-8")
        (self.home / "schemas/masterspec-v4/templates/design.md").unlink()
        before = self.tree()
        refused = self.init("--adopt-schema", code=2)
        self.assertIn(template.relative_to(self.root).as_posix(), refused["conflicts"][0])
        self.assertEqual(self.tree(), before)

    def test_unpinned_changes_are_reported_and_never_rewritten(self):
        for name in ("unpinned", "created-only", "pinned", ".work", "archive/old"):
            (self.home / "changes" / name).mkdir(parents=True)
        created = self.home / "changes/created-only/.openspec.yaml"
        created.write_bytes(b"created: 2026-01-01\n")
        pinned = self.home / "changes/pinned/.openspec.yaml"
        pinned.write_bytes(b"schema: spec-driven\n")
        before = self.tree()
        warnings = self.init(code=2)["unpinned_changes"]
        self.assertEqual(set(warnings), {"unpinned", "created-only"})
        self.assertIn("project default", warnings["unpinned"])
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.init("--adopt-schema")["unpinned_changes"], warnings)
        repeated = self.init()
        self.assertEqual(repeated["status"], "unchanged")
        self.assertEqual(repeated["unpinned_changes"], warnings)
        self.assertFalse((self.home / "changes/unpinned/.openspec.yaml").exists())
        self.assertEqual(created.read_bytes(), before[created.relative_to(self.root)])
        self.assertEqual(pinned.read_bytes(), before[pinned.relative_to(self.root)])
        for name in warnings:
            state = json.loads(self.run_command(
                sys.executable, SCRIPTS / "workflow.py", "--root", self.root, "status", name))
            self.assertIsNone(state["schema"])
            self.assertEqual(state["next"], "use-original-version")

    @unittest.skipUnless(OPENSPEC, "requires the OpenSpec CLI on PATH")
    def test_native_default_changes_an_unpinned_change_effective_schema(self):
        (self.home / "changes/unpinned").mkdir(parents=True)
        cmd = (OPENSPEC, "status", "--change", "unpinned", "--json")
        self.assertEqual(json.loads(self.run_command(*cmd))["schemaName"], "spec-driven")
        self.assertIn("unpinned", self.init(code=2)["unpinned_changes"])
        self.init("--adopt-schema")
        self.assertEqual(json.loads(self.run_command(*cmd))["schemaName"], "masterspec-v4")

    def test_duplicate_config_or_store_pointer_is_reported_without_writes(self):
        self.home.mkdir()
        config = self.home / "config.yaml"
        for invalid in (b"schema: v1\nschema: masterspec-v4\n", b"store: ../plans\n"):
            with self.subTest(config=invalid):
                config.write_bytes(invalid)
                before = self.tree()
                self.assertEqual(self.init("--adopt-schema", code=2)["status"], "conflict")
                self.assertEqual(self.tree(), before)


class ResolveRootsScenarios(ProjectCase):
    def test_resolve_selects_only_canonical_index(self):
        for dirname in [self.root, self.root / "masterspec",
                        self.home / "changes/archive/2026-01-01-old/snapshot"]:
            dirname.mkdir(exist_ok=True, parents=True)
            (dirname / "00-masterspec-index.md").write_text("old", encoding="utf-8")
        op = [sys.executable, SCRIPTS / "check-layout.py", self.root, "--resolve-roots"]
        self.run_command(*op, code=2)
        specs = self.home / "specs"
        specs.mkdir()
        (specs / "00-masterspec-index.md").write_text("# Index", encoding="utf-8")
        self.assertEqual(self.run_command(*op).splitlines(), [
            f"specs-root={specs}", f"changes-root={self.home / 'changes'}", "layout=openspec"])
        for arg in (self.root, specs):
            self.assertIn("misplaced: 0", self.run_command(
                sys.executable, SCRIPTS / "check-layout.py", arg, "--check"))


def _native_spec(root: Path) -> None:
    capability = root / "openspec" / "specs" / "mail" / "control"
    capability.mkdir(parents=True)
    (capability / "spec.md").write_text(
        "# Mail control Specification\n\n"
        "## Purpose\n"
        "Allow a mailbox owner to disable forwarding through an explicit command.\n\n"
        "## Requirements\n"
        "### Requirement: Stop forwarding\n"
        "The system SHALL stop forwarding after accepting the owner's OFF command.\n\n"
        "#### Scenario: Owner disables forwarding\n"
        "- **WHEN** the mailbox owner sends the OFF command\n"
        "- **THEN** subsequent messages are not forwarded\n",
        encoding="utf-8",
    )


@unittest.skipUnless(OPENSPEC, "requires the OpenSpec CLI on PATH")
class OpenspecLayoutAcceptance(ProjectCase):
    def setUp(self):
        super().setUp()
        self.init()

    def test_schema_and_native_instructions_use_project_default(self):
        self.run_command(OPENSPEC, "schema", "validate", "masterspec-v4")
        self.run_command(OPENSPEC, "new", "change", "probe")
        change = self.home / "changes/probe"
        native = lambda *args: json.loads(self.run_command(OPENSPEC, *args, "--change", "probe", "--json"))
        status = native("status")
        self.assertEqual(status["schemaName"], "masterspec-v4")
        self.assertEqual({key: val["outputPath"] for key, val in status["artifactPaths"].items()}, {
            "proposal": "proposal.md", "change": "change.md", "test-plan": "test-plan.md", "review": "verify-report.md",
            "design": "design.md", "tasks": "tasks.md"})
        states = {a["id"]: a["status"] for a in status["artifacts"]}
        self.assertEqual(states["proposal"], "ready")
        self.assertTrue(all(state == "blocked" for key, state in states.items() if key != "proposal"))
        # A partial summary accompanies the proposal without unlocking downstream artifacts.
        (change / "proposal.md").write_text("# Example", encoding="utf-8")
        (change / "summary.md").write_text("# First draft", encoding="utf-8")
        states = {a["id"]: a["status"] for a in native("status")["artifacts"]}
        self.assertEqual((states["change"], states["test-plan"]), ("ready", "blocked"))
        (change / "change.md").write_text("# Example", encoding="utf-8")
        states = {a["id"]: a["status"] for a in native("status")["artifacts"]}
        self.assertEqual((states["test-plan"], states["review"]), ("ready", "blocked"))
        instructions = native("instructions", "test-plan")
        self.assertEqual(instructions["outputPath"], "test-plan.md")
        self.assertIn("/mspx-test-plan", instructions["template"])
        # A report copied from a pre-upgrade change must not unlock new plans.
        (change / "verify-report.md").write_text("# Old review", encoding="utf-8")
        states = {a["id"]: a["status"] for a in native("status")["artifacts"]}
        self.assertEqual((states["design"], states["tasks"]), ("blocked", "blocked"))
        (change / "verify-report.md").unlink()
        (change / "test-plan.md").write_text("# Checks", encoding="utf-8")
        states = {a["id"]: a["status"] for a in native("status")["artifacts"]}
        self.assertEqual((states["review"], states["tasks"]), ("ready", "blocked"))
        (change / "verify-report.md").write_text("# Review", encoding="utf-8")
        states = {a["id"]: a["status"] for a in native("status")["artifacts"]}
        self.assertEqual(states, {"proposal": "done", "change": "done", "test-plan": "done", "review": "done",
                                  "design": "ready", "tasks": "ready"})
        instructions = native("instructions", "design")
        self.assertEqual(instructions["outputPath"], "design.md")
        self.assertIn("/mspx-continue", instructions["template"])
        self.assertIn("Метамодель MasterSpec 4.0", instructions["context"])
        self.assertIn("drift", instructions["context"])
        self.assertIn("summary.md", instructions["context"])
        for step in states:
            with self.subTest(step=step):
                self.assertIn("summary.md", native("instructions", step)["instruction"])
        # OpenSpec still requires only tasks for apply, even for an older package.
        (change / "summary.md").unlink()
        (change / "tasks.md").write_text("- [ ] 1.1 Publish", encoding="utf-8")
        status = native("status")
        self.assertEqual(status["applyRequires"], ["tasks"])
        instruction = native("instructions", "apply")["instruction"]
        self.assertLess(instruction.index("/mspx-red-tests"), instruction.index("/mspx-apply"))
        self.assertLess(instruction.index("/mspx-apply"), instruction.index("/mspx-sync"))
        self.assertNotIn("summary", status["artifactPaths"])

    def test_native_capabilities_and_archive_coexist(self):
        _native_spec(self.root)
        specs = self.home / "specs"
        fn_dir = specs / "01-requirements/02-functions"
        fn_dir.mkdir(parents=True)
        (fn_dir / "fn-send.md").write_text("---\ntype: fn\nslug: fn-send\n---\n", encoding="utf-8")
        (specs / "00-masterspec-index.md").write_text("# Index", encoding="utf-8")
        self.assertIn("misplaced: 0", self.run_command(
            sys.executable, SCRIPTS / "check-layout.py", self.root, "--check"))
        listed = json.loads(self.run_command(OPENSPEC, "list", "--specs", "--json"))
        self.assertEqual(listed["specs"], [{"id": "mail/control", "requirementCount": 1}])
        self.run_command(OPENSPEC, "validate", "mail/control", "--type", "spec", "--strict")
        self.run_command(OPENSPEC, "new", "change", "probe")
        (self.home / "changes/probe/tasks.md").write_text("- [ ] 1.1 step\n", encoding="utf-8")
        (self.home / "changes/archive/2026-08-06-old").mkdir(parents=True)
        listing = self.run_command(OPENSPEC, "list")
        self.assertIn("probe", listing)
        self.assertIn("0/1", listing)
        self.assertNotIn("2026-08-06-old", listing)


class MergeWorkflowNoHardcodedRoots(unittest.TestCase):
    """Страж регресса P1 (ревью Sol): обязательные команды merge-workflow не смеют
    хардкодить masterspec/ — в openspec-режиме такой rollback молча не откатывает."""

    def test_executable_fences_use_resolved_roots(self):
        ref = (Path(__file__).parents[1].parent / ".." / "sync" /
               "references" / "merge-workflow.md").resolve().read_text(encoding="utf-8")
        bad = []
        fence_lang = None
        for i, line in enumerate(ref.splitlines(), 1):
            if line.strip().startswith("```"):
                fence_lang = None if fence_lang is not None else line.strip()[3:] or "plain"
                continue
            # исполняемое в этом файле живёт ТОЛЬКО в bash-фенсах; фенсы без языка —
            # примеры текстов сообщений, их classic-конкретика покрыта шапкой файла
            if fence_lang != "bash" or line.lstrip().startswith("#"):
                continue
            if "masterspec/" in line and "<specs-root>" not in line \
                    and "<changes-root>" not in line \
                    and "references/" not in line and "../masterspec/" not in line:
                bad.append(f"{i}: {line.strip()[:90]}")
        self.assertEqual(bad, [], "исполняемые строки с жёстким masterspec/: %s" % bad)
        # inline-исполняемое вне fence: `find masterspec/ — smoke-check §9.1 ловился
        # только этим (находка re-check Sol: страж по fence его пропустил)
        inline_bad = [f"{i}: {l.strip()[:80]}" for i, l in
                      enumerate(ref.splitlines(), 1)
                      if "`find masterspec/" in l and "<specs-root>" not in l]
        self.assertEqual(inline_bad, [], "inline-команды с жёстким masterspec/: %s" % inline_bad)


if __name__ == "__main__":
    unittest.main()
