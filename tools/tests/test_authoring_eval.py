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
import blind_study as study
sys.path.pop(0)


class AuthoringEvalTests(unittest.TestCase):
    def test_isolated_packets_are_balanced_and_cannot_hide_a_changed_prompt(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "study"
            study.export(root)
            scheduled = list(study.schedule())
            self.assertEqual(len(scheduled), 48)
            with self.assertRaisesRegex(ValueError, "completed attempts"):
                study.collect(root)
            for r in range(1, 4):
                group = [(arm, key) for n, _, arm, key in scheduled if n == r]
                self.assertEqual(sum(a == "command" for a, _ in group[:8]), 4)
                self.assertEqual([k for _, k in group[:8]], [k for _, k in group[8:]])
                self.assertEqual(set(group), {(arm, t.key) for arm in ev.ARMS for t in ev.tasks()})
            for r, number, arm, key in scheduled:
                folder = study.packet(root, r, number)
                self.assertEqual({p.name for p in folder.iterdir()},
                                 {"README.md", "documents.json", "tasks.json", "answers.json"})
                self.assertEqual([t["id"] for t in ev.load(folder / "tasks.json")], [key])
                ev.save(folder / "answers.json", {key: []})
            self.assertEqual(len(study.collect(root)), 3)
            ev.save(study.packet(root, 2, 2) / "tasks.json", [])
            with self.assertRaisesRegex(ValueError, "Study input changed"):
                study.collect(root)

    def test_repeated_score_counts_pairs_retries_and_absent_attempts(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "study"
            study.export(root)
            for r, number, arm, key in study.schedule():
                answers = []
                if key == "T01" and (r, arm) != (2, "markdown"):
                    task = ev.tasks()[0]
                    answer = dict(payload=getattr(task, arm), decision="allow", review=list(task.required))
                    if (r, arm) == (1, "command"):
                        answers.append(dict(answer, payload=dict(task.command, deadline_s=0)))
                    answers.append(answer)
                ev.save(study.packet(root, r, number) / "answers.json", {key: answers})
            report = study.evaluate(root)["summary"]
        self.assertEqual(report["paired"]["first"], dict(both=1, command_only=1, markdown_only=1, neither=21))
        self.assertEqual(report["paired"]["last"], dict(both=2, command_only=1, markdown_only=0, neither=21))
        self.assertEqual(report["counts"]["command"]["correction_attempts"], 1)
        self.assertEqual(report["counts"]["command"]["no_attempt"], 21)
        self.assertEqual(report["counts"]["markdown"]["no_attempt"], 22)
        self.assertEqual(report["counts"]["markdown"]["tasks"], 24)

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
        for fault in ("data", "revisions", "review_required", "dependency", "before", "changes"):
            with self.subTest(fault=fault):
                corrupt = deepcopy(data["T01"])
                for arm in ev.ARMS:
                    record = corrupt[arm]
                    audit = record["observations"][ev.AUDIT]
                    if fault == "data":
                        for pair in record["observations"].values():
                            pair["after"]["data"] = "wrong input"
                    elif fault == "dependency":
                        audit["after"]["depends_on"] = {}
                    elif fault == "before":
                        audit["before"]["sources"][ev.LIMIT] = {"deadline_s": 8}
                    elif fault == "changes":
                        audit["changes"] = ["data"]
                    else:
                        record[fault] = "wrong"
                self.assertEqual(corrupt["markdown"], corrupt["command"])
                self.assertFalse(any(ev.matches(expected, corrupt[arm]) for arm in ev.ARMS))
        for probe in ev.probes():
            command = data[probe.key]["command"]
            for field in ("field", "code", "stage", "reason"):
                with self.subTest(probe=probe.key, field=field):
                    self.assertFalse(ev.probe_ok(probe, "command", dict(command, **{field: "wrong"})))
            if probe.key in ("edge", "stale"):
                reason = "missing file response.md" if probe.key == "edge" else "unrelated policy changed"
                self.assertFalse(ev.probe_ok(probe, "command", dict(command, reason=reason)))
                self.assertFalse(ev.probe_ok(probe, "markdown", dict(command, stage="coverage", reason=reason)))
                self.assertFalse(ev.probe_ok(probe, "markdown", dict(data[probe.key]["markdown"], revisions={})))

    def test_recorded_attempts_reach_both_real_writers_and_the_independent_key(self):
        answers = {arm: {t.key: [] for t in ev.tasks()} for arm in ev.ARMS}
        for arm in ev.ARMS:
            for key in ("T01", "T07"):
                task = next(t for t in ev.tasks() if t.key == key)
                # Supply an incorrect human verdict on a structurally correct edit.
                answers[arm][key] = [dict(payload=getattr(task, arm), decision="allow", review=list(task.required))]
        with ev.project() as pair:
            report = ev.score(pair, answers)
        for result in report.values():
            self.assertEqual(result["counts"]["first_pass"], 1)
            self.assertEqual(result["counts"]["false_admits"], 1)
            self.assertTrue(result["details"]["T01"][0]["correct"])
            self.assertTrue(result["details"]["T07"][0]["edit"])
            self.assertFalse(result["details"]["T07"][0]["decision"])

    def test_legacy_step_ids_and_bases_are_frozen_separately_from_the_editor(self):
        result = ev.migration()
        self.assertEqual([result[k] for k in ("cases", "retained_steps", "migrated_cases", "migrated_steps",
                                              "second_pass_changes")], [13, 35, 5, 12, 0])
        self.assertEqual(result["deadline_scope"], {"converted": 1, "review": 5})

    def test_migration_key_detects_inversion_or_edit_inside_a_candidate(self):
        original = ev.inventory
        path = "01-requirements/08-test-cases/tc-acc-checksum.md"
        for old, new in (("контрольные суммы равны.", "контрольные суммы различаются."),
                         ("Сравните результаты", "Удалите результаты"), ("1, 2, 3", "3, 2, 1"),
                         ("## Шаг equal", "## Шаг other"), ("criticality: low", "criticality: high")):
            def corrupt(*args, **kwargs):
                rows, updates = original(*args, **kwargs)
                if path in updates:
                    self.assertIn(old.encode(), updates[path])
                    updates[path] = updates[path].replace(old.encode(), new.encode())
                return rows, updates

            with (self.subTest(old=old), patch.object(ev, "inventory", side_effect=corrupt),
                  self.assertRaisesRegex(ValueError, "tc-acc-checksum.md: migrated text")):
                ev.migration()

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
