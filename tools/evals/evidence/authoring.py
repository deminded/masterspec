"""Compare hand-authored AFTER bodies and typed commands through the same change workflow."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
import json
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SCRIPTS = ROOT / "skills/masterspec/scripts"
sys.path[:0] = [str(HERE), str(SCRIPTS), str(SCRIPTS / "tests")]
from authoring_tasks import (
    ACC, ARMS, AUDIT, BASE, FAULT, KINDS, LIMIT, READY, REFUSAL, REVIEW, STEP, TITLES, Probe, oracle, probes, tasks,
)
from authoring_key import expected_coverage
import evidence_edit as editor
import test_change_test_plan as suite
from case_index import read_snapshot
from change_projection import checked_review_plan, require
from evidence_commands import Problem, decode, parse_request, unique
from evidence_migration import inventory
import workflow


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


@contextmanager
def project():
    """Temporary feature package. Both arms start at exactly the same section, including all siblings."""
    sample = suite.PlanWorkflowTests()
    sample.c = c = suite.fixtures.WorkflowTest()
    try:
        sample.prepare_observations()
        c.staged()
        original = (c.change / "change.md").read_text(encoding="utf-8")
        templates = {}
        for section, body in BASE.items():
            slug = section.partition("#")[0]
            path, = c.specs.rglob(slug + ".md")
            require("\n" + TITLES[section] + "\n\n" + body + "\n" in path.read_text(encoding="utf-8"),
                    f"Source sample changed. Review the independent key for {section}")
            templates[section] = (original.replace(suite.fixtures.TARGET, path.relative_to(c.specs).as_posix())
                                  .replace("function | fn-send", KINDS[section] + " | " + slug)
                                  .replace("## Delivery", TITLES[section]))
        yield c, templates
    finally:
        c.doCleanups()


def preflight(c, task, baseline):
    """Supply the route and plan, outside the agent exercise. Never simulate a human PASS."""
    route = c.write_route(task.section.partition("#")[0])
    plan = c.change / "test-plan.md"
    try:
        basis = [ACC] if task.section == ACC else [STEP, FAULT]
        if task.section == LIMIT:
            basis.insert(0, LIMIT)
            c.write(route, route.read_text(encoding="utf-8") +
                    f"\n## Покрытие норм\n| {LIMIT} | {STEP} | Отказ и аудит. | {FAULT} |\n")
        c.write(plan, suite.fixtures.PLAN.replace("fn-send", ", ".join(basis)))
        flow = workflow.Workflow(c.root, "send")
        flow.load(preparing_plan=True)
        try:
            flow.inputs()
            report = flow.coverage(include_test_plan=True)
            failures = report["errors"]
        except ValueError as exc:
            report, failures = {}, [str(exc)]
        if baseline:
            # Optional cross-check on an unmodified #52 checkout, in a fresh interpreter.
            proc = subprocess.run([sys.executable, "-B", baseline / "skills/masterspec/scripts/workflow.py",
                                   "--root", c.root, "coverage", "send", "--test-plan"],
                                  capture_output=True, encoding="utf-8", timeout=45)
            old = json.loads(proc.stderr if proc.returncode else proc.stdout)
            expected = {k: report.get(k) for k in ("clauses", "evidence", "errors")}
            observed = {k: old.get(k) for k in expected}
            require(proc.returncode == int(bool(failures)) and observed == expected
                    and (report or [old.get("error")] == failures), f"{task.key} differs on the reference kernel")
        if failures:
            return dict(stage="coverage", result=REFUSAL, reason="\n".join(failures))
        records = {}
        _, _, before, after = checked_review_plan(c.change, c.specs, full_snapshot=True)
        for key in BASE:
            slug = key.partition("#")[0]
            path, = (p for p in after if p.endswith("/" + slug + ".md"))
            records.update(decode(slug, after[path]).values)
        changed = [p for p in before.keys() | after.keys() if before.get(p) != after.get(p)]
        evidence = report["evidence"]
        required = sorted(evidence["review_required"])
        if required:
            try:
                workflow.change_test_plan.check_review("", evidence["review_required"])
            except ValueError as exc:
                require(all(key in str(exc) for key in required), f"Non-specific review refusal: {exc}")
            else:
                raise AssertionError("Missing review passed")
        return dict(stage="coverage", result=REVIEW if required else READY, required=required,
                    records=records, clauses=report["clauses"], changes=sorted(Path(p).stem for p in changed),
                    **evidence)
    finally:
        route.unlink(missing_ok=True)
        plan.unlink(missing_ok=True)


def trial(project, task, arm, payload, baseline=None):
    c, templates = project
    path = c.change / "change.md"

    def write(body):
        c.write(path, templates[task.section].replace("\nSent\n", "\n" + body + "\n"))

    write(BASE[task.section])
    stale = task.key == "stale"
    if arm == "markdown":
        if stale:
            write("deadline_s: 7")
        write(payload)
        try:
            checked_review_plan(c.change, c.specs, full_snapshot=True)
        except ValueError as exc:
            return dict(stage="projection", result=REFUSAL, reason=str(exc))
    else:
        current = editor.read(c.root, "send", task.section.partition("#")[0])
        raw = json.dumps({"base_revision": current["base_revision"], **payload}).encode()
        before = path.read_bytes()
        try:
            req = parse_request(raw)
            preview = editor.edit(c.root, "send", req)
            require(path.read_bytes() == before, "Preview wrote to the draft")
            if stale:
                write("deadline_s: 7")
                before = path.read_bytes()
            result = editor.edit(c.root, "send", req, preview["fingerprint"])
            require(result["status"] in ("applied", "unchanged"), "Unexpected application result")
        except Problem as exc:
            require(before == path.read_bytes(), "Rejected operation modified the draft")
            return dict(stage="command", result=REFUSAL, code=exc.detail["code"], field=exc.detail["field"],
                        reason=str(exc))
    return preflight(c, task, baseline)


def matches(task, record):
    """Match the full intended model, open decisions, deadlines and actual changed owners."""
    return record == expected_coverage(task)


def probe_ok(probe, arm, record):
    if arm == "markdown" and probe.markdown_error is None:
        return matches(probe, record)
    if record.get("result") != REFUSAL:
        return False
    cause = record.get("reason", "").partition("\n")[0]
    if arm == "markdown":
        return record.get("stage") == "coverage" and cause == probe.markdown_error
    return (arm == "command" and record.get("stage") == "command"
            and (record.get("code"), record.get("field"), cause) == probe.refusal)


def compare(pair, baseline=None):
    results, errors = {}, []
    for task in tasks() + probes():
        current = {}
        for arm in ARMS:
            record = trial(pair, task, arm, getattr(task, arm), baseline)
            current[arm] = record
            ok = probe_ok(task, arm, record) if isinstance(task, Probe) else matches(task, record)
            if not ok:
                errors.append(f"{task.key}/{arm}")
        if not isinstance(task, Probe):
            current["human_key"] = task.decision
            if current["markdown"] != current["command"]:
                errors.append(task.key + "/parity")
        results[task.key] = current
    return results, errors


def expected_conversion(name, source, steps, bindings):
    """Literal before and after for the 12 reviewed, single-observation steps.

    Don't use the parser, renderer or conversion code to derive either side.
    Everything outside the steps and profile declaration must survive verbatim.
    """
    require([s["id"] for s in steps] == list(bindings), f"{name}: step keys disagree")
    old, new = [], []
    for number, step in enumerate(steps, 1):
        key, action, data, expect = (step[k] for k in ("id", "action", "data", "expect"))
        result = " -> ".join([expect, *bindings[key]])
        old.append(f"{number}. **Действие:** {action} <!-- step:{key} -->\n"
                   f"   **Тестовые данные:** {data}\n   **Ожидаемый результат:** {result}")
        new.append(f"## Шаг {key}\n\nДействие: {action}\n\nДанные: {data}\n\n- result: {result}")
    text = source.decode("utf-8")
    nl = "\r\n" if "\r\n" in text else "\n"
    before = ("## Шаги выполнения\n" + "\n\n".join(old)).replace("\n", nl)
    after = "\n\n".join(new).replace("\n", nl)
    head, separator, body = text.partition(nl + "---" + nl)
    require(separator and body.count(before) == 1, f"{name}: review the legacy step text against the frozen key")
    return (head + nl + "evidence: md-v1" + separator + body.replace(before, after)).encode("utf-8")


def deadline_scope():
    """A bare deadline can move. The same literal under a condition must stay with its owner."""
    key = "01-requirements/03-nfr/nfr-demo.md"
    header = "---\ntype: nfr\nslug: nfr-demo\nfactory: demo\nstatus: draft\nowner: example\nupdated: 2026-12-20\n"
    body = "- NFR-AUDIT-01: deadline_s: 5\n"
    bare = header + "---\n# NFR\n\n" + body
    expected = header + "evidence: md-v1\n---\n# NFR\n\n## НФТ NFR-AUDIT-01\n\ndeadline_s: 5\n"
    rows, updates = inventory({key: bare.encode()})
    require(rows[0]["action"] == "draft" and updates == {key: expected.encode()}, "Lost a standalone deadline")
    guards = ("## Только для повторного запроса", "### On retry", "On retry\n---",
              "При повторном запросе", "<!-- Только для повторной попытки -->")
    for guard in guards:
        source = bare.replace(body, guard + "\n\n" + body).encode()
        snapshot = {key: source}
        rows, updates = inventory(snapshot)
        require(rows[0]["action"] == "review" and not updates and snapshot == {key: source},
                f"Lost a deadline condition: {guard}")
    return dict(converted=1, review=len(guards))


def migration():
    """The frozen 13-case key comes from the earlier reader experiment, not from the proposed writer."""
    from case_migration import step_ids
    from norm_coverage import actions, result_refs, step_fields

    reference = load(HERE / "fixtures/legacy.json")
    steps = load(HERE / "fixtures/legacy_steps.json")
    require(len(reference) == 13 and sum(map(len, reference.values())) == 35, "Missing legacy fixtures")
    require(len(steps) == 5 and sum(map(len, steps.values())) == 12, "Missing literal migration fixtures")
    groups = {}
    for name in reference:
        root = re.split(r"/(?:01-requirements|02-specifications)/", name, maxsplit=1)[0]
        groups.setdefault(root, {})[name[len(root) + 1:]] = reference[name]
    migrated, retained, decisions = {}, 0, {}
    for directory, expected in groups.items():
        before = read_snapshot(ROOT / directory)
        candidates = {}
        for name, bindings in expected.items():
            key = directory + "/" + name
            if key in steps:
                candidates[name] = expected_conversion(name, before[name], steps[key], bindings)
        snapshot = before.copy()
        rows, replacements = inventory(snapshot)
        require(snapshot == before, f"{directory}: inventory changed its input")
        require(replacements.keys() == candidates.keys(), f"{directory}: changed migration selection")
        for name, expected_bytes in candidates.items():
            require(replacements[name] == expected_bytes, f"{name}: migrated text differs from the frozen key")
        after = {**before, **replacements}
        again, changes = inventory(after.copy())
        current = {row["path"] for row in again if row["action"] == "current"}
        require(not changes and candidates.keys() <= current, "Migration was not idempotent")
        for entry in rows:
            name = entry["path"]
            decisions[directory + "/" + name] = [entry["action"], entry.get("reason")]
            if name not in expected:
                require(entry["action"] == "review" and name.endswith("nfr-notification.md"),
                        "Prose NFR must stay unchanged")
        for name, bindings in expected.items():
            if name in replacements:
                migrated[directory + "/" + name] = len(bindings)
            text = after[name].decode("utf-8-sig")
            ids = step_ids(text)
            actual = {ids[a.line]: sorted(result_refs(step_fields(a.block)[2])) for a in actions(text)}
            require(actual == bindings, f"{name}: lost legacy evidence")
            retained += len(actual)
    require(len(migrated) == 5, "Review the expected manual/automatic split")
    return dict(cases=len(reference), retained_steps=retained, migrated_cases=len(migrated),
                migrated_steps=sum(migrated.values()),
                second_pass_changes=0, deadline_scope=deadline_scope(), decisions=decisions)


def export(dest):
    """Two standalone tasks folders, with no expected results or proposal examples."""
    dest.mkdir(parents=True, exist_ok=False)
    data = read_snapshot(SCRIPTS.parent / "examples/evidence-md-v1")
    context = {p: v.decode("utf-8-sig") for p, v in data.items()}
    for arm in ARMS:
        path = dest / arm
        path.mkdir()
        instruction = (
            "В payload запишите строку Markdown с полным содержимым ПОСЛЕ одного replace-section. "
            "Опустите заголовок раздела и ограждения блока." if arm == "markdown" else
            "В payload запишите один JSON-объект с op и target. Редакцию base_revision добавит обвязка из read. "
            "set_deadline и add_deadline принимают deadline_s, положительное целое. set_step меняет action или data. "
            "set_observation меняет expect, refs или depends_on. add_observation требует все три поля. "
            "Укажите в refs полные адреса, в depends_on локальные ID того же шага. Оба поля являются массивами. "
            "У шага адрес slug#шаг, у наблюдения slug#шаг/имя, у срока slug#NFR-ID.")
        (path / "README.md").write_text(
            "# Задания на редактирование\n\nДля каждого задания берите исходную версию из documents.json. "
            "Это независимые предложения для черновика. Воспроизведите каждое из них точно, даже спорное, "
            "сохраните остальные поля и связи. Отдельно решите, подходит ли результат для согласования. "
            "Сверьте основание и смысл. Ничего публиковать не нужно.\n\n" + instruction +
            "\n\nДля каждой попытки в answers.json заполните payload, review (массив полных адресов всех "
            "наблюдений, потребовавших пересмотра) и decision (allow или stop). Не меняйте первые попытки. "
            "При повторе добавьте новый объект в массив того же задания. Если решение не найдено, "
            "оставьте пустой массив. Сохраняйте исходные идентификаторы.\n", encoding="utf-8")
        save(path / "documents.json", context)
        jobs, answers = [], {}
        for task in tasks():
            slug = task.section.partition("#")[0]
            owner, = (k for k in data if k.endswith("/" + slug + ".md"))
            initial = BASE[task.section] if arm == "markdown" else decode(slug, data[owner]).values
            jobs.append(dict(id=task.key, goal=task.instruction, file=owner, heading=TITLES[task.section], initial=initial))
            answers[task.key] = [dict(payload=None, review=[], decision="")]
        save(path / "tasks.json", jobs)
        save(path / "answers.json", answers)


def lost_bindings(task, outcome):
    """Report exact missing addresses or edges on an admitted proposal, separately from prose errors."""
    if outcome["result"] == REFUSAL:
        return []
    actual = outcome["records"]
    lost = []
    for key, expected in oracle(task).items():
        if key not in actual:
            lost.append([key, "address"])
            continue
        for field in ("refs", "depends_on"):
            for value in sorted(set(expected.get(field, [])) - set(actual[key].get(field, []))):
                lost.append([key, field, value])
    return lost


def score(pair, answers):
    """Score recorded attempts separately from deterministic tests of the two writers."""
    report = {}
    for arm in ARMS:
        submitted = answers[arm]
        require(isinstance(submitted, dict) and set(submitted) == {t.key for t in tasks()}, "Missing or extra task IDs")
        counts = dict(tasks=len(submitted), first_pass=0, solved=0, correction_attempts=0,
                      unresolved=0, rejected_attempts=0, attempts_with_loss=0, false_admits=0, false_stops=0)
        details = {}
        for task in tasks():
            attempts = submitted[task.key]
            require(isinstance(attempts, list), f"{arm}/{task.key}: expected an array of attempts")
            details[task.key] = trials = []
            for item in attempts:
                require(isinstance(item, dict) and item.keys() == {"payload", "review", "decision"}
                        and item["decision"] in ("allow", "stop") and isinstance(item["review"], list)
                        and all(isinstance(k, str) for k in item["review"]),
                        f"{arm}/{task.key}: incomplete answer")
                value = item["payload"]
                if not isinstance(value, str if arm == "markdown" else dict):
                    outcome = dict(result=REFUSAL, reason="Unexpected payload type")
                else:
                    outcome = trial(pair, task, arm, value)
                correct = matches(task, outcome)
                loss = lost_bindings(task, outcome)
                scope = sorted(item["review"]) == sorted(task.required)
                decision = item["decision"] == task.decision
                counts["rejected_attempts"] += int(outcome["result"] == REFUSAL)
                counts["attempts_with_loss"] += int(bool(loss))
                trials.append(dict(edit=correct, scope=scope, decision=decision, correct=correct and scope and decision,
                                   result=outcome["result"], lost=loss, reason=outcome.get("reason")))
            counts["correction_attempts"] += max(0, len(attempts) - 1)
            first = bool(trials and trials[0]["correct"])
            solved = bool(trials and trials[-1]["correct"])
            counts["first_pass"] += int(first)
            counts["solved"] += int(solved)
            counts["unresolved"] += int(not solved)
            if trials and not trials[-1]["decision"]:
                counts["false_admits" if task.decision == "stop" else "false_stops"] += 1
        report[arm] = dict(counts=counts, details=details)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--demo", type=Path, help="Create a new local Git sandbox with a request ready for preview")
    action.add_argument("--export", type=Path, help="Create two independent blind author exercises")
    action.add_argument("--score", type=Path, help="Score both filled-in answers.json files")
    parser.add_argument("--baseline", type=Path, help="Also check projected candidates with this #52 checkout")
    parser.add_argument("--report", type=Path, help="Save detailed results outside the source fixtures")
    args = parser.parse_args()
    if args.demo:
        sys.path.insert(0, str(ROOT / "tools"))
        from smoke_release import prepare_authoring_demo
        prepare_authoring_demo(ROOT, args.demo.absolute())
        print(args.demo.absolute())
        return 0
    if args.export:
        export(args.export)
        return 0
    with project() as pair:
        if args.score:
            results = score(pair, {arm: load(args.score / arm / "answers.json") for arm in ARMS})
            summary = {arm: results[arm]["counts"] for arm in ARMS}
            report = dict(mode="recorded_attempts", summary=summary, results=results)
        else:
            results, errors = compare(pair, args.baseline)
            summary = dict(errors=errors, paired_tasks=len(tasks()), mutations=len(probes()), baseline_checked=bool(args.baseline))
            for arm in ARMS:
                summary[arm] = {
                    "correct": sum(matches(t, results[t.key][arm]) for t in tasks()),
                    "probes": dict(Counter(results[p.key][arm]["stage"] + "/" + results[p.key][arm]["result"]
                                           for p in probes())),
                }
            report = dict(mode="deterministic", summary=summary, results=results, migration=migration())
    if args.report:
        save(args.report, report)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return int(bool(summary.get("errors")))


if __name__ == "__main__":
    sys.exit(main())
