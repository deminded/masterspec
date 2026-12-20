"""Coordinator for three paired repeats. Export contains no solutions or cross-arm reports."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import authoring as ev


REPEATS = 3


def schedule():
    """Separate repeats and keep the two versions of a task eight sessions apart."""
    tasks = list(enumerate(ev.tasks()))
    for repeat in range(REPEATS):
        offset = 3 * repeat % len(tasks)
        ordered = tasks[offset:] + tasks[:offset]
        for half in range(2):
            for i, (index, task) in enumerate(ordered):
                arm = ev.ARMS[(repeat + half + index) % 2]
                yield repeat + 1, half * len(tasks) + i + 1, arm, task.key


def packet(root, repeat, number):
    return root / f"round-{repeat:02d}" / f"session-{number:02d}"


def export(root):
    root.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory() as tmp:
        templates = Path(tmp) / "templates"
        ev.export(templates)
        for repeat, number, arm, key in schedule():
            folder = packet(root, repeat, number)
            folder.mkdir(parents=True)
            template = templates / arm
            for name in ("README.md", "documents.json"):
                (folder / name).write_bytes((template / name).read_bytes())
            job, = (t for t in ev.load(template / "tasks.json") if t["id"] == key)
            ev.save(folder / "tasks.json", [job])
            ev.save(folder / "answers.json", {key: ev.load(template / "answers.json")[key]})


def collect(root):
    """Reject changed stimuli and missing packets. An explicit empty array means no attempt."""
    rounds = {i: {arm: {} for arm in ev.ARMS} for i in range(1, REPEATS + 1)}
    with TemporaryDirectory() as tmp:
        reference = Path(tmp) / "blank"
        export(reference)
        for repeat, number, arm, key in schedule():
            folder = packet(root, repeat, number)
            blank = packet(reference, repeat, number)
            for name in ("README.md", "documents.json", "tasks.json"):
                file = folder / name
                ev.require(file.read_text(encoding="utf-8-sig") == (blank / name).read_text(encoding="utf-8"),
                           f"Study input changed: {file}")
            answers = ev.load(folder / "answers.json")
            ev.require(isinstance(answers, dict) and answers.keys() == {key}
                       and isinstance(answers[key], list) and answers != ev.load(blank / "answers.json"),
                       f"Expected completed attempts or an explicit [] for {key}: {folder}")
            rounds[repeat][arm][key] = answers[key]
    return rounds


def summarize(reports):
    counts = {arm: Counter() for arm in ev.ARMS}
    paired = {when: Counter(both=0, markdown_only=0, command_only=0, neither=0) for when in ("first", "last")}
    for report in reports.values():
        for arm in ev.ARMS:
            counts[arm].update(report[arm]["counts"])
            counts[arm]["no_attempt"] += sum(not trials for trials in report[arm]["details"].values())
        for task in ev.tasks():
            for when, position in (("first", 0), ("last", -1)):
                passed = []
                for arm in ev.ARMS:
                    trials = report[arm]["details"][task.key]
                    if trials and trials[position]["correct"]:
                        passed.append(arm)
                outcome = "both" if len(passed) == 2 else passed[0] + "_only" if passed else "neither"
                paired[when][outcome] += 1
    return dict(repeats=len(reports), counts=counts, paired=paired)


def evaluate(root):
    rounds = collect(root)
    reports = {}
    for repeat, submissions in rounds.items():
        with ev.project() as pair:
            reports[repeat] = ev.score(pair, submissions)
    return dict(mode="recorded_attempts", summary=summarize(reports), rounds=reports)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--export", type=Path)
    mode.add_argument("--score", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.export:
        export(args.export)
        print(f"{sum(1 for _ in schedule())} sessions in {args.export}")
        return
    report = evaluate(args.score)
    if args.report:
        ev.save(args.report, report)
    print(json.dumps(report["summary"], indent=2))


if __name__ == "__main__":
    main()
