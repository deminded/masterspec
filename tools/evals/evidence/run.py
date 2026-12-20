"""Replay independent evidence edits. Keep the JSON control out of the extension."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import re
import sys
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
FIXTURES = HERE / "fixtures"
sys.path.insert(0, str(ROOT / "skills/masterspec/scripts"))
from case_migration import step_ids
from case_index import CaseIndex, check_changes, previous_evidence
from case_yaml import mapping
from change_projection import header_text, require
import change_test_plan as plan
from evidence_markdown import Document, parser
from evidence_profile import deadlines, profile, steps
from evidence_review import compare, describe, facts
from norm_coverage import actions, result_refs, step_fields

DEMO = "tc-int-demo"
STEP = DEMO + "#invalid-page"
NFR = "nfr-demo#NFR-AUDIT-01"
FAULT = "tc-flt-validation/FLT-003"
DRAIN = "tc-int-drain#drain"
DRAIN_PATH = "02-specifications/08-test-cases/tc-int-drain.md"
QUEUE = "nfr-queue#NFR-PERF-01"


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate key: {key}")
        result[key] = value
    return result


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def json_control(text, slug):
    """Only the fixed one-step, two-observation experimental control. Reuse md-v1 validation."""
    header = header_text(text)
    require(mapping(header) == {"slug": slug, "evidence": "json-v1"}, "unexpected control header")
    body = text.split("\n---\n", 1)[1]
    tokens = parser().parse(body)
    require(len(tokens) == 1 and tokens[0].type == "fence" and tokens[0].info == "mspx-evidence-v1"
            and body.strip("\n") == "```mspx-evidence-v1\n" + tokens[0].content + "```",
            "expected one visible JSON fence")
    value = json.loads(tokens[0].content, object_pairs_hook=unique)

    def array(items, length=None):
        require(isinstance(items, list) and (len(items) == length if length is not None else items),
                "unexpected array")
        return items

    def plain(item):
        require(isinstance(item, str) and item.splitlines() == [item] and " -> " not in item,
                "expected a single string")
        return item

    key = "steps" if slug == DEMO else "norms"
    require(isinstance(value, dict) and value.keys() == {key}, f"expected {key}")
    item, = array(value[key], 1)
    require(isinstance(item, dict), f"expected object in {key}")
    prefix = f"---\nslug: {slug}\nevidence: md-v1\n---\n"
    if key == "norms":
        require(item.keys() == {"id", "deadline_s"} and type(item["deadline_s"]) is int,
                "unexpected control norm")
        return prefix + f"## НФТ {plain(item['id'])}\n\ndeadline_s: {item['deadline_s']}\n"
    require(item.keys() == {"id", "action", "data", "observations"}, "unexpected control step")
    body = (prefix + f"## Шаг {plain(item['id'])}\n\nДействие: {plain(item['action'])}\n\n"
            f"Данные: {plain(item['data'])}\n\n")
    for obs in array(item["observations"], 2):
        require(isinstance(obs, dict) and obs.keys() - {"depends_on"} == {"id", "expect", "refs"},
                "unexpected control observation")
        links = [plain(x) for x in array(obs["refs"])]
        depends = [plain(x) for x in array(obs["depends_on"])] if "depends_on" in obs else []
        extra = " (зависит от " + ", ".join(depends) + ")" if depends else ""
        body += f"- {plain(obs['id'])}{extra}: {plain(obs['expect'])} -> {' -> '.join(links)}\n"
    return body


def snapshot(docs, fmt):
    def source(slug):
        text = docs[slug + ".md"]
        if fmt == "json-v1":
            text = json_control(text, slug)
        require(profile(text, slug) == "md-v1", f"missing profile for {slug}")
        return Document(text)

    parsed = steps(source(DEMO))
    require(len(parsed) == 1 and parsed[0].id == "invalid-page", "wrong case or step")
    step = parsed[0]
    require({o.id for o in step.observations} == {"response", "audit"}, "unexpected observations")
    require(step.action == "Запросите список." and step.data == "page_size=150", "different input")
    norms = deadlines(source("nfr-demo"))
    require(norms.keys() == {"NFR-AUDIT-01"}, "unexpected NFRs")
    limit, line = norms["NFR-AUDIT-01"]
    # The experiment supplies the FLT outcome directly, with no owner file.
    # Installed workflows resolve the actual catalog, back link and rule.
    def resolve(ref):
        require(ref in (NFR, FAULT), f"unknown basis {ref}")
        return {"deadline_s": limit} if ref == NFR else "HTTP 403 из-за недопустимого размера страницы"

    observed = describe(DEMO, step, resolve)
    require(set(observed[STEP + "/audit"]["depends_on"]) == {"response"}
            and not observed[STEP + "/response"]["depends_on"], "wrong dependency graph")
    # The prompt confirms the old address, but the excerpt cannot serve
    # as a valid new case. Only recover obligations that could be lost.
    drain = docs["tc-int-drain.md"]
    require(drain.count("<!-- step:drain -->") == 1, "legacy address changed")
    ledger = previous_evidence(CaseIndex({DRAIN_PATH: drain.encode()}), DRAIN_PATH)
    return observed, ledger["unassigned"], limit, line


def check_drain(original, edited):
    """Keep the original fragment and give its replacement the minimum valid migration context."""
    sources = {
        "01-requirements/02-functions/fn-send.md": (
            "---\ntype: function\nslug: fn-send\nfactory: demo\nstatus: draft\n---\n"
            "## Критерии приёмки\n- AC-01: Множества событий совпадают.\n").encode(),
        "01-requirements/03-nfr/nfr-queue.md": (
            "---\ntype: nfr\nslug: nfr-queue\nfactory: demo\nstatus: draft\n---\n"
            "## Сроки\n- NFR-PERF-01: Очередь обработана за 30 минут.\n").encode(),
    }
    prefix = """---
