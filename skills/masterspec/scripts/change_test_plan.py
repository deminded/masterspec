"""Portable checks in one change package. Never consult execution environments or the suite."""
from __future__ import annotations

import re
from typing import NamedTuple

from change_projection import SCOPE, h2_title, require, visible_body_lines
from norm_coverage import CLAUSE, FAULT, SLUG, STEP, SourceIndex, check_step, rows, substantive


LEVELS = ("блокер", "важное", "наблюдение")
ID = r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*"
HEADERS = ("ID", "Основание", "Условия и действие", "Ожидаемый результат", "Обязательность")
RESULTS = ("ID", "Результат", "Свидетельство")
# Catch explicit execution bindings. Whether a setting/action is part of the
# observable contract still requires a semantic review.
BOUND = re.compile(
    r"(?<![\w-])(?:ИФТ|НТ|АТ|DEV|kubectl|oc\s+(?:set|apply|rollout)|ConfigMap|kubeconfig)(?![\w-])"
    r"|\b(?:стенд\w*|окружение|environment|namespace)\s*[:=]"
    r"|\bqa[/\\]plan\.ya?ml\b|https?://[^\s|]+"
    r"|\b(?:рестарт\w*|перезапус\w*)\s+(?:под(?:а|ов|ы)?|pods?)\b", re.I)
ADDRESS = re.compile(rf"(?:{CLAUSE}|{FAULT}|{STEP.pattern})")
OWNER = re.compile(rf"(?:[a-z]+-{SLUG}|00-glossary)")
CRITERION = re.compile(r"^\s*(?:\|\s*|[-*]\s+(?:\[[ xX]\]\s+)?)?(?:`|\*\*)?(A[0-9]+)(?:`|\*\*)?(?=\s*[.:|—–])")


class Check(NamedTuple):
    basis: tuple[str, ...]
    level: str


def sections(text, *titles):
    result = {}
    section = None
    for line in visible_body_lines(text):
        if title := h2_title(line):
            section = title.casefold() if title.casefold() in titles else None
            if not section:
                continue
            require(section not in result, f"Duplicate section: {title}")
            result[section] = []
        elif section and line.strip():
            result[section].append(line.strip())
    return result


def table(lines, header):
    """Keep IDs visible and unambiguous across multiple groups of checks."""
    state = "header"
    for line in lines:
        if not line.startswith("|"):
            continue
        require(line.endswith("|"), f"Incomplete row: {line}")
        cells = tuple(v.strip().strip("`") for v in re.split(r"(?<!\\)\|", line)[1:-1])
        require(len(cells) == len(header), f"Expected {len(header)} columns: {line}")
        if cells == header:
            require(state != "divider", "Missing table divider")
            state = "divider"
        elif state == "divider":
            require(all(re.fullmatch(r":?-+:?", v) for v in cells), f"Invalid table divider: {line}")
            state = "row"
        else:
            require(state == "row", f"Expected columns: {' | '.join(header)}")
            yield cells
    require(state != "divider", "Missing table divider")


def parse(text: str) -> dict[str, Check]:
    require(text.strip(), "Missing test-plan.md. Run /mspx-test-plan")
    if binding := BOUND.search(text):
        raise ValueError(f"test-plan.md: execution binding {binding[0]!r}")
    body = sections(text, "условия и данные", "проверки", "восстановление")
    for title in ("Условия и данные", "Восстановление"):
        require(any(substantive(line) for line in body.get(title.casefold(), [])),
                f"test-plan.md: fill in ## {title}")
    checks = {}
    for name, basis, action, expected, level in table(body.get("проверки", []), HEADERS):
        require(re.fullmatch(ID, name) and name not in checks, f"Invalid or duplicate test-plan ID: {name}")
        require(level.casefold() in LEVELS, f"{name}: expected one of {', '.join(LEVELS)}")
        require(substantive(action) and substantive(expected, outcome=True),
                f"{name}: specify input, action and observable outcome")
        refs = tuple(v.strip().strip("`") for v in re.split(r"[,;]", basis))
        require(all(v == "§8" or re.fullmatch(r"A[0-9]+", v) or ADDRESS.fullmatch(v)
                    or OWNER.fullmatch(v) for v in refs), f"{name}: invalid basis: {basis}")
        checks[name] = Check(refs, level.casefold())
    require(checks, "test-plan.md: missing rows in ## Проверки")
    require(any(c.level != "наблюдение" for c in checks.values()), "test-plan.md: only observations")
    return checks


