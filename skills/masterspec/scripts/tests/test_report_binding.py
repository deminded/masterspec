"""A report can certify only the inputs that its author checked."""

from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch


spec = spec_from_file_location("binding_fixture", Path(__file__).with_name("test_workflow_v4.py"))
fixtures = module_from_spec(spec)
spec.loader.exec_module(fixtures)
flow = fixtures.flow


class ReportBindingTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.WorkflowTest()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()

    def test_review_excludes_auxiliary_markdown_but_rejects_it_as_a_target(self):
        c = self.case
        c.staged()
        auxiliary = Path(fixtures.TARGET).with_name("tasks.md")
        c.write(c.specs / auxiliary, "# Local planning notes\n")
        projection = [sys.executable, fixtures.SCRIPT.with_name("change_projection.py"), c.change]
        result = json.loads(subprocess.check_output(projection, encoding="utf-8"))
        for tree in ("baseline", "after"):
            self.assertFalse((Path(result[tree]) / auxiliary).exists())
        c.write_route()
        c.start_review()
        c.write_review()
        self.assertEqual(c.cli("record", "review")["next"], "approval")

        draft = c.change / "change.md"
        c.write(draft, draft.read_text(encoding="utf-8").replace(fixtures.TARGET, auxiliary.as_posix()))
        c.start_review()
        c.write_review()
        self.assertIn("implementation target is forbidden", c.cli("record", "review", ok=False)["error"])
        self.assertEqual(c.cli("status")["checks"]["review"], "in-progress")

    def test_review_pass_replays_current_delta_and_fail_can_report_a_broken_projection(self):
        c = self.case
        c.staged()
        change = c.change / "change.md"
        draft = change.read_text(encoding="utf-8")
        target = c.specs / fixtures.TARGET
        baseline = target.read_bytes()
        subprocess.run([sys.executable, fixtures.SCRIPT.with_name("change_projection.py"), c.change,
                        "--run", "earlier-review"], check=True, capture_output=True)

        kind = "**Тип правки**: replace-section"
        conflicts = "**Тип правки**: modify-bullet\nДО:\n```\nUnknown original value\n```"
        for replacement, reason in (("", "Тип правки"), (conflicts, "BEFORE must match exactly once")):
            with self.subTest(reason=reason):
                c.write(change, draft.replace(kind, replacement))
                attempt = c.start_review()["report_inputs"]
                c.write_review()
                self.assertIn(reason, c.cli("record", "review", "--verdict", "pass", ok=False)["error"])
                status = c.cli("status")
                self.assertEqual(status["checks"]["review"], "in-progress")
                self.assertEqual(status["report_inputs"], attempt)
                c.cli("record", "approve", "--basis", "invalid diff", ok=False)

        c.write_review("no")
        self.assertEqual(c.cli("record", "review", "--verdict", "fail")["status"], "Заблокировано")
        c.write(change, draft)
        c.write_route()
        c.start_review()
        c.write_review()
        self.assertEqual(c.cli("record", "review", "--verdict", "pass")["next"], "approval")
        self.assertEqual([p.name for p in (c.change / ".work").iterdir()], ["earlier-review"])
        self.assertEqual(target.read_bytes(), baseline)

    def test_review_after_changed_delta_needs_report_for_new_input(self):
        c = self.case
        c.staged()
        c.write_route()
        first = c.start_review()["report_inputs"]["review"]
        c.write_review()
        passed = c.cli("record", "review")
        self.assertEqual(passed["review"]["last_completed"]["checked_input"], first)
        report = c.change / "verify-report.md"
        original_report = report.read_bytes()
        change = c.change / "change.md"
        c.write(change, change.read_text(encoding="utf-8").replace("\nSent\n", "\nSent after receipt\n"))
        second = c.start_review()["report_inputs"]["review"]
        self.assertNotEqual(first, second)
        self.assertIn("checked_input", c.cli("record", "review", ok=False)["error"])
        self.assertEqual(report.read_bytes(), original_report)
        self.assertEqual(c.cli("status")["report_inputs"], {"review": second})
        c.write_review("no")
        failed = c.cli("record", "review", "--verdict", "fail")
        self.assertEqual(failed["review"]["last_completed"]["checked_input"], second)
        self.assertEqual(failed["checks"]["review"], "fail")
        self.assertEqual(failed["report_inputs"], {})

    def test_verify_after_changed_code_rejects_old_input_for_all_verdicts(self):
        c = self.case
        c.staged()
        c.planned()
        c.integrate()
        c.publish()
        source = c.root / "service.py"
        c.write(source, "def run(): return 1\n")
        c.commit("First service implementation")
        first = c.cli("begin", "verify")["report_inputs"]["verify"]
        report = c.change / "implementation-verification.md"
        original = f'---\nchecked_input: "{first}"\n---\nVERDICT: PASS\nEVIDENCE: run returned 1.\n' + fixtures.RESULTS
        c.write(report, original)
        self.assertEqual(c.cli("record", "verify")["next"], "certify")
        c.write(source, "def run(): return 2\n")
        c.commit("Change the observable result")
        self.assertEqual(c.cli("status")["checks"]["verify"], "stale")
        second = c.cli("begin", "verify")["report_inputs"]["verify"]
        self.assertNotEqual(first, second)
        for verdict, label in (("pass", "PASS"), ("fail", "FAIL"), ("na", "N/A")):
            with self.subTest(verdict=verdict):
                c.write(report, original.replace("VERDICT: PASS", "VERDICT: " + label))
                self.assertIn("checked_input", c.cli("record", "verify", "--verdict", verdict, ok=False)["error"])
        self.assertEqual(c.cli("status")["report_inputs"], {"verify": second})
        c.write(report, original.replace(first, second).replace("returned 1", "returned 2"))
        self.assertEqual(c.cli("record", "verify")["next"], "certify")
        stamp = json.loads((c.change / ".mspx-state.json").read_bytes())["verify"]
        self.assertEqual((stamp["checked_input"], stamp["report_sha256"]), (second, flow.file_hash(report)))

    def test_open_legacy_review_requires_begin_with_current_fingerprint_format(self):
        c = self.case
        c.staged()
        c.start_review()
        c.write_review()
        state_file = c.change / ".mspx-state.json"
        journal = json.loads(state_file.read_bytes())
        del journal["review_format"]
        del journal["test-plan"]
        (c.change / "test-plan.md").unlink()
        flow.write_json(state_file, journal)
        legacy = flow.Workflow(c.root, c.change.name)
        legacy.load()
        legacy.inputs()
        journal["review_ticket"] = legacy.review_input
        flow.write_json(state_file, journal)
        self.assertIn("Reopen the legacy review", c.cli("record", "review", ok=False)["error"])
        c.write_route()
        c.start_review()
        c.write_review()
        self.assertEqual(c.cli("record", "review")["next"], "approval")

    def completed_unbound_verification(self, *, legacy):
        c = self.case
        c.staged()
        if legacy:
            c.legacy_planned(review_format=2)
        else:
            c.planned()
        c.integrate()
        c.publish()
        c.verified()
        report = c.change / "implementation-verification.md"
        c.write(report, "EVIDENCE: Documentation repository\nVERDICT: N/A\n")
        state_file = c.change / ".mspx-state.json"
        journal = json.loads(state_file.read_bytes())
        stamp = journal["verify"]
        checked_input = stamp.pop("checked_input")
        del stamp["report_sha256"]
        stamp["inputs"] = flow.key(checked_input, flow.file_hash(report))
        flow.write_json(state_file, journal)
        return c.cli("status")

    def test_completed_legacy_verify_is_readable_and_new_attempt_requires_bound_report(self):
        c = self.case
        state = self.completed_unbound_verification(legacy=True)
        self.assertEqual(state["checks"]["test_plan"], "legacy")
        self.assertEqual(state["checks"]["verify"], "na")
        self.assertEqual(state["next"], "certify")
        c.cli("begin", "verify")
        error = c.cli("record", "verify", "--verdict", "na", ok=False)["error"]
        self.assertIn("frontmatter with checked_input", error)
        self.assertEqual(c.verified()["next"], "certify")

    def test_unbound_legacy_report_cannot_certify_a_change_with_a_test_plan(self):
        state = self.completed_unbound_verification(legacy=False)
        self.assertEqual(state["checks"]["test_plan"], "pass")
        self.assertEqual(state["checks"]["verify"], "stale")
        self.assertEqual(state["next"], "verify")
        self.case.cli("gate", "certify", ok=False)
        self.assertEqual(self.case.verified()["next"], "certify")

    def test_review_inputs_are_still_current_after_the_report_validator_runs(self):
        c = self.case
        c.staged()
        c.write_route()
        c.start_review()
        c.write_review()
        validate = flow.Workflow.validate

        def validate_and_change_input(workflow, script, args):
            output = validate(workflow, script, args)
            if script == "check-verify-report.py":
                c.write(c.change / "proposal.md", "Change of intent during validation")
            return output

        with patch.object(flow.Workflow, "validate", validate_and_change_input):
            self.assertIn("Inputs changed during review", c.cli("record", "review", ok=False)["error"])
        self.assertEqual(c.cli("status")["review"]["attempt"]["state"], "stale")

    def test_review_cannot_stamp_a_temporarily_substituted_diff(self):
        c = self.case
        c.staged()
        change = c.change / "change.md"
        applicable = change.read_text(encoding="utf-8")
        invalid = applicable.replace("**Тип правки**: replace-section", "")
        c.write(change, invalid)
        c.start_review()
        c.write_review()
        plan = flow.checked_review_plan

        def project_other_diff(*args, **kwargs):
            c.write(change, applicable)
            try:
                return plan(*args, **kwargs)
            finally:
                c.write(change, invalid)

        with patch.object(flow, "checked_review_plan", side_effect=project_other_diff):
            self.assertIn("Inputs changed during review", c.cli("record", "review", ok=False)["error"])
        self.assertEqual(c.cli("status")["checks"]["review"], "in-progress")

    def test_review_cannot_stamp_bytes_different_from_the_validated_report(self):
        c = self.case
        c.staged()
        c.write_route()
        c.start_review()
        c.write_review()
        report = c.change / "verify-report.md"
        original = report.read_bytes()
        validate = flow.Workflow.validate

        def validate_other_report(workflow, script, args):
            if script != "check-verify-report.py":
                return validate(workflow, script, args)
            report.write_bytes(original + b"\nSecond revision of the evidence\n")
            try:
                return validate(workflow, script, args)
            finally:
                report.write_bytes(original)

        with patch.object(flow.Workflow, "validate", validate_other_report):
            self.assertIn("Review report changed during validation", c.cli("record", "review", ok=False)["error"])
        self.assertEqual(c.cli("status")["checks"]["review"], "in-progress")
        self.assertEqual(c.cli("record", "review")["next"], "approval")

    def test_report_binding_is_a_unique_literal_in_the_leading_header(self):
        fingerprint = "ab" * 32
        valid = f'checked_input: "{fingerprint}"'
        for header in ("scope: change", valid + "\n" + valid, valid + "\n\"checked_input\": old",
                       "checked_input: [" + fingerprint + "]",
                       f"elsewhere: &ref {fingerprint}\nchecked_input: *ref",
                       f'example: |\n  checked_input: "{fingerprint}"'):
            with self.subTest(header=header):
                document = f"---\n{header}\n---\n{valid}\nVERDICT: PASS".encode()
                with self.assertRaisesRegex(flow.Blocked, "checked_input"):
                    flow.bound_report_body(document, "verify", fingerprint)
        document = f"\ufeff---\r\n{valid}\r\n---\r\nVERDICT: PASS\r\n".encode()
        self.assertEqual(flow.bound_report_body(document, "verify", fingerprint), "VERDICT: PASS\r\n")


if __name__ == "__main__":
    unittest.main()