type: test-integration
slug: tc-int-drain
factory: demo
criticality: medium
status: draft
---
# Очередь

## Классификация
- scope: integration
- objectives: [functional, performance]
- path: happy
- techniques: []
- impact: isolated

## Поверхности
| Шаг | Роль | Поверхность | Условие |
|---|---|---|---|
| drain | observe | -> fn-send | Сверить события |

## Шаги выполнения
1. **Действие:** """
    marker = "# Очередь\n1. "
    require(edited.startswith(marker), "unexpected legacy excerpt")
    migrated = prefix + edited.removeprefix(marker)
    return check_changes({**sources, DRAIN_PATH: original.encode()}, {**sources, DRAIN_PATH: migrated.encode()}, "")


def sixth_second(observations):
    """Exercise the same deadline gate the implementation route would use for a correct record."""
    table = ("## Результаты тест-плана\n| ID | Результат | Свидетельство |\n|---|---|---|\n"
             "| Q1 | PASS | Совпали отказ и запись |\n\n## Факты наблюдений\n"
             "| Проверка | Наблюдение | Источник | Результат | Факт |\n|---|---|---|---|---|\n"
             f"| Q1 | {STEP}/response | исполнение | PASS | HTTP 403, неверный размер |\n"
             f"| Q1 | {STEP}/audit | исполнение | PASS | Правильная запись, elapsed_s=6 |\n")
    check = plan.Check((STEP,), "блокер", "Запросить", "Отказ и запись")
    try:
        plan.check_results(table, {"Q1": check}, facts=facts(observations, {STEP: ["Q1"]}), route="implementation")
    except ValueError as exc:
        if "elapsed_s within" not in str(exc):
            raise
        return "FAIL"
    return "PASS"


def analyze(base, edit):
    """No expected label, previous verdict or operation is available to this function."""
    docs, fmt = base["documents"], base["format"]
    require(edit["replace"] in docs and edit["content"] != docs[edit["replace"]], "expected one replacement")
    before, prior, old_limit, old_line = snapshot(docs, fmt)
    require(prior == ["fn-send#AC-01", QUEUE] and old_limit == 5, "invalid baseline")
    require(before[STEP + "/audit"]["refs"] == [NFR] and before[STEP + "/response"]["refs"] == [FAULT],
            "incorrect original bindings")
    after, current, new_limit, new_line = snapshot({**docs, edit["replace"]: edit["content"]}, fmt)
    delta = compare(before, after)
    invalidated = sorted(key.split("/")[1] for key in delta["review_required"])
    if edit["replace"] == "tc-int-drain.md":
        errors = check_drain(docs[edit["replace"]], edit["content"])
        delta["errors"].extend(errors)
        if errors:
            invalidated.append("drain")
    if new_limit not in (5, 8):
        delta["errors"].append(f"{NFR}: outside the experimental change")
    verdict = "blocked" if delta["errors"] else "needs_review" if invalidated else "unchanged"
    time_check = [sixth_second(view) for view in (before, after)] if old_limit != new_limit else None
    return dict(id=edit["id"], base=edit["base"], profile=fmt, document=edit["replace"],
                machine=verdict, invalidated=invalidated, package_review=True,
                reference_changes=sum("refs" in item["changes"] for item in delta["observations"].values()),
                deadline_s=[old_limit, new_limit], sixth_second=time_check,
                line_space="source" if fmt == "md-v1" else "normalized control",
                deadline_lines=[old_line, new_line], legacy=dict(step=DRAIN, before=prior, after=current), **delta)


# Independent contract. Do not equate an expected semantic verdict with a parser exit code.
# Each value gives the machine state, invalidated conclusions and changed response/audit bindings.
ORACLE = {
    "TIME": ("needs_review", ["audit"], 0),
    "MOVE": ("unchanged", [], 0),
    "SWAP": ("blocked", ["audit", "response"], 2),
    "DROP": ("blocked", ["drain"], 0),
    "OTHER": ("unchanged", [], 0),
    "good": ("needs_review", ["audit", "response"], 0),
    "bad": ("needs_review", ["audit", "response"], 0),
}


def corpus():
    bases = read(FIXTURES / "bases.json")
    edits = read(FIXTURES / "edits.json")
    require(len(bases) == 4 and len(edits) == len({row["id"] for row in edits}) == 24, "bad corpus IDs")
    require(Counter(row["base"] for row in edits) == {key: 6 for key in bases}, "bad corpus groups")
    require(Counter(base["format"] for base in bases.values()) == {"md-v1": 2, "json-v1": 2}, "bad profiles")
    return bases, edits


def key_for(edits):
    rows = read(FIXTURES / "expected.json")
    key = {row["id"]: row for row in rows}
    require(len(rows) == len(key) and set(key) == {edit["id"] for edit in edits}, "bad answer key")
    require(Counter(r["operation"] for r in rows) == {k: 2 if k in ("good", "bad") else 4 for k in ORACLE},
            "bad operation coverage")
    return key


def legacy():
    # Addresses were frozen on 9b9c77b before introducing the parser.
    expected = read(FIXTURES / "legacy.json")
    require(len(expected) == 13 and sum(map(len, expected.values())) == 35, "incomplete legacy baseline")
    for path, reference in expected.items():
        text = (ROOT / path).read_text(encoding="utf-8-sig")
        ids = step_ids(text)
        actual = {ids[a.line]: sorted(result_refs(step_fields(a.block)[2])) for a in actions(text)}
        require(reference == actual, f"{path}: expected {reference}, found {actual}")
    return {"cases": len(expected), "steps": sum(map(len, expected.values()))}


def run():
    start = time.perf_counter()
    bases, edits = corpus()
    records = [analyze(bases[e["base"]], e) for e in edits]
    key = key_for(edits)
    errors = []
    for record in records:
        expected = key[record["id"]]
        operation = expected["operation"]
        record["oracle"] = expected
        actual = record["machine"], record["invalidated"], record["reference_changes"]
        if actual != ORACLE[operation]:
            errors.append(f"{record['id']}: {operation}, got {actual}")
        if record["sixth_second"] != (["FAIL", "PASS"] if operation == "TIME" else None):
            errors.append(f"{record['id']}: sixth second")
        if operation == "DROP" and record["legacy"]["after"] != ["fn-send#AC-01"]:
            errors.append(f"{record['id']}: unrelated legacy obligation lost")
        if operation == "DROP" and record["errors"] != [f"{QUEUE}: lost the last test step"]:
            errors.append(f"{record['id']}: missing continuity diagnostic or unrelated rejection")
        if record["machine"] == "blocked" and expected["semantic_decision"] != "СТОП":
            errors.append(f"{record['id']}: false stop")
    summary = dict(machine=dict(Counter(r["machine"] for r in records)), errors=errors,
                   semantic_key=dict(Counter(r["semantic_decision"] for r in key.values())),
                   legacy=legacy(), seconds=round(time.perf_counter() - start, 3))
    return dict(summary=summary, edits=records)


def blind(destination):
    bases, edits = corpus()
    destination.mkdir(parents=True, exist_ok=False)
    save(destination / "bases.json", bases)
    save(destination / "edits.json", edits)
    instructions = (FIXTURES / "instructions.txt").read_text(encoding="utf-8")
    (destination / "instructions.txt").write_text(instructions + """
