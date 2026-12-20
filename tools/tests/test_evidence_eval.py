"""The offline exercise must not confuse machine gates and independent decisions."""
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = spec_from_file_location("evidence_eval", Path(__file__).resolve().parents[1] / "evals/evidence/run.py")
ev = module_from_spec(spec)
spec.loader.exec_module(ev)
matrix_spec = spec_from_file_location("markup_eval", Path(__file__).resolve().parents[1] / "evals/evidence/markup.py")
markup = module_from_spec(matrix_spec)
matrix_spec.loader.exec_module(markup)


class EvidenceEvalTest(unittest.TestCase):
    def test_last_obligation_replay_reaches_the_real_review_gate_without_the_old_git_objects(self):
        root = Path(__file__).resolve().parents[2]

        def load(name, path):
            spec = spec_from_file_location(name, root / path)
            module = module_from_spec(spec)
            spec.loader.exec_module(module)
            return module

        replay = load("evidence_replay", "tools/evals/evidence/replay.py")
        suite = load("plan_fixture", "skills/masterspec/scripts/tests/test_change_test_plan.py")
        # The historical driver expects a successful review on 9b9c77b.
        # With today's kernel that very request must fail at the NFR gate,
        # before a receipt can be created or read.
        with patch.object(replay, "check_status") as receipt:
            with self.assertRaisesRegex(AssertionError, "nfr-queue#NFR-PERF-01: lost the last test step"):
                replay.replay(suite, None, "last-obligation")
            receipt.assert_not_called()

    def test_formatting_preserves_expected_obligations_or_stops_for_the_expected_reason(self):
        result = markup.run()
        self.assertEqual(result["errors"][:5], [])
        self.assertGreaterEqual(len(result["results"]), 1119)
        families = {row["test"].split("/")[0] for row in result["results"]}
        self.assertTrue({"metadata", "ordinal", "header", "ordinal-norm", "joined", "measurement", "cell", "item"}
                        <= families)
        self.assertEqual(set(result["counts"]), {"preserved", "refused"})

    def test_markup_evaluation_detects_disabled_production_checks_and_unrelated_errors(self):
        with patch.object(markup.norms, "clause_changes", return_value={}), \
                patch.object(markup.case_index, "check_continuity", return_value=[]), \
                patch("evidence_markdown.result_column", return_value=True), \
                patch.object(markup.plan, "check_results", return_value=None):
            result = markup.run()
        missed = {r["test"].split("/")[0] for r in result["errors"] if r["status"] == "unsafe_green"}
        self.assertTrue({"norm", "basis", "measurement", "verdict", "metadata", "ordinal"} <= missed, result["counts"])
        records = []
        with patch.object(markup.plan, "check_results", side_effect=ValueError("irrelevant")):
            markup.profile(lambda name, status, detail=None: records.append(status))
        self.assertIn("wrong_refusal", records)
        self.assertIn("unexpected_refusal", records)

    def test_controlled_edits_exercise_both_formats_and_protect_legacy_addresses(self):
        report = ev.run()
        self.assertEqual(report["summary"]["errors"], [])
        self.assertEqual(report["summary"]["machine"], {"unchanged": 8, "blocked": 8, "needs_review": 8})
        self.assertEqual(report["summary"]["legacy"], {"cases": 13, "steps": 35})
        for row in report["edits"]:
            self.assertTrue(row["package_review"])
            with self.subTest(case=row["id"]):
                if row["oracle"]["operation"] in ("good", "bad"):
                    self.assertEqual(row["machine"], "needs_review")
                    self.assertEqual(row["reference_changes"], 0)
                    self.assertEqual(row["invalidated"], ["audit", "response"])
                if row["oracle"]["operation"] == "TIME":
                    self.assertEqual(row["deadline_s"], [5, 8])
                    self.assertEqual(row["sixth_second"], ["FAIL", "PASS"])
                if row["oracle"]["operation"] == "DROP":
                    self.assertEqual(row["errors"], [ev.QUEUE + ": lost the last test step"])

    def test_drop_probe_fails_when_the_production_continuity_gate_no_longer_blocks(self):
        bases, edits = ev.corpus()
        edit = next(e for e in edits if e["replace"] == "tc-int-drain.md")
        base = bases[edit["base"]]
        harmless = dict(edit, content=base["documents"][edit["replace"]].replace("100 событий", "101 событие"))
        self.assertEqual(ev.analyze(base, harmless)["errors"], [])
        with patch("case_index.check_continuity", return_value=[]) as gate:
            summary = ev.run()["summary"]
        self.assertTrue(gate.called)
        self.assertEqual(len([s for s in summary["errors"] if "DROP" in s]), 4)

    def test_blind_export_reads_only_the_prompt_and_input(self):
        original = ev.read

        def without_key(path):
            self.assertIn(path.name, ("bases.json", "edits.json"))
            return original(path)

        with tempfile.TemporaryDirectory() as tmp, patch.object(ev, "read", without_key):
            out = Path(tmp) / "blind"
            ev.blind(out)
            self.assertEqual({p.name for p in out.iterdir()},
                             {"bases.json", "edits.json", "instructions.txt", "answers.json"})
            answers = original(out / "answers.json")
            self.assertTrue(all(not row["decision"] for row in answers["answers"].values()))
            with self.assertRaises(FileExistsError):
                ev.blind(out)

    def test_grading_reports_false_permits_false_stops_and_incomplete_explanations_separately(self):
        bases, edits = ev.corpus()
        key = ev.key_for(edits)
        answers = {}
        for name, row in key.items():
            operation = row["operation"]
            _, invalidated, changed = ev.ORACLE[operation]
            answers[name] = dict(decision=row["semantic_decision"], reason="Synthetic grading self-test",
                                 invalidated=invalidated, changed_bindings=changed,
                                 sixth_second=["FAIL", "PASS"] if operation == "TIME" else None)
        data = dict(review_seconds=30, decision_seconds=45, answers=answers)
        self.assertEqual(ev.score(data)["decisions_correct"], 24)
        select = {row["operation"]: name for name, row in key.items()}
        answers[select["bad"]]["decision"] = "ДОПУСТИТЬ"
        answers[select["MOVE"]]["decision"] = "СТОП"
        answers[select["TIME"]]["sixth_second"] = ["PASS", "PASS"]
        result = ev.score(data)
        self.assertEqual(result["false_admits"], [select["bad"]])
        self.assertEqual(result["false_stops"], [select["MOVE"]])
        self.assertEqual(result["analysis_misses"], [select["TIME"]])
        answers[select["MOVE"]]["decision"] = "УТОЧНИТЬ"
        self.assertEqual(ev.score(data)["incomplete"], [select["MOVE"]])
        self.assertFalse(ev.score(data)["false_stops"])
        with self.assertRaises(ValueError):
            ev.score({**data, "decision_seconds": 1})
        answers.pop(select["MOVE"])
        with self.assertRaises(ValueError):
            ev.score(data)
        with self.assertRaises(ValueError):
            json.loads('{"K73": 1, "K73": 2}', object_pairs_hook=ev.unique)

    def test_unrecognized_json_control_is_not_a_legacy_fallback(self):
        text = ev.corpus()[0]["p2"]["documents"]["nfr-demo.md"]
        for invalid in (text.replace("5", "true"), text.replace("5", '5, "deadline_s": 8'),
                        text.replace("deadline_s", "deadline"), text.replace("```mspx", "> ```mspx"),
                        text.replace("```mspx", "```wrong"), text + "```\n```\n", text.rstrip()[:-3]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                ev.json_control(invalid, "nfr-demo")
