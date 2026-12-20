"""Check both the writers and the independent evaluator, including negative controls."""
from copy import deepcopy
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1] / "evals/evidence"
sys.path.insert(0, str(HERE))
import authoring as ev
sys.path.pop(0)


class AuthoringEvalTests(unittest.TestCase):
    def test_paired_edits_probes_and_blind_spots_in_the_oracle(self):
        with ev.project() as pair:
            data, errors = ev.compare(pair)
        self.assertEqual(errors, [])
        self.assertEqual(len(data), 17)
        self.assertEqual(data["T02"]["markdown"]["required"], data["T07"]["markdown"]["required"])
        self.assertNotEqual(data["T02"]["human_key"], data["T07"]["human_key"])
        self.assertNotEqual(data["T02"]["command"]["revisions"], data["T07"]["command"]["revisions"])
        for key in ("stale", "edge"):
            self.assertEqual(data[key]["markdown"]["required"], [ev.AUDIT])
            self.assertEqual(data[key]["command"]["stage"], "command")
        expected = ev.tasks()[0]
        for key, value in (("required", []), ("facts", {}), ("changes", []), ("clauses", [])):
            self.assertFalse(ev.matches(expected, dict(data["T01"]["markdown"], **{key: value})))
        broken = deepcopy(data["T01"]["command"])
        broken["records"][ev.AUDIT]["depends_on"] = []
        self.assertFalse(ev.matches(expected, broken))
        self.assertEqual(ev.lost_bindings(expected, broken), [[ev.AUDIT, "depends_on", "response"]])
        for probe in ev.probes():
            wrong = dict(result="blocked", stage="command", reason="unrelated failure")
            self.assertFalse(ev.probe_ok(probe, "command", wrong))
            self.assertFalse(ev.probe_ok(probe, "command", dict(result="unchanged")))
        self.assertFalse(ev.matches(ev.tasks()[1], data["T07"]["command"]))

    def test_legacy_step_ids_and_bases_are_frozen_separately_from_the_editor(self):
        result = ev.migration()
        self.assertEqual([result[k] for k in ("cases", "retained_steps", "migrated_cases", "migrated_steps",
                                              "second_pass_changes")], [13, 35, 5, 12, 0])

    def test_blind_export_and_separate_scoring_of_retries_scope_and_decision(self):
        with TemporaryDirectory() as temp:
            export = Path(temp) / "blind"
            ev.export(export)
            submissions = {}
            for arm in ev.ARMS:
                jobs = ev.load(export / arm / "tasks.json")
                self.assertEqual(len(jobs), 8)
                self.assertTrue(all(x.keys() == {"id", "goal", "file", "heading", "initial"} for x in jobs))
                answers = submissions[arm] = ev.load(export / arm / "answers.json")
                for task in ev.tasks():
                    answers[task.key][0].update(payload=getattr(task, arm), decision=task.decision,
                                               review=list(task.required))
            submissions["markdown"]["T01"].insert(0, dict(payload="", review=[], decision="stop"))
            submissions["markdown"]["T06"] = []
            submissions["command"]["T07"][0]["decision"] = "allow"
            submissions["command"]["T05"][0]["review"] = []
            with (patch.object(ev, "matches", side_effect=lambda _t, r: r["result"] == "review"),
                  patch.object(ev, "trial", side_effect=lambda p, t, arm, v: dict(
                      result="review" if v else "blocked", records=ev.oracle(t)))):
                scores = ev.score(None, submissions)
            self.assertEqual(scores["markdown"]["counts"],
                             dict(tasks=8, first_pass=6, solved=7, correction_attempts=1, unresolved=1,
                                  rejected_attempts=1, attempts_with_loss=0, false_admits=0, false_stops=0))
            self.assertEqual(scores["command"]["counts"],
                             dict(tasks=8, first_pass=6, solved=6, correction_attempts=0, unresolved=2,
                                  rejected_attempts=0, attempts_with_loss=0, false_admits=1, false_stops=0))
            submissions["markdown"].pop("T08")
            with self.assertRaisesRegex(ValueError, "task IDs"):
                ev.score(None, submissions)
