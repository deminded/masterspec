"""Read-only case catalogue, coverage by source, surface inventory and plan selections."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import re
import sys

from case_index import CaseIndex, case_paths, read_snapshot
from case_model import Case, TAXONOMY, mapping
from change_projection import regular, require
from norm_coverage import SLUG


STANDS = {"dev": "DEV", "нт": "НТ", "nt": "НТ", "ат": "АТ", "at": "АТ", "ифт": "ИФТ", "ift": "ИФТ"}
MODES = {"manual", "automated", "assisted"}
READINESS = {"ready", "blocked", "unassessed", "inapplicable"}
FIDELITY = {"stub", "synthetic", "production-like", "live-e2e"}
ALIASES = {"критический": "critical", "регресс": "regression", "нагрузочный": "load",
           "интеграционный": "integration", "контрактный": "contract", "ручной": "manual",
           "деструктивный": "destructive", "сквозной": "e2e", "функциональный": "functional",
           "приёмочный": "tc-acc", "приемочный": "tc-acc", "нфт": "nonfunctional",
           "нефункциональный": "nonfunctional", "наблюдаемость": "observability",
           "управляемость": "operability", "производительность": "performance",
           "безопасность": "security", "отказоустойчивость": "resilience",
           "happy-path": "happy", "негативный": "negative", "сбой": "fault",
           "отказ": "rejection", "восстановление": "recovery"}
TAGS = set.union(*TAXONOMY.values(), MODES, READINESS, FIDELITY, set(STANDS.values()),
                 {"critical", "high", "medium", "low", "regression", "smoke", "legacy", "invalid", "applicable",
                  "tc-acc", "tc-int", "nonfunctional", "negative"})


def normalize(tag: str) -> str:
    name = tag.strip().lower()
    result = STANDS.get(name, ALIASES.get(name, name))
    require(result in TAGS or re.fullmatch("suite:" + SLUG, result), f"unknown tag: {tag}")
    return result


def variant(case: Case, row: dict, purpose: str) -> dict:
    """Keep environment, execution mode and readiness on the SAME record."""
    allowed = {"case", "stand", "mode", "applicability", "fidelity", "confirmed_steps", "permit",
               "reason", "owner", "revision", "external_id"}
    require(not row.keys() - allowed, f"unknown variant fields: {sorted(row.keys() - allowed)}")
    stand = STANDS.get(str(row.get("stand", "")).lower())
    require(stand, f"{case.slug}: expected DEV, АТ, ИФТ or НТ")
    applicability = row.get("applicability", "unassessed")
    require(applicability in ("applicable", "inapplicable", "unassessed"), "invalid applicability")
    for field in allowed - {"permit", "confirmed_steps"}:
        if field in row:
            require(isinstance(row[field], str) and row[field].strip(), f"expected string: {field}")
    mode, fidelity = row.get("mode"), row.get("fidelity")
    require(mode is None or mode in MODES, f"{case.slug}: invalid mode")
    require(fidelity is None or fidelity in FIDELITY, f"{case.slug}: invalid fidelity")
    require(isinstance(row.get("permit", False), bool), "permit must be boolean")
    confirmed = row.get("confirmed_steps", [])
    require(isinstance(confirmed, list) and all(isinstance(s, str) for s in confirmed)
            and len(confirmed) == len(set(confirmed)), "expected unique step IDs in confirmed_steps")
    result = dict(row, stand=stand, applicability=applicability)
    problems = []
    if applicability == "inapplicable":
        require(row.get("reason"), f"{case.slug}: explain inapplicability")
        state = "inapplicable"
    elif applicability == "unassessed":
        state = "unassessed"
    else:
        if case.errors or not case.active:
            problems.append("invalid or retired case")
        if not (mode and fidelity):
            problems.append("execution mode or fidelity not assessed")
        if purpose == "representative" and fidelity not in ("production-like", "live-e2e"):
            problems.append("representative evidence required")
        if row.get("revision") != case.revision:
            problems.append("missing or stale case revision")
        if missing := case.steps.keys() - set(confirmed):
            problems.append("unconfirmed steps: " + ", ".join(sorted(missing)))
        if extra := set(confirmed) - case.steps.keys():
            problems.append("unknown steps: " + ", ".join(sorted(extra)))
        if case.labels.get("impact") in ("disruptive", "destructive") and not row.get("permit"):
            problems.append("explicit permit required")
        if row.get("reason"):
            problems.append(row["reason"])
        state = "blocked" if problems else "ready"
    result.update(readiness=state, blockers=problems)
    return result


def read_plan(plan: dict, cases: dict[str, Case], purpose: str) -> tuple[dict, dict]:
    require(plan.get("version") == 1 and type(plan["version"]) is int and
            not plan.keys() - {"version", "factory", "suites", "variants"}, "invalid plan version or fields")
    factory = plan.get("factory")
    require(isinstance(factory, str) and factory and all(c.factory == factory for c in cases.values() if c.active),
            "plan must name the same factory as its active cases")
    suites, variants = {}, {}
    require(isinstance(plan.get("suites", {}), dict), "suites must be a mapping")
    for suite, slugs in plan.get("suites", {}).items():
        require(re.fullmatch(SLUG, suite) and isinstance(slugs, list)
                and all(isinstance(s, str) and s in cases and cases[s].active for s in slugs)
                and len(slugs) == len(set(slugs)),
                f"expected unique, known case IDs for suite {suite}")
        for slug in slugs:
            suites.setdefault(slug, []).append(suite)
    require(isinstance(plan.get("variants", []), list), "variants must be a list")
    seen = set()
    for row in plan.get("variants", []):
        require(isinstance(row, dict) and isinstance(row.get("case"), str) and row["case"] in cases
                and cases[row["case"]].active, "variant needs a known active case")
        slug = row["case"]
        item = variant(cases[slug], row, purpose)
        key = (slug, item["stand"], item.get("mode"))
        require(key not in seen, f"duplicate plan variant: {key}")
        seen.add(key)
        variants.setdefault(slug, []).append(item)
    return suites, variants


def surface_readiness(inventory: dict, cases: dict[str, Case], variants: dict) -> None:
    """Keep local step availability distinct from the readiness of the whole case."""
    for links in inventory["by_surface"].values():
        for item in links:
            slug, step = item["step"].split("#")
            states = []
            for row in variants.get(slug, []):
                state = row["applicability"]
                if state == "applicable":
                    if not item["valid"] or row.get("revision") != cases[slug].revision:
                        state = "unverified"
                    else:
                        state = "confirmed" if step in row.get("confirmed_steps", []) else "missing"
                states.append(dict(stand=row["stand"], mode=row.get("mode"), owner=row.get("owner"),
                                   confirmation=state, readiness=row["readiness"]))
            item["variants"] = states


def catalogue(index: CaseIndex, *, plan=None, tags=(), surface=None, purpose="early",
              include_deprecated=False) -> dict:
    cases = {case.slug: case for case in (index.case(name) for name in case_paths(index.data))}
    if len(cases) != len(index.cases):
        raise ValueError("ambiguous case slug")
    suites, variants = read_plan(plan, cases, purpose) if plan is not None else ({}, {})
    filters = {normalize(t) for t in tags}
    evidence = index.trace()
    if plan is not None:
        surface_readiness(evidence, cases, variants)
    selected, issues = [], list(evidence["issues"])
    for case in cases.values():
        if case.active:
            issues.extend(f"{case.slug}: {msg}" for msg in case.errors)
        elif not include_deprecated:
            continue
        if surface and not any(s["target"] == surface or s["target"].startswith(surface + "/")
                               for s in case.surfaces):
            continue
        labels = set(case.tags)
        for suite in suites.get(case.slug, []):
            labels.add("suite:" + suite)
            if suite in ("smoke", "regression"):
                labels.add(suite)
        if case.legacy:
            labels.add("legacy")
        if case.errors:
            labels.add("invalid")
        options = variants.get(case.slug, [])
        missing = filters - labels
        # A plain stand filter means applicable there, including blocked scenarios.
        if missing & set(STANDS.values()) and not missing & {"inapplicable", "unassessed"}:
            missing.add("applicable")
        matching = [v for v in options if missing <= {v["stand"], v["applicability"], v["readiness"],
                                                     v.get("mode"), v.get("fidelity")}]
        if missing and not matching:
            continue
        selected.append(dict(asdict(case), tags=sorted(labels), variants=matching))
    return dict(purpose=purpose, filters=sorted(filters), cases=selected, matched=len(selected),
                plan_supplied=plan is not None, surface=surface,
                without_variant=[c.slug for c in cases.values() if c.active and c.slug not in variants]
                                if plan is not None else None,
                legacy=sum(c.active and c.legacy for c in cases.values()),
                invalid=sum(c.active and bool(c.errors) for c in cases.values()),
                active=sum(c.active for c in cases.values()), inventory=evidence, issues=issues)


def cell(value) -> str:
    return " ".join(str(value or "—").split()).replace("|", r"\|")


def reasons(row: dict) -> str:
    messages = {
        "invalid or retired case": "нужно исправить кейс",
        "execution mode or fidelity not assessed": "уточнить режим или репрезентативность",
        "representative evidence required": "нужна репрезентативная проверка",
        "missing or stale case revision": "нет подтверждения для текущей редакции",
        "explicit permit required": "нет допуска к воздействию",
    }
    parts = [messages.get(problem, problem).replace("unconfirmed steps: ", "не подтверждены шаги ")
             .replace("unknown steps: ", "неизвестные шаги ") for problem in row["blockers"]]
    return ", ".join(parts) or row.get("reason", "")


def markdown(report: dict) -> str:
    index = report["inventory"]
    lines = ["# Тест-кейсы", "", f"Отобрано {report['matched']}. Активных в фабрике {report['active']}. "
             f"Кейсов с замечаниями — {report['invalid']}, из них прежнего формата — {report['legacy']}.",
             f"Цель оценки — {report['purpose']}. Готовность относится к условиям проверки."]
    if not report["plan_supplied"]:
        lines.append("План не задан. Наборы и доступность стендов неизвестны.")
    if report["filters"]:
        lines.append("Фильтры — " + ", ".join(report["filters"]) + ".")
    if report["surface"]:
        lines.append("Поверхность — " + report["surface"] + ".")
    lines.extend(["", "| Кейс | Статус | Критичность | Охват и ветка | Цели и методы | Воздействие | Наборы |",
                  "|---|---|---|---|---|---|---|"])
    for case in report["cases"]:
        labels = case["labels"]
        suite_names = [tag[6:] for tag in case["tags"] if tag.startswith("suite:")]
        kind = ", ".join(labels.get("objectives", []) + labels.get("techniques", []))
        scope = " / ".join(labels.get(field, "—") for field in ("scope", "path"))
        status = case["status"] + (" (есть замечания)" if case["errors"] else "")
        lines.append(f"| {cell(case['slug'])} · {cell(case['title'])} | {cell(status)} | {cell(case['criticality'])} | "
                     f"{scope} | {cell(kind)} | {cell(labels.get('impact'))} | {cell(', '.join(suite_names))} |")
    if report["plan_supplied"]:
        lines.extend(["", "## Условия исполнения для выборки", "",
                      "| Кейс | Стенд | Режим | Репрезентативность | Готовность | Владелец | Причина |",
                      "|---|---|---|---|---|---|---|"])
        for case in report["cases"]:
            for row in case["variants"]:
                lines.append("| " + " | ".join(cell(v) for v in (
                    case["slug"], row["stand"], row.get("mode"), row.get("fidelity"),
                    row["readiness"], row.get("owner"), reasons(row))) + " |")
    if report["without_variant"]:
        lines.extend(["", "Без варианта исполнения во всей фабрике — " + ", ".join(report["without_variant"]) + "."])
    lines.extend(["", "## Основания во всей фабрике", "",
                  "Показаны явные связи с шагами, включая черновики. Факты прогонов не учитываются.",
                  f"Оснований без шага — {len(index['without_step'])} из {len(index['by_source'])}. "
                  f"Критериев без приёмочного шага — {len(index['without_acceptance'])}.", ""])
    for source, links in index["by_source"].items():
        suffix = " (нет приёмочного шага)" if source in index["without_acceptance"] else ""
        lines.append(f"- {source} — " + (", ".join(links) or "**нет шага**") + suffix)
    if index["by_observation"]:
        lines.extend(["", "## Наблюдения во всей фабрике", "",
                      "| Адрес | Строка | Ожидание | Основания | Зависит от |", "|---|---|---|---|---|"])
        for address, item in index["by_observation"].items():
            lines.append("| " + " | ".join(cell(v) for v in (
                address, str(item["line"]), item["expect"], ", ".join(item["refs"]) or "—",
                ", ".join(item["depends_on"]) or "—")) + " |")
    lines.extend(["", "## Поверхности во всей фабрике", ""])
    for target, links in index["by_surface"].items():
        lines.append(f"- {target}")
        for record in links:
            lines.append(f"  - {record['step']} ({record['role']}) — {record['condition']}" +
                         ("" if record["valid"] else " **[требует исправления]**"))
            for row in record.get("variants", []):
                if row["confirmation"] in ("missing", "unverified"):
                    lines.append(f"    - {row['stand']} / {row['mode'] or '—'} — нет подтверждения"
                                 f" ({row['owner'] or '—'})")
    lines.extend(["", "## Замечания по фабрике", ""])
    lines.extend("- " + item for item in report["issues"] or ["Нет замечаний по формату."])
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("factory", type=Path, help="factory directory, usually openspec/specs")
    parser.add_argument("--layer", choices=("req", "spec"), default="spec")
    parser.add_argument("--plan", type=Path, help="optional YAML plan outside the normative tree")
    parser.add_argument("--tag", action="append", default=[], help="AND across repeated tags")
    parser.add_argument("--surface", help="owner or exact owner/point")
    parser.add_argument("--purpose", choices=("early", "representative"), default="early")
    parser.add_argument("--include-deprecated", action="store_true")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    parser.add_argument("--strict", action="store_true", help="fail on any case issue or uncovered source")
    args = parser.parse_args(argv)
    try:
        index = CaseIndex(read_snapshot(args.factory, args.layer))
        require(index.data, "no specifications for this layer, pass the factory root (usually openspec/specs)")
        plan = mapping(regular(args.plan).read_text(encoding="utf-8-sig")) if args.plan else None
        report = catalogue(index, plan=plan, tags=args.tag, surface=args.surface, purpose=args.purpose,
                           include_deprecated=args.include_deprecated)
        print(markdown(report) if args.format == "markdown" else json.dumps(report, ensure_ascii=False, indent=2))
        gaps = report["inventory"]["without_acceptance"]
        if args.layer == "spec":
            gaps = gaps or report["inventory"]["without_step"]
        return 1 if args.strict and (report["issues"] or gaps or not report["active"]) else 0
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
