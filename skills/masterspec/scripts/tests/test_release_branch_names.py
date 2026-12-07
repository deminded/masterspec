"""Release naming and ownership across local and fetched Git branches."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("branch_fixture", Path(__file__).with_name("test_workflow_v4.py"))
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)
release = fixtures.flow.release


class ReleaseBranchNameTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.WorkflowTest()
        self.addCleanup(self.case.doCleanups)
        self.case.fixture(open_release=False)
        self.root = self.case.root
        self.source = release.branch_name(self.root)

    def test_hyphen_convention_through_plan_sync_certification_and_successor(self):
        c = self.case
        c.git("branch", "release-01.006.00")
        base = c.git("rev-parse", "HEAD")
        first = release.start(c.root, "01.006.01")
        self.assertEqual((first["base_commit"], first["branch"]), (base, "release-01.006.01"))
        c.commit("Open first registered release")
        self.assertEqual(release.feature(c.root, "send")["pr_base"], first["branch"])
        c.staged()
        c.planned()
        c.commit("Prepare change")
        c.git("switch", first["branch"])
        c.git("merge", "--no-ff", "feature/01.006.01/send", "-m", "Integrate change")
        self.assertEqual(c.cli("status")["next"], "release-plan")
        self.assertEqual(release.plan_release(c.root, ["send"], [], [])["branch"], first["branch"])
        c.baseline = c.commit("Set release plan")
        c.publish()
        c.verified()
        self.assertEqual(c.certified()["next"], "release-complete")
        tip = c.commit("Certify")
        self.assertEqual(release.start(c.root, "01.006.01")["base_commit"], base)
        c.git("branch", "release/legacy")  # A successor inherits its registered predecessor's convention.
        successor = release.start(c.root, "01.006.02")
        self.assertEqual((successor["branch"], successor["base_commit"]), ("release-01.006.02", tip))
        self.assertEqual(len(successor["archived"]), 1)
        self.assertEqual(c.git("rev-parse", first["branch"]), tip)
        self.assertEqual(c.git("branch", "--list", "release/01.006.*"), "")

    def test_remote_history_selects_convention_and_prevents_parallel_lineage(self):
        c = self.case
        c.git("remote", "add", "origin", ".")
        c.git("update-ref", "refs/remotes/origin/release-old", "HEAD")
        self.assertEqual(release.start(c.root, "new")["branch"], "release-new")
        c.commit("Record release")
        c.git("update-ref", "refs/remotes/origin/release-new", "HEAD")
        c.git("branch", "-m", "saved-local")
        c.git("switch", self.source)
        with self.assertRaisesRegex(ValueError, "existing release is registered at refs/remotes/origin/release-new"):
            release.start(c.root, "third", branch="release/third")
        self.assertEqual(release.branch_name(c.root), self.source)

    def test_preexisting_branch_and_interrupted_in_place_registration(self):
        c = self.case
        c.git("remote", "add", "origin", ".")
        c.git("update-ref", "refs/remotes/origin/release-one", "HEAD")
        with self.assertRaisesRegex(ValueError, "branch already exists"):
            release.start(c.root, "one", branch="release/one")
        c.git("switch", "-c", "release-one", "--track", "origin/release-one")
        rev = c.git("rev-parse", "HEAD")
        write = release.kernel().write_json

        def stop_before_registry(path, data):
            if path.name == ".mspx-release.json":
                raise OSError("interrupted registration")
            return write(path, data)

        with patch.object(release.kernel(), "write_json", side_effect=stop_before_registry):
            with self.assertRaisesRegex(OSError, "interrupted registration"):
                release.start(c.root, "one")
        with self.assertRaisesRegex(ValueError, "pending release"):
            release.start(c.root, "one", branch="release/one")
        result = release.start(c.root, "one")
        self.assertEqual((result["branch"], result["base_commit"]), ("release-one", rev))
        self.assertEqual(c.git("branch", "--list", "release/one"), "")

    def test_mixed_history_requires_explicit_branch_and_preserves_registry(self):
        c = self.case
        c.git("branch", "release/older")
        c.git("branch", "release-old")
        with self.assertRaisesRegex(ValueError, "--branch"):
            release.start(c.root, "one")
        self.assertFalse((c.root / release.REGISTRY).exists())
        self.assertEqual(release.branch_name(c.root), self.source)
        cmd = [sys.executable, str(release.BRANCH_DIR / "release_flow.py"), "--root", str(c.root),
               "start", "one", "--from", self.source, "--branch"]
        self.assertNotEqual(subprocess.run(cmd + ["release-wrong"], capture_output=True).returncode, 0)
        result = json.loads(subprocess.check_output(cmd + ["release-one"]))
        self.assertEqual(result["branch"], "release-one")
        with self.assertRaisesRegex(ValueError, "registered branch release-one"):
            release.start(c.root, "one", branch="release/one")

    def test_misregistered_real_branch_reports_both_names_until_corrected(self):
        c = self.case
        base = release.start(c.root, "one")["base_commit"]
        c.commit("Original slash registry")
        c.git("branch", "-m", "release-one")
        reason = release.context(c.root, "send", {})["reason"]
        for expected in ("Release branch mismatch", "release-one", "release/one", "base_commit"):
            self.assertIn(expected, reason)
        with self.assertRaisesRegex(ValueError, "Release branch mismatch"):
            release.plan_release(c.root, ["send"], [], [])
        with self.assertRaisesRegex(ValueError, "Release branch mismatch"):
            release.start(c.root, "one")
        data = release.registry(c.root)
        data["branch"] = "release-one"
        fixtures.flow.write_json(c.root / release.REGISTRY, data)
        c.commit("Correct branch binding after inspecting history")
        self.assertEqual(release.start(c.root, "one")["base_commit"], base)
        self.assertEqual(release.feature(c.root, "send")["pr_base"], "release-one")
