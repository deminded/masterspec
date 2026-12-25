"""Exercise the standalone runner in a project with no installed extension."""
from copy import deepcopy
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


spec = spec_from_file_location("red_tests", Path(__file__).resolve().parents[1] / "red_tests.py")
red = module_from_spec(spec)
spec.loader.exec_module(red)

PROBE = """
from pathlib import Path

TARGETS = {"TP:B1"}

def up(run_id):
    print("environment ready")
    Path("started").write_text(run_id)

def check(run_id, tp, row):
    assert Path("started").read_text() == run_id
    expected = row["expected"]
    observed = int(Path("current").read_text()) if tp == "TP:B1" else True
    return expected, observed

def down(run_id):
    assert Path("started").read_text() == run_id
    Path("started").unlink()
"""


class RedTests(unittest.TestCase):
    def setUp(self):
        project = TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.root = Path(project.name).resolve()
        self.folder = self.root / "openspec/changes/check/red"
        self.folder.mkdir(parents=True)
        self.plan = dict(run_id="e" * 32, checked_input="a" * 64,
                         checks={"TP:B1": {"expected": 0}, "TP:R1": {"expected": True}})
        (self.folder / "plan.json").write_text(json.dumps(self.plan))
        (self.folder / "run.py").write_bytes(red.runner_bytes())
        self.probe = self.folder / "probe.py"
        self.probe.write_text(PROBE)
        self.result = self.folder / "results.json"
        self.current = self.root / "current"
        self.current.write_text("-1")

    def launch(self, *args, ok=True, error=None):
        process = subprocess.run([sys.executable, "-IB", self.folder / "run.py", *args],
                                 cwd=self.root, capture_output=True, text=True)
        self.assertEqual(process.returncode == 0, ok, process.stdout + process.stderr)
        if error:
            self.assertIn(error, process.stderr)
        self.assertFalse((self.root / "started").exists())
        return json.loads(process.stdout) if process.stdout else None

    def test_red_then_green_preserves_measurements_and_reuses_oracles(self):
        result = self.launch()
        self.assertEqual(result, red.read_json(self.result))
        self.assertEqual(result["checks"]["TP:B1"], dict(target=True, verdict="RED", observed=-1,
                                                         expected=0, exit_code=4, cause="product"))
        self.assertEqual(result["checks"]["TP:R1"]["verdict"], "PASS")
        before = {p.name: p.read_bytes() for p in self.folder.iterdir()}
        self.launch("--green", ok=False)
        self.current.write_text("0")
        green = self.launch("--green")
        self.assertNotEqual(green["run_id"], result["run_id"])
        self.assertEqual(green["checks"]["TP:B1"]["verdict"], "PASS")
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.folder.iterdir()})
        self.current.write_text("2")
        self.probe.write_text(PROBE.replace('expected = row["expected"]', 'expected = 2 if tp == "TP:B1" else True'))
        self.launch("--green", ok=False)

    def test_green_rejects_environment_failures_even_with_correct_product(self):
        self.launch()
        self.current.write_text("0")
        for stage, probe, verdict in [
                ("up", PROBE.replace("write_text(run_id)", "write_text(run_id)\n    return 3"), "NOT CHECKED"),
                ("down", PROBE + "    return 3\n", "PASS")]:
            with self.subTest(stage=stage):
                self.probe.write_text(probe)
                result = self.launch("--green", ok=False, error="GREEN environment startup or cleanup failed")
                self.assertEqual(result[stage], 3)
                self.assertEqual({row["verdict"] for row in result["checks"].values()}, {verdict})

    def test_interrupted_retry_replaces_previous_red_before_loading_probe(self):
        self.launch()
        self.probe.write_text("raise SystemExit(0)")
        self.launch(ok=False, error="probe.py exited before completing the run")
        self.assertEqual(red.read_json(self.result), {"run_id": self.plan["run_id"], "mode": "in-progress"})

    def test_no_false_red_or_stale_success_on_failed_retry(self):
        self.launch()
        for problem, probe in [
                ("target already passes", PROBE.replace("return expected, observed", "return expected, expected")),
                ("control mismatch", PROBE.replace("else True", "else 1")),
                ("no targets", PROBE.replace('{"TP:B1"}', "set()")),
                ("unknown target", PROBE.replace('{"TP:B1"}', '{"TP:OTHER"}')),
                ("early exit", "raise SystemExit(0)"),
                ("startup", PROBE.replace('write_text(run_id)', 'write_text(run_id)\n    return 3')),
                ("transport", PROBE.replace("return expected, observed", "raise TimeoutError")),
                ("cleanup", PROBE + "    raise RuntimeError\n"),
                ("null observation", PROBE.replace("return expected, observed", "return expected, None")),
                ("missing measurement", PROBE.replace("return expected, observed", "return None"))]:
            with self.subTest(problem=problem):
                self.probe.write_text(probe)
                data = self.launch(ok=False)
                if problem in ("startup", "transport", "missing measurement", "null observation"):
                    self.assertEqual(data["checks"]["TP:B1"]["verdict"], "NOT CHECKED")
                with self.assertRaises(ValueError):
                    red.validate(self.plan, red.read_json(self.result))

    def test_validation_recomputes_verdict_without_loading_project_code(self):
        result = self.launch()
        self.probe.write_text('raise RuntimeError("do not import")')
        red.validate(self.plan, result)
        for change in (dict(mode="green"), dict(run_id="f" * 32), dict(checked_input="f" * 64),
                       dict(up=False), dict(down=3), dict(checks={}), dict(checks=[])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                red.validate(self.plan, dict(result, **change))
        for change in (dict(target=1), dict(exit_code=3), dict(verdict="FAIL"),
                       dict(cause="environment"), dict(observed=0)):
            copy = deepcopy(result)
            copy["checks"]["TP:B1"].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                red.validate(self.plan, copy)
        self.result.write_text('{"TP:B1":1,"TP:B1":2}')
        with self.assertRaises(ValueError):
            red.read_json(self.result)

    def test_refuse_redirected_results(self):
        try:
            self.result.symlink_to(self.current)
        except OSError:
            self.skipTest("symlinks are unavailable")
        self.launch(ok=False)
        self.assertEqual(self.current.read_text(), "-1")
