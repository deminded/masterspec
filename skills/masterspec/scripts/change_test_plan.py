"""Portable checks in one change package. Never consult execution environments or the suite."""
from __future__ import annotations

import re
from typing import NamedTuple

from change_projection import h2_title, require, visible_body_lines
from evidence_markdown import Document, inline_text
from norm_coverage import (CLAUSE, END, FAULT, SLUG, STEP, SourceIndex, clause_changes, rows,
                           scope_fence_errors, step_faults, table_cells)


LEVELS = ("блокер", "важное", "наблюдение")
ID = r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*"
HEADERS = ("ID", "Основание", "Тест-кейс", "Условия и действие", "Ожидаемый результат", "Обязательность")
BASIS = re.compile(rf"(?:§8|A[0-9]+|{CLAUSE}|{FAULT}|(?!tc-)[a-z]+-{SLUG}|00-glossary)")
EMPTY = ("", "-", "—", "–")
CRITERION = re.compile(r"^\s*(?:\|\s*|(?:[-*+]|\d+[.)]|#{3,6})\s+(?P<box>\[[ xX]\]\s+)?)?"
                       r"(?P<code>A[0-9]+)(?![A-Za-z0-9])")
TASK_LINK = re.compile(rf"\bTP:([\w-]+){END}")


class Check(NamedTuple):
    basis: tuple[str, ...]
    level: str
    action: str
    expected: str
    steps: tuple[str, ...]
    reason: str


def sections(document: Document, *titles):
    result = {}
    section = None
    for i, line in enumerate(document.lines):
        if i in document.sections:
            title = document.sections[i]
            section = title.casefold() if title.casefold() in titles else None
            if not section:
                continue
            require(section not in result, f"Duplicate section: {title}")
            result[section] = []
        elif section and i not in document.heading_tails:
            if section == "проверки":
                require(i not in document.nested_tables,
                        f"Nested table in ## {section} at line {i + 1}. Move it outside the quote or list.")
            result[section].append((i, line.strip()))
    return result


def table(document, lines):
    """Keep IDs visible and unambiguous across multiple groups of checks."""
    state = "header"
    for i, line in lines:
        if not line or re.match(r"^(?:(?:#{1,6}|[-*+]|\d+[.)])\s|>|(?:---+|\*\*\*+)$)", line):
            require(state != "divider", "Missing table divider")
            state = "header"
            continue
        cells = tuple(table_cells(line))
        if state == "header" and cells != HEADERS:
            # Prose can contain pipes. Reject an orphaned ID row, divider or
            # malformed header instead of silently turning it into a paragraph.
            if not cells or (not line.startswith("|") and not re.fullmatch(ID, cells[0])
                             and not re.fullmatch(r":?-+:?", cells[0])):
                continue
            raise ValueError(f"Expected columns: {' | '.join(HEADERS)}")
        require(cells, f"Incomplete row: {line}")
        require(len(cells) == len(HEADERS), f"Expected {len(HEADERS)} columns: {line}")
        if cells == HEADERS:
            require(state != "divider", "Missing table divider")
            state = "divider"
        elif state == "divider":
            require(all(re.fullmatch(r":?-+:?", v) for v in cells), f"Invalid table divider: {line}")
            state = "row"
        else:
            require(state == "row", f"Expected columns: {' | '.join(HEADERS)}")
            # Markdown may also render a pipe-delimited paragraph, or pad a
            # short row. Require both a rendered row and the exact source width.
            require(i in document.table_rows, f"Expected a Markdown table at line {i + 1}: {line}")
            yield cells
    require(state != "divider", "Missing table divider")


