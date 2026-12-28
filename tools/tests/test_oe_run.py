"""Use real Git, RED/GREEN and marked WSGI contract tests in a factory without a code map."""
from copy import deepcopy
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tools/fixtures/oe-run"
SCRIPTS = ROOT / "skills/masterspec/scripts"
spec = spec_from_file_location("oe_workflow", SCRIPTS / "tests/test_workflow_v4.py")
fixture = module_from_spec(spec)
spec.loader.exec_module(fixture)
from oe_evidence import validate_evidence

SCENARIO = "02-specifications/02-scenarios/scn-label.md"
REQUIRED = {"scn-label": {("fn-label", "OE-INPUT"), ("fn-label", "OE-EVIDENCE")}}
PROBE = """import json, sys
from pathlib import Path
from urllib.parse import urlencode
sys.path.insert(0, str(Path.cwd()))
from label import preview

TARGETS = {"TP:D1"}
def up(run_id): pass
def check(run_id, tp, row):
    env = dict(PATH_INFO="/preview", REQUEST_METHOD="GET", QUERY_STRING=urlencode({"text": "Чай + мёд"}))
    result = preview(env, lambda status, headers: None)
    return {"text": "Чай + мёд", "length": 9}, json.loads(b"".join(result))
def down(run_id): pass
"""


def launch(project, checked):
    process = subprocess.run([sys.executable, "-B", "run_label.py", checked], cwd=project, capture_output=True)
    if process.returncode:
        raise AssertionError(process.stderr.decode(errors="replace"))
    report = json.loads(process.stdout)
    run = report["runs"][0]
    source = (project / "label.py").read_text(encoding="utf-8").splitlines()
    line = next(i for i, text in enumerate(source, 1) if "json.dumps" in text)
    rows = [dict(scenario="scn-label", facet="fn-label/OE-" + facet, step="tc-int-label#" + step,
                 root=".", revision=report["revisions"]["."], location=f"label.py:{line}",
                 run_id=run["id"], test="test_label.Label.test_" + step,
                 result="PASS", environment=run["environment"])
            for facet, step in [("INPUT", "text"), ("EVIDENCE", "length")]]
    return report, rows


def save_evidence(c, report, rows):
    data = json.dumps(report).encode()
    c.write(c.change / "oe-runs.json", data.decode())
    path = c.change / "implementation-verification.md"
    c.write(path, '---\nchecked_input: "' + report["checked_input"] + '"\n---\n'
            + "EVIDENCE: TP:D1, python -B run_label.py, 2 tests passed\nVERDICT: PASS\n"
            + "OE-RUN-SHA256: " + sha256(data).hexdigest() + "\n"
            + "".join("OE-EVIDENCE: " + json.dumps(row) + "\n" for row in rows))
    return path


