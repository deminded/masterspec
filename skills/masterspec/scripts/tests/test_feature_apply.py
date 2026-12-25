"""The open PR carries both the reviewed specification and its implementation."""
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import subprocess
import sys
import unittest


spec = spec_from_file_location("feature_fixture", Path(__file__).with_name("test_change_summary.py"))
fixture = module_from_spec(spec)
spec.loader.exec_module(fixture)


class FeatureApplyTests(unittest.TestCase):
    def setUp(self):
        self.summary = fixture.SummaryTests()
        self.addCleanup(self.summary.doCleanups)
        self.summary.setUp()
        self.c = self.summary.c
        self.red = self.c.change / "red"

    def prepare(self):
        c = self.c
        c.staged("implementation")
        c.planned("implementation")
        c.cli("record", "feature-pr", "--basis", "#23", ok=False)
        self.assertTrue(self.summary.save()["pr_ready"])
        c.cli("record", "feature-pr", "--basis", " ", ok=False)
        c.cli("gate", "apply", ok=False)
        c.cli("begin", "red-tests", ok=False)
        state = c.cli("record", "feature-pr", "--basis", "#23")
        self.assertEqual((state["next"], state["feature_pr"]), ("red-tests", "#23"))
        self.assertEqual(c.cli("status")["checks"]["feature_pr"], "pass")

    def test_feature_rechecks_inputs_but_resumes_after_product_edits(self):
        self.prepare()
        c = self.c
        c.run_red()
        before = (self.red / "results.json").read_bytes()
        for filename in ("probe.py", "run.py", "plan.json", "results.json"):
            with self.subTest(filename=filename):
                path = self.red / filename
                saved = path.read_bytes()
                path.write_bytes(saved + b"\n")
                self.assertEqual(c.cli("status")["next"], "red-tests")
                c.cli("gate", "apply", ok=False)
                path.write_bytes(saved)
        source = c.root / "send.py"
        c.write(source, "changed before apply")
        c.cli("gate", "apply", ok=False)
        source.unlink()
        self.assertEqual(c.cli("gate", "apply")["status"], "В реализации")
        c.write(source, "changed after apply")
        self.assertEqual(c.cli("gate", "apply")["next"], "apply")
        c.write(c.change / "tasks.md", "## 1. Plan\n- [x] Delivery TP:D1\n")
        self.assertEqual(c.cli("status")["next"], "wait-merge")
        self.assertIn("body", self.summary.run_summary("--pr-body"))
        for gate in ("sync", "verify", "certify"):
            c.cli("gate", gate, ok=False)
        attempt = subprocess.run([sys.executable, "-B", self.red / "run.py"], cwd=c.root, capture_output=True)
        self.assertNotEqual(attempt.returncode, 0)
        self.assertIn(b"--green", attempt.stderr)
        self.assertEqual(before, (self.red / "results.json").read_bytes())
        c.write(c.change / "design.md", "A different design")
        self.assertEqual(c.cli("status")["next"], "design")
        c.cli("gate", "apply", ok=False)

    def test_ticket_binds_one_run_plan_probe_code_and_approval(self):
        self.prepare()
        c = self.c
        c.run_red(register=False)
        result = json.loads((self.red / "results.json").read_bytes())
        for path in (self.red / "probe.py", self.red / "plan.json", self.red / "run.py"):
            with self.subTest(file=path.name):
                saved = path.read_bytes()
                path.write_bytes(saved + b"\n")
                c.cli("record", "red-tests", ok=False)
                path.write_bytes(saved)
        c.write(c.root / "other.py", "revision = 2")
        c.cli("record", "red-tests", ok=False)
        (c.root / "other.py").unlink()
        c.cli("begin", "red-tests")
        self.assertNotEqual(result["run_id"], json.loads((self.red / "plan.json").read_bytes())["run_id"])
        c.cli("record", "red-tests", ok=False)
        c.run_red()
        c.cli("record", "approve", "--basis", "New decision")
        self.summary.save()
        self.assertEqual(c.cli("status")["next"], "feature-pr")
        c.cli("gate", "apply", ok=False)
        self.assertEqual(c.cli("record", "feature-pr", "--basis", "#23")["next"], "red-tests")

    def test_feature_pr_does_not_replace_spec_publication(self):
        c = self.c
        c.staged()
        c.planned()
        self.summary.save()
        c.cli("record", "feature-pr", "--basis", "#22", ok=False)
        c.cli("begin", "red-tests", ok=False)
        c.cli("gate", "apply", ok=False)
        self.assertFalse(self.red.exists())
        self.assertEqual(c.cli("status")["next"], "feature-pr")

    def test_untracked_red_evidence_blocks_full_release_after_early_merge(self):
        c = self.c
        c.staged("implementation")
        c.planned("implementation")
        c.integrate()
        c.publish()
        c.write(c.root / ".gitignore", "openspec/changes/*/red/\n")
        c.run_red()
        c.cli("gate", "apply")
        c.write(c.change / "tasks.md", "## 1. Plan\n- [x] Delivery TP:D1\n")
        c.commit("Implement with ignored probes")
        c.verified("pass")
        c.cli("gate", "certify")
        c.write(c.change / "certification-report.md", "certification: full\nEVIDENCE: checks\n")
        error = c.cli("record", "certify", ok=False)["error"]
        self.assertIn("Commit the complete", error)
        c.git("add", "-f", "openspec/changes/send/red")
        c.commit("Include RED evidence")
        self.assertEqual(c.certified()["next"], "release-complete")
        (self.red / "results.json").unlink()
        self.assertEqual(c.cli("status")["next"], "red-tests")
        c.cli("gate", "certify", ok=False)

    def test_do_not_clobber_existing_files_or_accept_empty_probe(self):
        self.prepare()
        c = self.c
        c.cli("begin", "red-tests", ok=False)
        c.write(self.red / "probe.py", "# initial\n")
        c.write(self.red / "results.json", "existing data")
        c.cli("begin", "red-tests", ok=False)
        self.assertEqual((self.red / "results.json").read_text(), "existing data")
        self.assertFalse((self.red / "run.py").exists())