def parse(text: str) -> dict[str, Check]:
    require(text.strip(), "Missing test-plan.md. Run /mspx-test-plan")
    document = Document(text)
    body = sections(document, "условия и данные", "проверки", "восстановление")
    for title in ("Условия и данные", "Восстановление"):
        require(any(line for _, line in body.get(title.casefold(), [])), f"test-plan.md: fill in ## {title}")
    checks = {}
    for name, basis, case, action, expected, level in table(document, body.get("проверки", [])):
        require(re.fullmatch(ID, name) and name not in checks, f"Invalid or duplicate test-plan ID: {name}")
        require(level.casefold() in LEVELS, f"{name}: expected one of {', '.join(LEVELS)}")
        require(action.strip() and expected.strip(), f"{name}: fill in Условия и действие and Ожидаемый результат")
        refs = tuple(v.strip().strip("`") for v in re.split(r"[,;]", basis))
        require(all(BASIS.fullmatch(v) for v in refs), f"{name}: invalid basis: {basis}")
        if match := re.fullmatch(r"нет\s*:(.*)", case, re.I):
            steps, reason = (), match[1].strip()
            require(reason not in EMPTY, f"{name}: Тест-кейс: explain нет: <причина>")
        else:
            steps = tuple(v.strip().strip("`") for v in case.split(","))
            reason = ""
            require(all(STEP.fullmatch(v) for v in steps),
                    f"{name}: Тест-кейс: expected tc-int-…#step, tc-acc-…#step or нет: <причина>")
        checks[name] = Check(refs, level.casefold(), action, expected, steps, reason)
    require(checks, "test-plan.md: missing rows in ## Проверки")
    return checks


def debt(checks) -> list[str]:
    return [f"{name}: нет: {check.reason}" for name, check in checks.items() if check.reason]


def _route(checks, route, changes=None, faults=None):
    """Only exceptions and integration faults require entries in the route."""
    errors, waived, mapped = [], set(), set()
    mandatory = [c for c in checks.values() if c.level != "наблюдение"]
    for row in rows(route, "Покрытие норм"):
        if len(row) not in (3, 4) or row[2].strip() in EMPTY:
            errors.append(f"Покрытие норм: invalid or unexplained mapping: {row}")
            continue
        key, link = row[:2]
        fault = row[3] if len(row) == 4 and row[3] not in EMPTY else ""
        if link in ("editorial", "removed"):
            kind = "modified" if link == "editorial" else "removed"
            if fault or (changes is not None and changes.get(key) != kind):
                errors.append(f"{key}: {link} requires a {kind} clause in this package without a fault")
            else:
                waived.add(key)
            continue
        if changes is not None and key not in changes:
            errors.append(f"Покрытие норм: stale mapping: {row}")
        if not any(key in c.basis and link in c.steps and (not fault or fault in c.basis) for c in mandatory):
            errors.append(f"missing check for {key} → {link} {fault}".rstrip())
        if fault:
            mapped.add((key, link, fault))
            if faults is not None and fault not in faults.get(link, ()):
                errors.append(f"{key} → {link}: missing fault reference on the linked step result: {fault}")
    if changes and faults:
        expected = {(key, link, fault)
                    for check in mandatory for key in check.basis if key in changes
                    for link in check.steps for fault in faults.get(link, ())}
        for key, link, fault in sorted(expected - mapped):
            errors.append(f"{key} → {link}: missing integration fault in Покрытие норм: {fault}")
    return waived, errors


def route_errors(checks, route):
    """Check declared bindings before a projection is available at registration."""
    return ["test-plan.md: " + error for error in _route(checks, route)[1]]


def acceptance_criteria(change):
    """Keep the original line numbers for ambiguous or malformed local IDs."""
    document = Document(change)
    starts = [i for i, title in document.sections.items() if re.match(r"^8(?:\.|\s|$)", title)]
    if not starts:
        return False, set(), []
    require(len(starts) == 1, "expected exactly one section 8")
    start = document.heading_end[starts[0]]
    end = next((i for i in document.sections if i >= start), len(document.lines))
    criteria = document.lines[start:end]
    named, errors = {}, []
    for number, line in enumerate(criteria, start + 1):
        line = inline_text(line, document.env)
        if not (match := CRITERION.match(line)):
            continue
        code = match["code"]
        if not re.match(r"\s*(?:[):|—–]|\.(?=\s|$)|-(?=\s))", line[match.end():]):
            if match["box"]:
                continue  # Free-form legacy checklist, e.g. a paper size.
            errors.append(f"change.md §8 line {number}: expected {code}. <criterion>")
            continue
        if code in named:
            errors.append(f"change.md §8: duplicate {code} at lines {named[code]} and {number}")
        named[code] = number
    return any(line.strip() not in ("", "---", "Нет изменений.") for line in criteria), set(named), errors


