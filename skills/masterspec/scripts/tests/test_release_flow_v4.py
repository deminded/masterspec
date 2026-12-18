"""Real branches, dependency order and overlap handling across feature PRs."""

from functools import partial
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


fixture_path = Path(__file__).with_name("test_workflow_v4.py")
spec = importlib.util.spec_from_file_location("release_workflow_fixture", fixture_path)
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)
release = fixtures.flow.release


class FreshCloneTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "source"
        self.source.mkdir()
        release.git(self.source, "init", "-q", "-b", "main")
        installer = fixtures.module("clone_test_init", release.BRANCH_DIR.parents[1] / "init/scripts/init_project.py")
        installer.install(self.source)
        self.commit(self.source)

    def commit(self, root):
        release.git(root, "add", "-A")
        release.git(root, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid", "commit", "-qm", "stage")
        return release.git(root, "rev-parse", "HEAD").stdout.decode().strip()

    def clone(self, source, name):
        dest = self.source.parent / name
        release.git(self.source.parent, "clone", "-q", str(source), str(dest))
        return dest

    def test_start_with_committed_factory_and_empty_changes(self):
        target = self.source / "openspec/specs" / fixtures.TARGET
        target.parent.mkdir(parents=True)
        target.write_text(fixtures.ORIGINAL, encoding="utf-8")
        revision = self.commit(self.source)
        root = self.clone(self.source, "working")
        self.assertFalse((root / "openspec/changes").exists())
        start = release.start(root, "one")
        self.assertEqual(start["base_commit"], revision)
        self.assertEqual(start["compatibility"]["checked"], 1)
        self.assertEqual(start["archived"], [])
        self.assertEqual(release.branch_name(root), "release/one")
        self.assertTrue((root / "openspec/changes").is_dir())
        self.assertEqual(release.start(root, "one")["base_commit"], revision)

    def test_empty_factory_preflight_and_first_feature_across_checkouts(self):
        root = self.clone(self.source, "working")
        specs = root / "openspec/specs"
        self.assertFalse(specs.exists())
        preflight = fixtures.flow.compatibility.preflight(fixtures.flow, root)
        self.assertEqual(preflight, {"checked": 0, "compatible": True, "issues": []})
        self.assertFalse(specs.exists())  # Standalone preflight is read-only.
        self.assertEqual(release.start(root, "one")["compatibility"], preflight)
        self.assertTrue(specs.is_dir())
        self.commit(root)
        empty_release = self.clone(root, "release-checkout")
        self.assertEqual(release.feature(empty_release, "send")["pr_base"], "release/one")
        feature = self.clone(empty_release, "feature-checkout")
        state = fixtures.flow.Workflow(feature, "send").new("spec-only")
        self.assertEqual(state["next"], "proposal")
        self.assertTrue((feature / "openspec/specs").is_dir())

    def test_existing_add_only_change_can_be_reviewed_in_fresh_clone(self):
        release.start(self.source, "one")
        self.commit(self.source)
        release.feature(self.source, "send")
        fixtures.flow.Workflow(self.source, "send").new("spec-only")
        package = self.source / "openspec/changes/send"
        (package / "proposal.md").write_text("Introduce a glossary.", encoding="utf-8")
        (package / "new").mkdir()
        (package / "new/00-glossary.md").write_text("# Glossary\n", encoding="utf-8")
        (package / "change.md").write_text("""# Change: send
> **Статус**: Черновик
> **Область**: spec-only
## 2. Затронутые артефакты
### 2.1. MODIFIED
Нет изменений.
### 2.2. ADDED
| # | Тип | Slug | Путь | Описание |
|---|---|---|---|---|
| 1 | glossary | 00-glossary | 00-glossary.md | Add glossary |
### 2.3. REMOVED
Нет изменений.
## 4. MODIFIED
Нет изменений.
## 5. ADDED
- `new/00-glossary.md` — glossary
""", encoding="utf-8")
        self.commit(self.source)
        c = fixtures.WorkflowTest()
        c.root = self.clone(self.source, "continued")
        c.change = c.root / "openspec/changes/send"
        specs = c.root / "openspec/specs"
        self.assertFalse(specs.exists())
        c.write_route("00-glossary")
        c.start_review("00-glossary")
        scope = fixtures.SCRIPT.with_name("check-change-scope.py")
        for args in ([], ["--factory", specs]):
            subprocess.run([sys.executable, scope, c.change, *args], check=True, capture_output=True)
        preview = subprocess.run([sys.executable, fixtures.SCRIPT.with_name("change_projection.py"), c.change],
                                 check=True, capture_output=True)
        info = json.loads(preview.stdout)
        self.assertEqual(list(Path(info["baseline"]).iterdir()), [])
        self.assertEqual(info["changed_files"], ["00-glossary.md"])
        c.write_review()
        self.assertEqual(c.cli("record", "review", "--verdict", "pass")["next"], "approval")
        self.assertFalse(specs.exists())
        typo = subprocess.run([sys.executable, scope, c.change, "--factory", specs.with_name("specc")],
                              capture_output=True)
        self.assertNotEqual(typo.returncode, 0)
        self.assertIn(b"missing specification directory", typo.stderr)

    def test_missing_schema_is_not_an_initialized_clone(self):
        root = self.clone(self.source, "working")
        (root / "openspec/schemas/masterspec-v4/schema.yaml").unlink()
        with self.assertRaisesRegex(ValueError, "Missing project schema"):
            release.start(root, "one")
        self.assertEqual(release.branch_name(root), "main")
        self.assertFalse((root / "openspec/changes").exists())

    def test_deleted_tracked_factory_is_not_empty(self):
        (self.source / "openspec/specs/00-glossary.md").write_text("# Glossary", encoding="utf-8")
        self.commit(self.source)
        root = self.clone(self.source, "working")
        specs = root / "openspec/specs"
        (specs / "00-glossary.md").unlink()
        specs.rmdir()
        for staged in (False, True):
            with self.subTest(staged=staged):
                if staged:
                    release.git(root, "add", "-u")
                with self.assertRaisesRegex(ValueError, "Restore missing tracked files"):
                    fixtures.flow.compatibility.preflight(fixtures.flow, root)
                with self.assertRaisesRegex(ValueError, "Restore missing tracked files"):
                    release.start(root, "one")
        self.assertEqual(release.branch_name(root), "main")
        self.assertFalse(specs.exists())


class ReleaseFlowTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.WorkflowTest()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.root = self.case.root

    def test_preserve_release_lineage_and_early_dirty_failure(self):
        current = self.case.git("branch", "--show-current")
        self.assertEqual(current, "feature/one/send")
        with self.assertRaisesRegex(ValueError, "previous release branch"):
            release.start(self.root, "illegal")
        self.assertEqual(self.case.git("branch", "--show-current"), current)
        self.case.git("switch", "release/one")
        spec_doc = self.case.specs / fixtures.TARGET
        spec_doc.write_text("Uncommitted normative change", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Commit or resolve"):
            release.start(self.root, "two")
        self.assertEqual(self.case.git("branch", "--show-current"), "release/one")
        self.assertEqual(spec_doc.read_text(encoding="utf-8"), "Uncommitted normative change")

    def test_recover_start_interrupted_between_branch_switch_and_registry_write(self):
        self.case.git("switch", "release/one")
        sha = self.case.git("rev-parse", "HEAD")
        put = release.kernel().write_json
        def stop_at_registry(path, data):
            if path.name == ".mspx-release.json":
                raise OSError("interrupted after switch")
            put(path, data)
        with patch.object(release.kernel(), "write_json", side_effect=stop_at_registry):
            with self.assertRaisesRegex(OSError, "interrupted after switch"):
                release.start(self.root, "two")
        self.assertEqual(self.case.git("branch", "--show-current"), "release/two")
        result = release.start(self.root, "two")
        self.assertEqual(result["base_commit"], sha)
        self.assertEqual(self.case.git("rev-parse", "release/one"), sha)
        self.assertEqual(release.registry(self.root)["previous_release"], "one")
        with self.assertRaisesRegex(ValueError, "Commit or resolve"):
            release.feature(self.root, "new-work")
        self.case.commit("Initialize release/two")
        self.assertEqual(release.feature(self.root, "new-work")["pr_base"], "release/two")

    def test_published_plan_validates_sync_evidence_without_scanning_code(self):
        c = self.case
        c.staged()
        c.planned()
        c.integrate()
        c.publish()
        registry = c.root / release.REGISTRY
        original = registry.read_bytes()
        with patch.object(release.kernel().Workflow, "code_fingerprint",
                          side_effect=AssertionError("planning tried to scan implementation code")):
            plan = release.plan_release(c.root, ["send"], [], [])
            self.assertEqual(plan, {"branch": "release/one", **json.loads(original)["plan"]})
            self.assertEqual(registry.read_bytes(), original)

            target = c.specs / fixtures.TARGET
            published = target.read_bytes()
            c.write(target, "A change made outside the sync transaction")
            c.commit("Change a published target")
            with self.assertRaisesRegex(ValueError, "differs from the release receipts"):
                release.plan_release(c.root, ["send"], [], [])
            target.write_bytes(published)
            c.write(c.change / "apply-report.md", "A replacement sync report")
            c.commit("Restore target and replace the recorded report")
            with self.assertRaisesRegex(ValueError, "sync evidence changed"):
                release.plan_release(c.root, ["send"], [], [])
            self.assertEqual(registry.read_bytes(), original)

    def test_conflicting_feature_prs_need_order_and_resolution(self):
        c = self.case
        original_cli = c.cli
        c.staged()
        c.planned()
        c.commit("Feature send ready for PR")
        c.git("switch", "release/one")
        release.feature(self.root, "other")
        c.change = c.changes / "other"
        c.cli = partial(original_cli, name="other")
        c.staged(outcome="Sent with validation")
        c.planned()
        c.commit("Feature other ready for PR")
        with self.assertRaisesRegex(ValueError, "release branch"):
            release.plan_release(self.root, ["other"], [], [])
        c.git("switch", "release/one")
        for name in ("send", "other"):
            c.git("merge", "--no-ff", "feature/one/" + name, "-m", "Merge reviewed " + name)
        # Even a committed change on an unrelated normative path is premature.
        unexpected = c.specs / "unexpected.md"
        c.write(unexpected, "Published in a feature before the release sync")
        c.commit("Accidentally include normative changes")
        with self.assertRaisesRegex(ValueError, "release baseline"):
            release.plan_release(self.root, ["send", "other"], [], [])
        unexpected.unlink()
        c.commit("Restore normative baseline")
        for order, dep, resolutions, expected in [
                (["send"], [], [], "exactly once"),
                (["send","other"], ["send:other"], [], "conflicts with"),
                (["send","other"], ["other:send"], [], "conflict decisions")]:
            with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, expected):
                release.plan_release(self.root, order, dep, resolutions)
        record = release.plan_release(self.root, ["send","other"], ["other:send"],
                                      [fixtures.TARGET + "=Preserve delivery and validation"])
        self.assertEqual(record["overlaps"], {fixtures.TARGET: ["send","other"]})
        self.assertEqual(record["dependencies"], [["other", "send"]])
        self.assertFalse(release.context(self.root, "other", release.changes(self.root)["other"])["plan_ready"])
        c.commit("Integration plan")
        self.assertEqual(c.cli("status")["next"], "wait-sync")
        self.assertEqual(original_cli("status", name="send")["next"], "sync")
        proposal = (c.change / "proposal.md").read_bytes()
        c.write(c.change / "proposal.md", "A different proposal")
        self.assertFalse(release.context(self.root, "other", release.changes(self.root)["other"])["plan_ready"])
        (c.change / "proposal.md").write_bytes(proposal)

        def publish(name, text):
            c.cli = partial(original_cli, name=name)
            c.change = c.changes / name
            c.cli("gate", "sync")
            target = c.specs / fixtures.TARGET
            before = fixtures.flow.file_hash(target)
            c.write(target, fixtures.ORIGINAL.replace("Pending", text))
            c.write(c.change / "apply-transaction.json", json.dumps({
                "baseline_sha": c.git("rev-parse", "HEAD"),
                "targets": [{"path": fixtures.TARGET, "before_sha256": before,
                             "after_sha256": fixtures.flow.file_hash(target)}]}))
            c.write(c.change / "apply-report.md", "Published\ncertification: pending")
            c.cli("record", "sync")
            c.commit("Publish " + name)

        publish("send", "Sent")
        self.assertEqual(c.cli("status")["next"], "wait-release-sync")
        c.cli = partial(original_cli, name="other")
        c.change = c.changes / "other"
        self.assertEqual(c.cli("status")["next"], "test-plan")
        c.approved()
        c.cli("record", "tasks")
        c.commit("Review other against the published send specification")
        publish("other", "Sent with validation")
        for name in ("send", "other"):
            c.cli = partial(original_cli, name=name)
            c.change = c.changes / name
            c.verified()
            self.assertEqual(c.certified()["next"], "release-complete")
            c.commit("Certify " + name)
        previous = c.git("rev-parse", "HEAD")
        successor = release.start(self.root, "two")
        self.assertEqual(len(successor["archived"]), 2)
        self.assertEqual(c.git("rev-parse", "release/one"), previous)
        self.assertFalse(release.changes(self.root))


class BaselineCorrectionTests(unittest.TestCase):
    def setUp(self):
        c = self.case = fixtures.WorkflowTest()
        self.addCleanup(c.doCleanups)
        c.fixture(open_release=False)
        self.dependency = c.specs / "01-requirements/02-functions/fn-ack.md"
        first_source = "- docs:openspec/specs/01-requirements/01-system/as-demo.md#system\n"
        second_source = f"- docs:openspec/specs/{fixtures.TARGET}#send\n"
        self.corrected = ("---\ntype: function\nslug: fn-ack\nprovenance:\n"
                          + first_source + second_source + "---\n# Acknowledge\n")
        c.write(self.dependency, self.corrected.replace(second_source, "provenance:\n" + second_source))
        self.original_base = c.commit("Import existing specification with duplicate provenance")
        preflight = fixtures.flow.compatibility.preflight(fixtures.flow, c.root)
        issue, = preflight["issues"]
        self.assertEqual(issue["path"], self.dependency.relative_to(c.specs).as_posix())
        self.assertIn("duplicate provenance", " ".join(issue["reasons"]))
        self.assertEqual(issue["review_impact"]["as_dependency"], "blocker")

    def open_dependent_change(self):
        c = self.case
        start = release.start(c.root, "one")
        c.commit("Open first release")
        release.feature(c.root, "send")
        c.staged()
        with (c.change / "change.md").open("a", encoding="utf-8") as change:
            change.write("\n## 7. Влияние\nDelivery depends on -> fn-ack.\n")
        return start["base_commit"]

    def test_source_repair_before_start_allows_review_plan_and_sync(self):
        c = self.case
        c.write(self.dependency, self.corrected)
        repaired_base = c.commit("Keep both source references under one provenance key")
        self.assertEqual(fixtures.flow.compatibility.preflight(fixtures.flow, c.root)["issues"], [])
        self.assertEqual(self.open_dependent_change(), repaired_base)
        c.planned()
        c.integrate()
        c.publish()
        self.assertEqual(c.cli("status")["next"], "verify")
        self.assertEqual(self.dependency.read_text(encoding="utf-8"), self.corrected)

    def test_repair_in_feature_unblocks_review_but_repeated_start_preserves_baseline(self):
        c = self.case
        self.assertEqual(self.open_dependent_change(), self.original_base)
        self.assertEqual(c.cli("status")["next"], "resolve-inputs")
        self.assertIn("duplicate provenance", c.cli("begin", "review", ok=False)["error"])
        c.write(self.dependency, self.corrected)
        c.commit("Repair baseline declaration in feature branch")
        c.planned()
        c.commit("Feature ready for PR")
        c.git("switch", "release/one")
        c.git("merge", "--no-ff", "feature/one/send", "-m", "Integrate reviewed feature")
        with self.assertRaisesRegex(ValueError, "release baseline"):
            release.plan_release(c.root, ["send"], [], [])
        self.assertEqual(release.start(c.root, "one")["base_commit"], self.original_base)
        with self.assertRaisesRegex(ValueError, "release baseline"):
            release.plan_release(c.root, ["send"], [], [])


if __name__ == "__main__":
    unittest.main()