class LabelEvidence(unittest.TestCase):
    def setUp(self):
        self.c = c = fixture.WorkflowTest()
        self.addCleanup(c.doCleanups)
        c.fixture(open_release=False)
        shutil.copytree(FIXTURE / "openspec/specs", c.specs, dirs_exist_ok=True)
        for path in FIXTURE.glob("*.py"):
            shutil.copyfile(path, c.root / path.name)

    def test_new_through_full_certification_with_untouched_tests(self):
        c = self.c
        path = c.specs / SCENARIO
        target = path.read_text(encoding="utf-8")
        # A previous release replaced literal plus signs with spaces.
        c.write(path, target.replace("без изменения её символов", "с заменой плюса на пробел"))
        code = c.root / "label.py"
        fixed = code.read_text(encoding="utf-8")
        c.write(code, fixed.replace("text = values[0]", 'text = values[0].replace("+", " ")'))
        c.commit("Initial label implementation and marked regression suite")
        fixture.flow.release.start(c.root, "one")
        c.commit("Open label release")
        fixture.flow.release.feature(c.root, "send")
        self.assertFalse((c.specs / "03-codemap").exists())
        c.staged("implementation")
        c.write(c.change / "proposal.md", "# Preserve literal plus signs in label previews\n")
        draft = c.change / "change.md"
        section = "## Последовательность шагов"
        after = target.split(section)[1].split("##")[0].strip()
        c.write(draft, draft.read_text(encoding="utf-8").replace(fixture.TARGET, SCENARIO)
                .replace("function | fn-send", "scenario | scn-label").replace("## Delivery", section)
                .replace("\nSent\n", "\n" + after + "\n"))
        c.write_route("scn-label")
        plan = fixture.plan_for("scn-label", "tc-int-label#text, tc-int-label#length")
        c.write(c.change / "test-plan.md", plan.replace("Передать сообщение", "Предпросмотр «Чай + мёд»")
                .replace("Получено подтверждение доставки", "Текст «Чай + мёд» и длина 9"))
        c.cli("record", "test-plan")
        c.cli("begin", "review")
        c.write_review()
        c.cli("record", "review")
        c.cli("record", "approve", "--basis", "Warehouse confirmed the label")
        c.write(c.change / "design.md", "Decode the query exactly once in label.py.")
        c.cli("record", "design")
        tasks = "## 1. Plan\n- [ ] Preserve the label TP:D1\n"
        c.write(c.change / "tasks.md", tasks)
        c.cli("record", "tasks")
        c.integrate()
        c.cli("gate", "sync")
        before = fixture.flow.file_hash(path)
        c.write(path, target)
        c.write(c.change / "apply-report.md", "Published scenario\ncertification: pending")
        c.write(c.change / "apply-transaction.json", json.dumps(dict(baseline_sha=c.baseline, targets=[
            dict(path=SCENARIO, before_sha256=before, after_sha256=fixture.flow.file_hash(path))])))
        c.cli("record", "sync")
        c.commit("Publish corrected scenario")
        folder = c.change / "red"
        c.write(folder / "probe.py", PROBE)
        c.cli("begin", "red-tests")
        process = subprocess.run([sys.executable, "-B", folder / "run.py"], cwd=c.root, capture_output=True)
        self.assertEqual(process.returncode, 0, process.stderr)
        c.cli("record", "red-tests")
        c.commit("Record failing label example")
        c.cli("gate", "apply")
        c.write(code, fixed)
        c.write(c.change / "tasks.md", tasks.replace("[ ]", "[x]"))
        c.commit("Preserve plus signs")
        c.cli("green-tests")
        checked = c.cli("begin", "verify")["report_inputs"]["verify"]
        report, rows = launch(c.root, checked)
        c.write_verification(checked, "PASS", "An unsupported claim is not sufficient")
        self.assertIn("fn-label/OE-INPUT", c.cli("record", "verify", ok=False)["error"])
        self.assertIn("fn-label/OE-INPUT", c.cli("gate", "certify", ok=False)["error"])
        save_evidence(c, report, rows)
        self.assertEqual(c.cli("record", "verify")["next"], "certify")
        c.commit("Keep test run and evidence on top of the measured revision")
        self.assertEqual(c.certified()["next"], "release-complete")
        c.write(c.change / "oe-runs.json", "{}")
        self.assertEqual(c.cli("status")["checks"]["verify"], "stale")

    def test_run_revision_must_match_each_claim_even_when_code_is_unchanged(self):
        c = self.c
        measured = c.commit("Working implementation")
        report, rows = launch(c.root, "a" * 64)
        self.assertEqual(report["revisions"]["."], measured)
        c.write(c.change / "review.md", "Reviewed implementation")
        later = c.commit("Review only")
        self.assertNotEqual(later, measured)

        def verify(claims):
            path = save_evidence(c, report, claims)
            return validate_evidence(c.specs, REQUIRED, c.root, ["."], path)

        # Both revisions can resolve every product line. Only the original
        # revision is the one the runner actually recorded.
        self.assertEqual(verify(rows), [])
        errors = verify([dict(rows[0], revision=later), rows[1]])
        self.assertTrue(any("fn-label/OE-INPUT" in error and "revision differs" in error for error in errors), errors)
        self.assertFalse(any("fn-label/OE-EVIDENCE" in error for error in errors), errors)

    def test_corruption_and_manual_observation(self):
        c = self.c
        c.commit("Working implementation")
        report, rows = launch(c.root, "a" * 64)

        def verify(events, claims):
            path = save_evidence(c, events, claims)
            return "\n".join(validate_evidence(c.specs, REQUIRED, c.root, ["."], path))

        self.assertEqual(verify(report, rows), "")
        for field, value in [("step", "tc-int-label#length"), ("environment", "other"),
                             ("test", rows[1]["test"]), ("location", "label.py:10000"),
                             ("location", "openspec/specs/" + SCENARIO + ":1"), ("revision", "0" * 40)]:
            with self.subTest(field=field):
                result = verify(report, [dict(rows[0], **{field: value}), rows[1]])
                self.assertIn("fn-label/OE-INPUT", result)
                self.assertNotIn("fn-label/OE-EVIDENCE", result)
        broken = deepcopy(report)
        broken["runs"][0]["tests"][rows[0]["test"]]["result"] = "SKIP"
        self.assertIn("not PASS", verify(broken, rows))
        manual = dict(rows[0], manual=dict(reviewer="Иван", input="Чай + мёд", expected="Чай + мёд", observed="PASS"))
        del manual["test"], manual["run_id"]
        self.assertIn("manual observed", verify(report, [manual, rows[1]]))
        manual["manual"]["observed"] = "Чай + мёд"
        self.assertEqual(verify(report, [manual, rows[1]]), "")
        # A manual verification needs no fabricated run, marker or test ID.
        second = dict(rows[1], manual=dict(reviewer="Иван", input="Чай + мёд", expected="9", observed="9"))
        del second["test"], second["run_id"]
        for observed, valid in (("9 символов", True), ("8,5 символов", True), ("10 символов", False),
                                ("9 байт", False), ("≤ 9 символов", False)):
            threshold = dict(second, manual=dict(second["manual"], expected="≤ 9 символов", observed=observed))
            result = verify(report, [manual, threshold])
            self.assertEqual(result == "", valid, result)
        report_path = save_evidence(c, report, [manual, second])
        (c.change / "oe-runs.json").unlink()
        c.write(report_path, "\n".join(line for line in report_path.read_text(encoding="utf-8").splitlines()
                                       if not line.startswith("OE-RUN-SHA256:")))
        self.assertEqual(validate_evidence(c.specs, REQUIRED, c.root, ["."], report_path), [])
        self.assertEqual(validate_evidence(c.specs, {}, None, None, None), [])
        test = c.root / "test_label.py"
        c.write(test, test.read_text(encoding="utf-8").replace("# mspx:tc tc-int-label#text", ""))
        c.commit("Remove the last link for OE-INPUT")
        new_run, new_rows = launch(c.root, "b" * 64)
        errors = verify(new_run, new_rows)
        self.assertIn("fn-label/OE-INPUT", errors)
        self.assertNotIn("fn-label/OE-EVIDENCE", errors)


if __name__ == "__main__":
    unittest.main()
