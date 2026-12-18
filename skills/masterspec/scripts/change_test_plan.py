"""Portable checks in one change package. Never consult execution environments or the suite."""
from __future__ import annotations

import re
from typing import NamedTuple

from change_projection import SCOPE, h2_title, require, visible_body_lines
from norm_coverage import (CLAUSE, END, FAULT, SLUG, STEP, SourceIndex, clause_changes, rows,
                           step_faults, substantive, table_cells)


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
CRITERION = re.compile(r"^\s*(?:\|\s*|(?:[-*+]|\d+[.)]|#{3,6})\s+(?P<box>\[[ xX]\]\s+)?)?"
                       r"[*_`]{0,2}(?P<code>A[0-9]+)(?![A-Za-z0-9])[*_`]{0,2}")
ISSUE = r"(?:[A-Z][A-Z0-9_]*-[0-9]+|#[0-9]+)"
ISSUE_URL = r"https?://[^\s/()<>\[\]]+/(?:[^\s()<>]|\([^\s()<>]*\))+"
DEFECT = re.compile(r"(?i:\b(?:дефект|defect)\b)\s*[:=]?\s*"
                    rf"(?:\[[^\]\n]+\]\((?:{ISSUE_URL}|<{ISSUE_URL}>)\)|"
                    rf"`(?:{ISSUE}|{ISSUE_URL})`|\[{ISSUE}\]|{ISSUE}|{ISSUE_URL})(?=$|\s|[.,;)])")
TASK_LINK = re.compile(rf"\bTP:([\w-]+){END}")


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
        elif section:
            result[section].append(line.strip())
    return result


def table(lines, header):
    """Keep IDs visible and unambiguous across multiple groups of checks."""
    state = "header"
    for line in lines:
        if not line or re.match(r"^(?:(?:#{1,6}|[-*+]|\d+[.)])\s|>|(?:---+|\*\*\*+)$)", line):
            require(state != "divider", "Missing table divider")
            state = "header"
            continue
        cells = tuple(table_cells(line))
        if state == "header" and cells != header:
            # Prose can contain pipes. Reject an orphaned ID row, divider or
            # malformed header instead of silently turning it into a paragraph.
            if not cells or (not line.startswith("|") and not re.fullmatch(ID, cells[0])
                             and not re.fullmatch(r":?-+:?", cells[0])):
                continue
            raise ValueError(f"Expected columns: {' | '.join(header)}")
        require(cells, f"Incomplete row: {line}")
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


def acceptance_criteria(change):
    """Keep the original line numbers for ambiguous or malformed local IDs."""
    lines = visible_body_lines(change)
    start = next((i for i, line in enumerate(lines) if re.match(r"^##\s+8(?:\.|\s|$)", line)), None)
    criteria = SCOPE.section(lines, "8", 2) if start is not None else []
    named, errors = {}, []
    for number, line in enumerate(criteria, (start or 0) + 2):
        if not (match := CRITERION.match(line)):
            continue
        code = match["code"]
        if not re.match(r"\s*(?:[):|—–]|\.(?=[*_`]{0,2}(?:\s|$))|-(?=\s))", line[match.end():]):
            if match["box"]:
                continue  # Free-form legacy checklist, e.g. a paper size.
            errors.append(f"change.md §8 line {number}: expected {code}. <criterion>")
            continue
        if code in named:
            errors.append(f"change.md §8: duplicate {code} at lines {named[code]} and {number}")
        named[code] = number
    return any(line.strip() for line in criteria), set(named), errors


def reference_errors(checks, change, before, after, route, *, published=None):
    """Resolve extra regression references in the same projection as route coverage."""
    index, previous = SourceIndex(after), SourceIndex(before)
    # A retirement can be justified by 'removed' or by a surviving test step.
    # Never trust a label in the route to waive a missing clause.
    # In a release, only this package's own publication can justify a
    # retirement. Live references always resolve in the final tree.
    own_after = after if published is None else published
    changes = clause_changes(before, own_after)
    removed = {row[0] for row in rows(route, "Покрытие норм") if changes.get(row[0]) == "removed"}
    deleted = {p.rsplit("/", 1)[-1][:-3] for p in before.keys() - own_after.keys() if p.endswith(".md")}
    # Older changes have free-form §8 checklists. Only explicitly labelled
    # acceptance outcomes can be compared mechanically, not housekeeping items.
    has_criteria, named, errors = acceptance_criteria(change)
    covered = {ref for check in checks.values() if check.level != "наблюдение" for ref in check.basis}
    for missing in sorted(named - covered):
        errors.append(f"missing check for change.md §8 {missing}")
    faults = {}
    for ref in sorted({v for check in checks.values() for v in check.basis}):
        try:
            if ref == "§8" or re.fullmatch(r"A[0-9]+", ref):
                require(has_criteria and (ref == "§8" or ref in named),
                        f"missing {ref} in change.md §8")
            elif STEP.fullmatch(ref):
                faults[ref] = step_faults(index, ref)
            elif re.fullmatch(CLAUSE, ref):
                (previous if ref in removed else index).check_clause(ref)
            elif not re.fullmatch(FAULT, ref):
                (previous if ref in deleted else index).source(ref)
        except ValueError as exc:
            errors.append(f"{ref}: {exc}" if STEP.fullmatch(ref) else str(exc))
    for name, check in checks.items():
        links = [v for v in check.basis if v.startswith("tc-int-") and STEP.fullmatch(v)]
        for ref in check.basis:
            if re.fullmatch(FAULT, ref) and not any(ref in faults.get(link, ()) for link in links):
                errors.append(f"{name}: expected -> {ref} on the linked tc-int step result: {links}")
    return ["test-plan.md: " + error for error in errors]