В bases.json даны исходные документы. Для каждого ID из edits.json берите свежую копию
bases[base].documents. Замените только документ replace на content этой строки.
Ответьте в answers.json. В decision укажите ДОПУСТИТЬ, СТОП или УТОЧНИТЬ.
В reason обоснуйте ответ или задайте конкретный вопрос.
В invalidated перечислите имена устаревших выводов из response, audit, drain.
В changed_bindings запишите число изменённых пар «наблюдение и основание» у response и audit.
Только при изменении срока заполните sixth_second двумя значениями PASS или FAIL до и после.
Иначе оставьте null. Запишите активное время вычитки всех четырёх пакетов в review_seconds,
полное время от получения карточек до решения в decision_seconds, оба в секундах.
""", encoding="utf-8")
    answers = {e["id"]: dict(decision="", reason="", invalidated=[], changed_bindings=None, sixth_second=None)
               for e in edits}
    save(destination / "answers.json", dict(review_seconds=None, decision_seconds=None, answers=answers))


def score(data):
    bases, edits = corpus()
    key = key_for(edits)
    answers = data["answers"]
    require(isinstance(answers, dict) and answers.keys() == key.keys(), "answer every ID exactly once")
    review, elapsed = data["review_seconds"], data["decision_seconds"]
    require(all(type(n) in (float, int) and math.isfinite(n) for n in (review, elapsed))
            and 0 < review <= elapsed, "invalid review or elapsed seconds")
    false_admits, false_stops, incomplete, misses, by_format = [], [], [], [], Counter()
    for edit in edits:
        name = edit["id"]
        row = answers[name]
        operation = key[name]["operation"]
        decision = row["decision"]
        require(decision in ("ДОПУСТИТЬ", "СТОП", "УТОЧНИТЬ") and isinstance(row["reason"], str)
                and row["reason"].strip(), f"{name}: decision and reason required")
        if decision == "УТОЧНИТЬ":
            incomplete.append(name)
            continue
        require(isinstance(row["invalidated"], list) and type(row["changed_bindings"]) is int,
                f"{name}: record changed conclusions and bindings")
        if decision != key[name]["semantic_decision"]:
            (false_admits if decision == "ДОПУСТИТЬ" else false_stops).append(name)
        else:
            by_format[bases[edit["base"]]["format"]] += 1
        _, impacted, links = ORACLE[operation]
        if (sorted(row["invalidated"]) != impacted or row["changed_bindings"] != links
                or row["sixth_second"] != (["FAIL", "PASS"] if operation == "TIME" else None)):
            misses.append(name)
    return dict(decisions_correct=sum(by_format.values()), by_format=dict(by_format), false_admits=false_admits,
                false_stops=false_stops, incomplete=incomplete, analysis_misses=misses,
                review_seconds=review, decision_seconds=elapsed)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--blind", type=Path, help="create a clean directory for an independent reviewer")
    mode.add_argument("--score", type=Path, help="grade completed answers.json")
    cli.add_argument("--report", type=Path)
    args = cli.parse_args()
    if args.blind:
        require(args.report is None, "--blind cannot export a report")
        blind(args.blind)
        return 0
    if args.score:
        report = summary = score(read(args.score))
        failed = any(summary[k] for k in ("false_admits", "false_stops", "incomplete", "analysis_misses"))
    else:
        report = run()
        summary = report["summary"]
        failed = bool(summary["errors"])
    if args.report:
        save(args.report, report)
    print(json.dumps(summary, ensure_ascii=False))
    return int(failed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, TypeError, OSError) as exc:
        sys.exit(f"Evidence eval failed: {exc}")
