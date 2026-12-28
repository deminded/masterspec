"""The open PR carries both the reviewed specification and its implementation."""
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch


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
        source = c.root / "send.txt"
        c.write(source, "changed before apply")
        c.cli("gate", "apply", ok=False)
        source.unlink()
        self.assertEqual(c.cli("gate", "apply")["status"], "В реализации")
        c.write(source, "Sent")
        self.assertEqual(c.cli("gate", "apply")["next"], "apply")
        c.write(c.change / "tasks.md", "## 1. Plan\n- [x] Delivery TP:D1\n")
        self.assertEqual(c.cli("status")["next"], "green-tests")
        self.assertEqual(c.cli("green-tests")["next"], "wait-merge")
        original = Path.open

        def no_product_reads(path, *args, **kwargs):
            if path == source:
                self.fail("propose read implementation code")
            return original(path, *args, **kwargs)

        bases = c.cli("status")["test_bases"]
        self.assertTrue(bases)
        with patch.object(Path, "open", no_product_reads):
            for state in (c.cli("new", "--route", "implementation"), c.cli("status", "--preparation")):
                self.assertEqual(state["next"], "continue")
                self.assertIn("drift", state)
                self.assertNotIn("green_tests", state["checks"])
                self.assertEqual(state["test_bases"], bases)
        for step in ("proposal", "change", "test-plan", "design", "tasks"):
            with self.subTest(missing=step):
                path = c.change / (step + ".md")
                saved = path.read_bytes()
                path.unlink()
                try:
                    self.assertEqual(c.cli("status")["next"], step)
                    with patch.object(Path, "open", no_product_reads):
                        self.assertEqual(c.cli("status", "--preparation")["next"], step)
                        self.assertEqual(c.cli("new", "--route", "implementation")["next"], step)
                finally:
                    path.write_bytes(saved)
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

    def test_probe_subprocess_logs_do_not_break_green_registration(self):
        self.prepare()
        c = self.c
        c.write(self.red / "probe.py", """import subprocess, sys
from pathlib import Path

TARGETS = {"TP:D1"}
def command(stage):
    subprocess.run([sys.executable, "-c", "import sys; print(sys.argv[1])", stage], check=True)
def up(run_id):
    command("starting service")
def check(run_id, tp, row):
    command("checking service")
    return "Sent", Path("status.txt").read_text()
def down(run_id):
    command("stopping service")
""")
        product = c.root / "status.txt"
        c.write(product, "Pending")
        c.cli("begin", "red-tests")
        red = subprocess.run([sys.executable, "-B", self.red / "run.py"], cwd=c.root, capture_output=True, check=True)
        c.cli("record", "red-tests")
        c.cli("gate", "apply")
        c.write(product, "Sent")
        c.write(c.change / "tasks.md", "## 1. Plan\n- [x] Delivery TP:D1\n")
        green = c.cli("green-tests")
        self.assertEqual((green["next"], green["checks"]["green_tests"]), ("wait-merge", "pass"))
        self.assertEqual(json.loads(red.stdout), json.loads((self.red / "results.json").read_bytes()))
        self.assertEqual(red.stderr.splitlines(), [b"starting service", b"checking service", b"stopping service"])

    def test_ticket_binds_one_run_plan_probe_and_code(self):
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
        self.assertEqual(c.cli("gate", "apply")["next"], "apply")

    def test_replanning_after_apply_preserves_pr_and_original_red(self):
        self.prepare()
        c = self.c
        c.run_red()
        c.cli("gate", "apply")
        c.write(c.root / "send.txt", "Sent")
        journal = c.change / ".mspx-state.json"
        original = json.loads(journal.read_bytes())
        tasks = c.change / "tasks.md"
        c.write(tasks, "## 1. Plan\n- [x] Delivery TP:D1\n- [ ] Add metrics TP:D1\n")
        self.assertEqual(c.cli("status")["next"], "tasks")
        c.cli("gate", "apply", ok=False)
        c.cli("record", "tasks")
        self.assertEqual(self.summary.save()["next"], "apply")
        c.write(c.change / "design.md", "Updated delivery design")
        self.assertEqual(c.cli("status")["next"], "design")
        c.cli("record", "design")
        c.cli("record", "tasks")
        self.assertEqual(self.summary.save()["next"], "apply")
        c.cli("record", "approve", "--basis", "New decision")
        self.assertEqual(self.summary.save()["next"], "apply")
        c.write(self.red / "README.md", "How to run locally")
        state = c.cli("gate", "apply")
        self.assertEqual((state["feature_pr"], state["next"]), ("#23", "apply"))
        self.assertEqual((state["checks"]["feature_pr"], state["checks"]["red_tests"]), ("pass", "pass"))
        current = json.loads(journal.read_bytes())
        for field in ("feature-pr", "red-tests", "apply_started"):
            self.assertEqual(current[field], original[field])
        c.write(tasks, tasks.read_text().replace("[ ]", "[x]"))
        self.assertEqual(c.cli("green-tests")["next"], "wait-merge")
        c.write(self.red / "README.md", "Clarified instructions")
        self.assertEqual(c.cli("status")["next"], "wait-merge")
        for path in (c.change / "proposal.md", c.change / "test-plan.md"):
            with self.subTest(changed=path.name):
                saved = path.read_bytes()
                path.write_bytes(saved + b"\n")
                checks = c.cli("status")["checks"]
                self.assertEqual((checks["red_tests"], checks["green_tests"]), ("stale", "stale"))
                path.write_bytes(saved)
        c.write(self.red / "fixture.json", "{}")
        self.assertEqual(c.cli("status")["next"], "red-tests")

    def test_green_required_in_both_branches_and_bound_to_current_code(self):
        self.prepare()
        c = self.c
        c.run_red()
        c.cli("green-tests", ok=False)
        c.cli("gate", "apply")
        c.cli("green-tests", ok=False)
        c.write(c.change / "tasks.md", "## 1. Plan\n- [x] Delivery TP:D1\n")
        self.assertIn("expected GREEN", c.cli("green-tests", ok=False)["error"])
        self.assertEqual(c.cli("status")["next"], "green-tests")
        c.cli("gate", "apply")
        source = c.root / "send.txt"
        c.write(source, "Sent")
        feature = c.cli("green-tests")
        self.assertEqual(feature["next"], "wait-merge")
        self.assertEqual(feature["checks"]["green_tests"], "pass")
        c.integrate()
        c.cli("green-tests", ok=False)
        c.publish()
        state = c.cli("status")
        self.assertEqual((state["next"], state["checks"]["green_tests"]), ("green-tests", "stale"))
        c.cli("begin", "verify", ok=False)
        c.write(source, "Pending")
        c.cli("green-tests", ok=False)
        for action in ("verify", "certify"):
            c.cli("gate", action, ok=False)
        c.write(source, "Sent")
        release = c.cli("green-tests")
        self.assertEqual(release["next"], "verify")
        self.assertNotEqual(feature["green_result"]["run_id"], release["green_result"]["run_id"])
        # Keep GREEN fixed. Verification must also bind RED directly.
        engine = fixture.flow.Workflow(c.root, c.change.name)
        engine.status()
        before = engine.verify_input()
        engine.state["red-tests"]["run_id"] = "0" * 32
        self.assertNotEqual(before, engine.verify_input())
        self.assertEqual(c.verified("pass")["next"], "certify")
        c.write(source, "Pending")
        self.assertEqual(c.cli("status")["next"], "green-tests")
        c.cli("gate", "certify", ok=False)
        c.cli("green-tests", ok=False)
        c.write(source, "Sent")
        self.assertEqual(c.cli("status")["next"], "green-tests")
        self.assertEqual(c.cli("green-tests")["next"], "verify")
        c.verified("pass")
        self.assertEqual(c.certified()["next"], "release-complete")

    @unittest.skipUnless(os.name == "posix", "Simulate a Windows checkout of a POSIX baseline")
    def test_windows_uses_indexed_executable_mode_for_probes_and_code(self):
        self.prepare()
        c = self.c
        probe = "openspec/changes/send/red/up.sh"
        for name in (probe, "start.sh"):
            c.write(c.root / name, "#!/bin/sh\nexit 0\n")
            (c.root / name).chmod(0o755)
        c.run_red()
        c.commit("Track executable launchers")
        for name in (probe, "start.sh"):
            (c.root / name).chmod(0o644)
        self.assertEqual(c.cli("status")["checks"]["red_tests"], "stale")
        windows = SimpleNamespace(**vars(os))
        windows.name = "nt"
        with patch.object(fixture.flow, "os", windows):
            self.assertEqual(c.cli("status")["checks"]["red_tests"], "pass")
            for name in (probe, "start.sh"):
                c.git("update-index", "--chmod=-x", name)
                self.assertEqual(c.cli("status")["checks"]["red_tests"], "stale")
                c.git("update-index", "--chmod=+x", name)

    @unittest.skipUnless(os.name == "posix", "POSIX executable bit")
    def test_green_detects_disabled_launcher_and_rechecks_after_probing(self):
        self.prepare()
        c = self.c
        launcher = c.root / "start.sh"
        c.write(launcher, "#!/bin/sh\necho Pending\n")
        launcher.chmod(0o755)
        c.write(self.red / "probe.py", """import subprocess
from pathlib import Path
TARGETS = {"TP:D1"}
def up(run_id): pass
def check(run_id, tp, row):
    return "Sent", subprocess.check_output(["./start.sh"], text=True).strip()
def down(run_id):
    if Path(".work/change").exists():
        Path("start.sh").chmod(0o644)
""")
        c.cli("begin", "red-tests")
        subprocess.run([sys.executable, "-B", self.red / "run.py"], cwd=c.root, capture_output=True, check=True)
        c.cli("record", "red-tests")
        c.cli("gate", "apply")
        c.write(c.change / "tasks.md", "## 1. Plan\n- [x] Delivery TP:D1\n")
        c.write(launcher, "#!/bin/sh\necho Sent\n")
        self.assertEqual(c.cli("green-tests")["next"], "wait-merge")
        launcher.chmod(0o644)
        self.assertEqual(c.cli("status")["next"], "green-tests")
        c.cli("green-tests", ok=False)
        launcher.chmod(0o755)
        c.write(c.root / ".work/change", "change code during cleanup")
        self.assertIn("Inputs changed during GREEN", c.cli("green-tests", ok=False)["error"])
        self.assertEqual(c.cli("status")["checks"]["green_tests"], "missing")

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

    def test_release_plan_rejects_ignored_red_evidence_after_merge(self):
        self.prepare()
        c = self.c
        c.run_red()
        c.cli("gate", "apply")
        c.write(c.change / "tasks.md", "## 1. Plan\n- [x] Delivery TP:D1\n")
        c.implement()
        c.write(c.root / ".git/info/exclude", "openspec/changes/*/red/\n")
        c.commit("Omit ignored RED files")
        c.git("switch", "release/one")
        c.git("merge", "--no-ff", "feature/one/send", "-m", "Integrate reviewed feature")
        self.assertTrue((c.change / "red/results.json").is_file())
        self.assertEqual(c.git("ls-files", "openspec/changes/send/red"), "")
        with self.assertRaisesRegex(ValueError, "Commit the complete openspec/changes/send/red/"):
            fixture.flow.release.plan_release(c.root, ["send"], [], [])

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
        c.implement()
        c.git("add", ".gitignore", "send.txt")
        c.git("commit", "-qm", "Implement with ignored probes")
        c.verified("pass")
        c.cli("gate", "certify")
        c.write(c.change / "certification-report.md", "certification: full\nEVIDENCE: checks\n")
        error = c.cli("record", "certify", ok=False)["error"]
        self.assertIn("Commit the complete", error)
        c.git("add", "-f", "openspec/changes/send/red")
        c.git("commit", "-qm", "Include RED evidence without the journal entry")
        self.assertIn("Commit the RED receipt", c.cli("record", "certify", ok=False)["error"])
        c.commit("Include RED receipt")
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