class TaskDocument(NamedTuple):
    lines: list[str]
    checked: list[bool]
    links: set[str]
    error: str | None = None


def task_document(text: str, *, raw_subgroup_marks=False) -> TaskDocument:
    """Derive the stable plan, progress and TP links from the same task boundaries."""
    doc = TaskDocument([], [], set())
    numbered = progress = subgroup = False
    examples = description = None
    interrupted = False
    checkbox = re.compile(r"^(\s*)[-*]\s+\[([ xX])\]\s+\S")
    for raw, line in zip(text.splitlines(), visible_body_lines(text)):
        if title := h2_title(line):
            numbered = bool(re.match(r"\d+\.(?:\s|$)", title))
            progress = title in ("Статус выполнения", "Лог изменений")
            examples = description = None
            subgroup = False
        elif heading := re.match(r"^ {0,3}(#{1,6})(?:\s+|$)(.*)", line):
            level = len(heading[1])
            description = None
            subgroup = True
            if level <= 2:
                numbered = False
            if examples is not None and level <= examples:
                examples = None
            if examples is None and re.fullmatch(r"(?:Примеры?|Examples?)(?:\s+#+)?", heading[2].strip(), re.I):
                examples = level
        if progress:
            continue
        if raw.startswith("> **Статус**:"):
            interrupted = True
            continue
        if numbered and examples is None and (marker := checkbox.match(line)) and checkbox.match(raw):
            doc.checked.append(marker[2].lower() == "x")
            if not (subgroup and raw_subgroup_marks):
                raw = raw[:marker.start(2)] + " " + raw[marker.end(2):]
            description = len(marker[1].expandtabs()) + 2
        elif description is not None:
            expanded = line.expandtabs()
            if (not expanded.startswith(" " * description) or not line.strip()
                    or re.match(r"^\s*(?:#{1,6}\s|>)", line)):
                description = None
            elif interrupted:
                # Status text is mutable. Its boundary is significant if dropping
                # it would attach a continuation (and its TP links) to this task.
                doc.lines.append("")
                description = None
        interrupted = False
        if description is not None:
            doc.links.update(TASK_LINK.findall(line))
        doc.lines.append(raw)
    return doc


def check_tasks(tasks: str | TaskDocument, checks):
    doc = task_document(tasks) if isinstance(tasks, str) else tasks
    require(not doc.error, f"tasks.md: {doc.error}")
    links = doc.links
    require(links == checks.keys(), f"tasks.md TP: links: missing {sorted(checks.keys() - links)}, "
            f"unknown {sorted(links - checks.keys())}")


def check_results(body, checks, change=None):
    """Positive verification, including code N/A, needs evidence for the plan."""
    required = {ref for row in checks.values() for ref in row.basis if re.fullmatch(r"A[0-9]+", ref)}
    if change is not None:
        _, named, errors = acceptance_criteria(change)
        require(not errors, "\n".join(errors))
        required.update(named)
    seen, confirmed, failures, defects = set(), set(), {}, []
    results = "результаты тест-плана"
    for name, result, evidence in table(sections(body, results).get(results, []), RESULTS):
        require(name in checks and name not in seen, f"Unknown or duplicate test-plan result: {name}")
        seen.add(name)
        allowed = {"блокер": ("PASS",), "важное": ("PASS", "FAIL"), "наблюдение": ("OBSERVED",)}
        require(result in allowed[checks[name].level], f"{name}: cannot accept {result} for {checks[name].level}")
        require(substantive(evidence, outcome=True), f"{name}: provide test-plan evidence")
        if result == "PASS":
            confirmed.update(checks[name].basis)
        elif result == "FAIL":
            if criteria := required.intersection(checks[name].basis):
                failures[name] = sorted(criteria)
            fact, references = DEFECT.subn("", evidence)
            if not references or not substantive(re.sub(ISSUE_URL, "", fact), outcome=True):
                defects.append(name)
    require(seen == checks.keys(), f"Missing test-plan results: {sorted(checks.keys() - seen)}")
    missing = (required - confirmed).union(*failures.values())
    require(not missing, f"Missing PASS for change.md §8: {sorted(missing)}"
            + (f", failed variants: {failures}" if failures else ""))
    require(not defects, f"Important checks require an observation and defect reference (дефект BUG-42): {defects}")