def route_errors(checks, route):
    """A changed outcome cannot be covered solely by an exploratory observation."""
    errors = []
    for row in rows(route, "Покрытие норм"):
        if len(row) not in (3, 4):
            continue  # Coverage checks malformed routes independently.
        required = {row[0]}
        if row[1] not in ("editorial", "removed"):
            required.add(row[1])
        if len(row) == 4 and re.fullmatch(FAULT, row[3]):
            required.add(row[3])
        if not any(c.level != "наблюдение" and required.issubset(c.basis) for c in checks.values()):
            errors.append("test-plan.md: missing check for " + ", ".join(sorted(required)))
    return errors


def reference_errors(checks, change, before, after, route):
    """Resolve extra regression references in the same projection as route coverage."""
    index = SourceIndex(after)
    removed = {row[0] for row in rows(route, "Покрытие норм") if len(row) > 1 and row[1] == "removed"}
    deleted = {p.rsplit("/", 1)[-1][:-3] for p in before.keys() - after.keys() if p.endswith(".md")}
    errors = []
    lines = visible_body_lines(change)
    criteria = SCOPE.section(lines, "8", 2) if any(re.match(r"^##\s+8(?:\.|\s|$)", line) for line in lines) else []
    # Older changes have free-form §8 checklists. Only explicitly labelled
    # acceptance outcomes can be compared mechanically, not housekeeping items.
    named = {match[1] for line in criteria if (match := CRITERION.match(line))}
    covered = {ref for check in checks.values() if check.level != "наблюдение" for ref in check.basis}
    for missing in sorted(named - covered):
        errors.append(f"missing check for change.md §8 {missing}")
    for ref in sorted({v for check in checks.values() for v in check.basis}):
        try:
            if ref == "§8" or re.fullmatch(r"A[0-9]+", ref):
                require(any(line.strip() for line in criteria) and (ref == "§8" or ref in named),
                        f"missing {ref} in change.md §8")
            elif STEP.fullmatch(ref):
                errors.extend(check_step(after, ref))
            elif re.fullmatch(CLAUSE, ref):
                if ref not in removed:
                    index.check_clause(ref)
            elif re.fullmatch(FAULT, ref):
                cases = {link.split("#")[0] for check in checks.values() if ref in check.basis
                         for link in check.basis if link.startswith("tc-int-") and STEP.fullmatch(link)}
                require(cases, f"{ref}: specify the linked tc-int step")
                for case in sorted(cases):
                    index.check_fault(ref, case)
            elif ref not in deleted:
                index.source(ref)
        except ValueError as exc:
            errors.append(str(exc))
    return ["test-plan.md: " + error for error in errors]


def check_tasks(text, checks):
    """Count only links attached to a task, never the progress log or examples."""
    links = set()
    numbered = active = False
    for line in visible_body_lines(text):
        if title := h2_title(line):
            numbered = bool(re.match(r"\d+\.\s", title))
            active = False
        elif re.match(r"^\s*[-*]\s+\[[ xX]\]\s+\S", line):
            active = numbered
        if active:
            links.update(re.findall(r"\bTP:([\w-]+)", line))
    require(links == checks.keys(), f"tasks.md TP: links: missing {sorted(checks.keys() - links)}, "
            f"unknown {sorted(links - checks.keys())}")


def check_results(body, checks):
    """Positive verification, including code N/A, needs evidence for the plan."""
    seen = set()
    results = "результаты тест-плана"
    for name, result, evidence in table(sections(body, results).get(results, []), RESULTS):
        require(name in checks and name not in seen, f"Unknown or duplicate test-plan result: {name}")
        seen.add(name)
        allowed = {"блокер": ("PASS",), "важное": ("PASS", "FAIL"), "наблюдение": ("OBSERVED",)}
        require(result in allowed[checks[name].level], f"{name}: cannot accept {result} for {checks[name].level}")
        require(substantive(evidence, outcome=True), f"{name}: provide test-plan evidence")
    require(seen == checks.keys(), f"Missing test-plan results: {sorted(checks.keys() - seen)}")
