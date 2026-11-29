"""Verify published changes against real Git submodule pins and working copies."""

import importlib.util
from pathlib import Path
import unittest


spec = importlib.util.spec_from_file_location("gitlink_fixture", Path(__file__).with_name("test_workflow_v4.py"))
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)
flow = fixtures.flow


class GitlinkWorkflowTest(unittest.TestCase):
    def setUp(self):
        c = self.case = fixtures.WorkflowTest()
        self.addCleanup(c.doCleanups)
        c.fixture(open_release=False)
        self.service = c.root / "service"
        # Use Git's standard submodule layout with a gitfile and a real object database.
        child_git = c.root / ".git" / "modules" / "service"
        child_git.parent.mkdir()
        c.git("init", "-q", "--separate-git-dir", str(child_git), str(self.service))
        c.git("-C", str(self.service), "config", "user.name", "Fixture")
        c.git("-C", str(self.service), "config", "user.email", "test@example.invalid")
        c.write(self.service / "version.py", "VERSION = 1\n")
        c.git("-C", str(self.service), "add", "version.py")
        c.git("-C", str(self.service), "commit", "-qm", "Initial service")
        self.first = c.git("-C", str(self.service), "rev-parse", "HEAD")
        # Identical bytes at two real commits isolate the dependency on the gitlink OID.
        c.git("-C", str(self.service), "commit", "--allow-empty", "-qm", "Second service revision")
        self.second = c.git("-C", str(self.service), "rev-parse", "HEAD")
        c.git("config", "-f", ".gitmodules", "submodule.service.path", "service")
        c.git("config", "-f", ".gitmodules", "submodule.service.url", child_git.as_uri())
        c.git("config", "submodule.service.url", child_git.as_uri())
        c.git("-C", str(self.service), "checkout", "-q", self.first)
        c.commit("Pin service at its first revision")
        self.assertTrue(c.git("ls-files", "--stage", "--", "service").startswith("160000 " + self.first))

    def uninitialize(self):
        self.service.rename(self.case.root.parent / "parked-service")
        self.service.mkdir()
        self.case.git("config", "--remove-section", "submodule.service")

    def publish(self, *roots):
        c = self.case
        flow.release.start(c.root, "one")
        c.commit("Open first release")
        flow.release.feature(c.root, "send")
        c.staged("spec-only", *roots)
        c.planned()
        c.integrate()
        c.publish()

    def test_unselected_gitlink_survives_empty_or_absent_checkout_and_stales_on_oid_change(self):
        c = self.case
        selected = [c.root]
        populated = flow.code_revision(c.root, c.root, selected)
        self.uninitialize()
        self.assertEqual(list(self.service.iterdir()), [])
        self.assertEqual(flow.code_revision(c.root, c.root, selected), populated)
        c.write(self.service / "version.py", "VERSION = 999\n")
        with self.assertRaisesRegex(ValueError, "Nonempty submodule path has no Git checkout"):
            flow.code_revision(c.root, c.root, selected)
        (self.service / "version.py").unlink()
        self.service.rmdir()
        self.assertEqual(flow.code_revision(c.root, c.root, selected), populated)
        self.service.mkdir()
        self.publish()
        self.assertEqual(c.verified("pass")["next"], "certify")
        c.commit("Record verification against the original pin")
        c.git("update-index", "--cacheinfo", f"160000,{self.second},service")
        c.git("commit", "-qm", "Select second service revision without a checkout")
        status = c.cli("status")
        self.assertEqual((status["next"], status["checks"]["verify"]), ("verify", "stale"))

    def test_explicit_checkout_tracks_head_and_working_bytes_and_rolls_over_certified_pin(self):
        c = self.case
        self.publish("--code-root", ".", "--code-root", "service")
        self.assertEqual(c.verified("pass")["next"], "certify")
        c.write(self.service / "version.py", "VERSION = 2\n")
        self.assertEqual(c.cli("status")["checks"]["verify"], "stale")
        c.git("-C", str(self.service), "restore", "version.py")
        c.git("-C", str(self.service), "checkout", "-q", self.second)
        self.assertEqual(c.cli("status")["checks"]["verify"], "stale")
        c.git("-C", str(self.service), "checkout", "-q", self.first)
        status = c.certified()
        self.assertEqual(status["next"], "release-complete")
        commits = {r["root"]: r["commit"] for r in status["certified_revisions"]}
        self.assertEqual(commits["service"], self.first)
        c.commit("Certify the checked out service")
        # A successor uses the certified child revision even if the checkout moved.
        c.git("-C", str(self.service), "checkout", "-q", self.second)
        self.assertEqual(len(flow.release.start(c.root, "two")["archived"]), 1)

    def test_unselected_dirty_checkout_blocks_verification_even_with_submodule_ignore_all(self):
        c = self.case
        self.publish()
        c.git("config", "submodule.service.ignore", "all")
        c.write(self.service / "version.py", "VERSION = 3\n")
        self.assertIn("differs from its pin", c.cli("begin", "verify", ok=False)["error"])
        c.git("-C", str(self.service), "restore", "version.py")
        checked = c.cli("begin", "verify")["report_inputs"]["verify"]
        c.write_verification(checked, "PASS", "Fixture service at the pinned revision")
        c.git("-C", str(self.service), "checkout", "-q", self.second)
        self.assertIn("differs from its pin", c.cli("record", "verify", ok=False)["error"])
        c.git("-C", str(self.service), "checkout", "-q", self.first)
        self.assertEqual(c.cli("status")["checks"]["verify"], "missing")
        self.assertEqual(c.verified("pass")["next"], "certify")

    def test_selected_child_alone_binds_own_head_and_requires_committed_parent_pin(self):
        c = self.case
        self.publish("--code-root", "service")
        self.assertEqual(c.verified("pass")["next"], "certify")
        c.git("-C", str(self.service), "checkout", "-q", self.second)
        self.assertEqual(c.cli("status")["checks"]["verify"], "stale")
        c.verified("pass")
        c.cli("gate", "certify")
        c.write(c.change / "certification-report.md", "certification: full\nEVIDENCE: verified child\n")
        self.assertIn("verified submodule pin", c.cli("record", "certify", ok=False)["error"])
        c.git("add", "--", "service")
        self.assertEqual(c.cli("status")["checks"]["verify"], "stale")
        c.verified("pass")
        c.cli("gate", "certify")
        self.assertIn("verified submodule pin", c.cli("record", "certify", ok=False)["error"])
        c.git("commit", "-qm", "Pin the verified service")
        cert = c.certified()["certified_revisions"]
        self.assertEqual([(r["root"], r["commit"], r["project_gitlink"]) for r in cert],
                         [("service", self.second, "service")])
        c.commit("Certify the service")
        c.git("update-index", "--cacheinfo", f"160000,{self.first},service")
        self.assertFalse(flow.Workflow(c.root, "send").ready_for_rollover())
        c.git("update-index", "--cacheinfo", f"160000,{self.second},service")
        c.git("-C", str(self.service), "checkout", "-q", self.first)
        self.assertEqual(len(flow.release.start(c.root, "two")["archived"]), 1)

    def test_required_root_must_be_initialized_and_gitlink_is_not_documentation(self):
        c = self.case
        self.uninitialize()
        package = flow.Workflow(c.root, "send")
        for existing in (True, False):
            with self.subTest(existing=existing):
                if not existing:
                    self.service.rmdir()
                with self.assertRaisesRegex(ValueError, "initialize.*checkout"):
                    package.normalize_roots([".", "service"])
                package.code_roots, package.code = [".", "service"], None
                with self.assertRaisesRegex(ValueError, "initialize.*checkout"):
                    package.code_fingerprint()
        # Even a doc-like name in an index without .gitmodules still represents code.
        c.git("rm", "--cached", "service", ".gitmodules")
        (c.root / ".gitmodules").unlink()
        c.git("update-index", "--add", "--cacheinfo", f"160000,{self.first},manual.md")
        package.route, package.code_roots = "spec-only", ["."]
        self.assertFalse(package.may_skip_code())


if __name__ == "__main__":
    unittest.main()