def reference_errors(checks, change, before, after, route, *, published=None, warnings=None):
    """Derive obligations from this package's delta and resolve live links in the final tree."""
    index, previous = SourceIndex(after, plan=True), SourceIndex(before, plan=True)
    own_after = after if published is None else published
    has_criteria, named, errors = acceptance_criteria(change)
    changes = clause_changes(before, own_after, errors)
    deleted = {p.rsplit("/", 1)[-1][:-3] for p in before.keys() - own_after.keys() if p.endswith(".md")}
    covered = {ref for c in checks.values() if c.level != "наблюдение" for ref in c.basis}
    if has_criteria and not named and "§8" not in covered:
        errors.append("missing check for change.md §8")
    errors.extend(f"missing check for change.md §8 {key}" for key in sorted(named - covered))

    for ref in sorted({v for c in checks.values() for v in c.basis}):
        try:
            if ref == "§8" or re.fullmatch(r"A[0-9]+", ref):
                require(has_criteria and (ref == "§8" or ref in named), f"missing {ref} in change.md §8")
            elif re.fullmatch(CLAUSE, ref):
                (previous if changes.get(ref) == "removed" else index).check_clause(ref)
            elif not re.fullmatch(FAULT, ref):
                (previous if ref in deleted else index).active_source(ref)
        except ValueError as exc:
            errors.append(str(exc))

    faults = {}
    for link in sorted({link for c in checks.values() for link in c.steps}):
        try:
            faults[link] = step_faults(index, link)
        except ValueError as exc:
            errors.append(f"{link}: {exc}")
    waived, route_issues = _route(checks, route, changes, faults)
    errors.extend(route_issues)
    required = changes.keys() - waived
    errors.extend(f"missing check for {key}" for key in sorted(required - covered))
    if warnings is not None and published is None:
        cases = {link.split("#")[0] for link in faults}
        cases.update(ref.split("/")[0] for refs in faults.values() for ref in refs)
        try:
            warnings.extend(scope_fence_errors(before, after, route, required, cases))
        except ValueError as exc:
            warnings.append(f"Scope-fence: {exc}")

    if warnings is not None:
        warnings.extend(debt(checks))
    for name, check in checks.items():
        links = [link for link in check.steps if link.startswith("tc-int-")]
        for ref in check.basis:
            if re.fullmatch(FAULT, ref) and not any(ref in faults.get(link, ()) for link in links):
                errors.append(f"{name}: expected -> {ref} on the linked tc-int step result: {links}")
        if warnings is not None and (keys := sorted(changes.keys() & set(check.basis))):
            for slug in sorted({link.split("#")[0] for link in check.steps if link in faults}):
                path = index.source(slug)
                if before.get(path) == after[path]:
                    warnings.append(f"{name}: {', '.join(keys)} — файл кейса не изменён: {path}")
    return ["test-plan.md: " + error for error in errors]


class TaskDocument(NamedTuple):
    lines: list[str]
    checked: list[bool]
    links: set[str]
    error: str | None = None


def task_document(text: str, *, raw_subgroup_marks=False, legacy_blocks=False) -> TaskDocument:
    """Derive the stable plan, progress and TP links from the same task boundaries."""
    doc = TaskDocument([], [], set())
    numbered = progress = subgroup = False
    examples = description = None
    interrupted = False
    checkbox = re.compile(r"^(\s*)[-*]\s+\[([ xX])\]\s+\S")
    # Legacy visibility is only used to reproduce a receipt from its Git baseline.
    document = None if legacy_blocks else Document(text)
    lines = document.lines if document else visible_body_lines(text)
    for i, (raw, line) in enumerate(zip(text.splitlines(), lines)):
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
        if (numbered and examples is None and (marker := checkbox.match(line)) and checkbox.match(raw)
                and (not document or i in document.list_items)):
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
            doc.links.update(TASK_LINK.findall(inline_text(line, document.env) if document else line))
        doc.lines.append(raw)
    return doc


def check_tasks(tasks: str | TaskDocument, checks):
    doc = task_document(tasks) if isinstance(tasks, str) else tasks
    require(not doc.error, f"tasks.md: {doc.error}")
    links = doc.links
    require(links == checks.keys(), f"tasks.md TP: links: missing {sorted(checks.keys() - links)}, "
            f"unknown {sorted(links - checks.keys())}")
