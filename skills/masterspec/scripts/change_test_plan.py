"""Portable checks in one change package. Never consult execution environments or the suite."""
from __future__ import annotations

from decimal import Decimal
import re
from typing import NamedTuple

from change_projection import SCOPE, h2_title, require, visible_body_lines
from evidence_markdown import Document, inline_text, report_cell
from norm_coverage import (CLAUSE, END, FAULT, SLUG, STEP, SourceIndex, clause_changes, rows,
                           step_faults, substantive, table_cells)


LEVELS = ("блокер", "важное", "наблюдение")
ID = r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*"
HEADERS = ("ID", "Основание", "Условия и действие", "Ожидаемый результат", "Обязательность")
RESULTS = ("ID", "Результат", "Свидетельство")
REVIEW = ("Адрес", "Редакция", "Решение", "Обоснование")
FACTS = ("Проверка", "Наблюдение", "Источник", "Результат", "Факт")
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
                       r"(?P<code>A[0-9]+)(?![A-Za-z0-9])")
ISSUE = r"(?:[A-Z][A-Z0-9_]*-[0-9]+|#[0-9]+)"
ISSUE_URL = r"https?://[^\s/()<>\[\]]+/(?:[^\s()<>]|\([^\s()<>]*\))+"
DEFECT = re.compile(r"(?i:\b(?:дефект|defect)\b)\s*[:=]?\s*"
                    rf"(?:\[[^\]\n]+\]\((?:{ISSUE_URL}|<{ISSUE_URL}>)\)|"
                    rf"`(?:{ISSUE}|{ISSUE_URL})`|\[{ISSUE}\]|{ISSUE}|{ISSUE_URL})(?=$|\s|[.,;)])")
TASK_LINK = re.compile(rf"\bTP:([\w-]+){END}")


class Check(NamedTuple):
    basis: tuple[str, ...]
    level: str
    action: str
    expected: str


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
            if section in ("проверки", "результаты тест-плана", "вычитка оснований", "факты наблюдений"):
                require(i not in document.nested_tables,
                        f"Nested table in ## {section} at line {i + 1}. Move it outside the quote or list.")
            result[section].append((i, line.strip()))
    return result


def table(document, lines, header, *, located=False):
    """Keep IDs visible and unambiguous across multiple groups of checks."""
    state = "header"
    for i, line in lines:
        if not line or re.match(r"^(?:(?:#{1,6}|[-*+]|\d+[.)])\s|>|(?:---+|\*\*\*+)$)", line):
            require(state != "divider", "Missing table divider")
            state = "header"
            continue
        cells = tuple(table_cells(line, keep_last_markup=header in (RESULTS, FACTS, REVIEW)))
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
            # Markdown may also render a pipe-delimited paragraph, or pad a
            # short row. Require both a rendered row and the exact source width.
            require(i in document.table_rows, f"Expected a Markdown table at line {i + 1}: {line}")
            yield (i + 1, cells) if located else cells
    require(state != "divider", "Missing table divider")


def parse(text: str) -> dict[str, Check]:
    require(text.strip(), "Missing test-plan.md. Run /mspx-test-plan")
    if binding := BOUND.search(text):
        raise ValueError(f"test-plan.md: execution binding {binding[0]!r}")
    document = Document(text)
    body = sections(document, "условия и данные", "проверки", "восстановление")
    for title in ("Условия и данные", "Восстановление"):
        require(any(substantive(line) for _, line in body.get(title.casefold(), [])),
                f"test-plan.md: fill in ## {title}")
    checks = {}
    for name, basis, action, expected, level in table(document, body.get("проверки", []), HEADERS):
        require(re.fullmatch(ID, name) and name not in checks, f"Invalid or duplicate test-plan ID: {name}")
        require(level.casefold() in LEVELS, f"{name}: expected one of {', '.join(LEVELS)}")
        require(substantive(action) and substantive(expected, outcome=True),
                f"{name}: specify input, action and observable outcome")
        refs = tuple(v.strip().strip("`") for v in re.split(r"[,;]", basis))
        require(all(v == "§8" or re.fullmatch(r"A[0-9]+", v) or ADDRESS.fullmatch(v)
                    or OWNER.fullmatch(v) for v in refs), f"{name}: invalid basis: {basis}")
        checks[name] = Check(refs, level.casefold(), action, expected)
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
    document = Document(change)
    lines = document.lines
    start = next((i for i, line in enumerate(lines) if re.match(r"^##\s+8(?:\.|\s|$)", line)), None)
    criteria = SCOPE.section(lines, "8", 2) if start is not None else []
    named, errors = {}, []
    for number, line in enumerate(criteria, (start or 0) + 2):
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
    return any(line.strip() for line in criteria), set(named), errors


def reference_errors(checks, change, before, after, route, *, published=None):
    """Resolve extra regression references in the same projection as route coverage."""
    index, previous = SourceIndex(after), SourceIndex(before)
    # A retirement can be justified by 'removed' or by a surviving test step.
    # Never trust a label in the route to waive a missing clause.
    # In a release, only this package's own publication can justify a
    # retirement. Live references always resolve in the final tree.
    own_after = after if published is None else published
    publication_errors = []
    changes = clause_changes(before, own_after, publication_errors if published is not None else None)
    mappings = list(rows(route, "Покрытие норм"))
    removed = {row[0] for row in mappings if changes.get(row[0]) == "removed"}
    deleted = {p.rsplit("/", 1)[-1][:-3] for p in before.keys() - own_after.keys() if p.endswith(".md")}
    # Older changes have free-form §8 checklists. Only explicitly labelled
    # acceptance outcomes can be compared mechanically, not housekeeping items.
    has_criteria, named, errors = acceptance_criteria(change)
    if published is not None:
        # An older parser may have accepted a bare owner while missing a
        # changed clause. Only this package's snapshot can create obligations.
        mapped = {row[0] for row in mappings if len(row) in (3, 4) and substantive(row[2])}
        errors.extend(publication_errors)
        errors.extend(f"{key}: missing published clause in route-run / Покрытие норм"
                      for key in sorted(changes.keys() - mapped))
    for row in mappings:
        if len(row) >= 2 and row[1] == "removed" and row[0] not in removed:
            errors.append(f"{row[0]}: expected removed in this package, found {changes.get(row[0], 'unchanged')}")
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
                (previous if ref in deleted else index).active_source(ref)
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


VERDICT_TOKEN = re.compile(
    r"\b(?:PASS(?:ED)?|OK|FAIL(?:ED)?|SUCCESS|OBSERVED|N/A|ОК|ПРОЙДЕН[АОЫ]?|УСПЕХ|[a-f0-9]{64})\b"
    r"|https?://\S+", re.I)
XML_EMPTY = re.compile(
    r"""<[a-zA-Z_][\w.:-]*(?:\s+[\w.:-]+\s*=\s*(?:"[^"]*"|'[^']*'))*\s*/>""")


def _explanation(value):
    # Raw HTML was rejected when reading the cell. A visible XML payload
    # in code is data, unlike a template placeholder such as <факт>.
    if XML_EMPTY.match(value) or re.match(r"<([a-zA-Z_][\w.:-]*)(?:\s[^>]*)?>.+?</\1>", value):
        return True
    # Neither repeating a verdict nor separating the verdicts with <br>
    # turns them into an observation. Ignore bare URLs and revision hashes.
    return substantive(VERDICT_TOKEN.sub(" ", value), outcome=True)


def check_review(body, required):
    """The report contains human decisions. The comparison itself stays derived."""
    document = Document(body)
    title = "вычитка оснований"
    seen = set()
    for address, revision, verdict, reason in table(document, sections(document, title).get(title, []), REVIEW):
        require(address in required and address not in seen, f"Unexpected or duplicate review: {address}")
        require(revision == required[address], f"Stale review: {address}")
        require(verdict == "PASS" and _explanation(report_cell(reason, document.env).prose),
                f"Explain the review decision: {address}")
        seen.add(address)
    require(seen == required.keys(), f"Missing ## Вычитка оснований: {sorted(required.keys() - seen)}")


def _measurement(value: str) -> str | None:
    """Read the entire decimal, including a Russian decimal comma, or fail closed."""
    if value.count("elapsed_s") != 1:
        return None
    match = re.search(r"(?:^|[\s;,])elapsed_s=([0-9]+(?:[.,][0-9]+)?)(?=$|;|\s|[.,]\s|\.$)", value)
    if not match:
        return None
    suffix = value[match.end():]
    if re.match(r"\s*(?:[.,]\s*)?\d", suffix):
        # A complete fraction followed by a sentence or a second named
        # quantity is unambiguous. A detached digit ("5, 9") is not.
        quantity = r"\d+(?:\s+[^\W\d_]|\s*[%‰](?=$|[\s.,;:!?])|[-‑–][^\W\d_]+\b)"
        if match[1].isdigit() or not re.match(r"[.,]\s+" + quantity, suffix):
            return None
    return match[1]


def _check_facts(document, facts, outcomes, route):
    """Keep the plan verdict consistent with each named observation of that check."""
    title = "факты наблюдений"
    expected = {(name, address) for address, item in facts.items() for name in item["checks"]}
    seen = set()
    origin = {"implementation": "исполнение", "spec-only": "сверка"}.get(route)
    for line, row in table(document, sections(document, title).get(title, []), FACTS, located=True):
        name, address, source, result, fact = row
        pair = (name, address)
        require(pair in expected and pair not in seen, f"Unexpected or duplicate observation: {pair}")
        cell = report_cell(fact, document.env)
        where = f"implementation-verification.md line {line}: {pair}"
        require(source == origin and _explanation(cell.prose),
                f"{where}: expected {origin} and actual evidence. Describe the observed result.")
        allowed = {"PASS": ("PASS",), "FAIL": ("PASS", "FAIL"), "OBSERVED": ("OBSERVED",)}
        require(result in allowed[outcomes[name]], f"{pair}: {result} contradicts {outcomes[name]}")
        deadlines = facts[address]["deadlines"]
        if deadlines and route == "implementation" and result == "PASS":
            # Only a typed deadline has a machine-comparable bound. The
            # verifier still checks the cause, event identity and evidence.
            # A link must neither supply a measurement nor hide its fractional part.
            elapsed = _measurement(cell.prose)
            require(elapsed is not None and elapsed == _measurement(cell.visible)
                    and Decimal(elapsed.replace(",", ".")) <= min(deadlines.values()),
                    f"{where}: expected elapsed_s within {deadlines}. Use a single value like elapsed_s=4.25.")
        seen.add(pair)
    require(expected == seen, f"Missing ## Факты наблюдений: {sorted(expected - seen)}")


def check_results(body, checks, change=None, *, facts=None, route=None):
    """Positive verification, including code N/A, needs evidence for the plan."""
    required = {ref for row in checks.values() for ref in row.basis if re.fullmatch(r"A[0-9]+", ref)}
    if change is not None:
        _, named, errors = acceptance_criteria(change)
        require(not errors, "\n".join(errors))
        required.update(named)
    seen, confirmed, failures, defects = {}, set(), {}, []
    results = "результаты тест-плана"
    document = Document(body)
    for name, result, evidence in table(document, sections(document, results).get(results, []), RESULTS):
        require(name in checks and name not in seen, f"Unknown or duplicate test-plan result: {name}")
        seen[name] = result
        allowed = {"блокер": ("PASS",), "важное": ("PASS", "FAIL"), "наблюдение": ("OBSERVED",)}
        require(result in allowed[checks[name].level], f"{name}: cannot accept {result} for {checks[name].level}")
        # A precise link to a run is an allowed legacy receipt. Per-observation
        # facts and review decisions below still need an explicit explanation.
        cell = report_cell(evidence, document.env)
        require((cell.receipt and cell.visible) or re.fullmatch(ISSUE_URL, cell.visible) or _explanation(cell.prose),
                f"{name}: provide test-plan evidence")
        if result == "PASS":
            confirmed.update(checks[name].basis)
        elif result == "FAIL":
            if criteria := required.intersection(checks[name].basis):
                failures[name] = sorted(criteria)
            fact, references = DEFECT.subn("", evidence)
            fact = inline_text(fact, document.env, omit_links=True)
            fact = re.sub(rf"{ISSUE_URL}|(?<!\w){ISSUE}(?!\w)", "", fact)
            if not references or not substantive(fact, outcome=True):
                defects.append(name)
    require(seen.keys() == checks.keys(), f"Missing test-plan results: {sorted(checks.keys() - seen.keys())}")
    missing = (required - confirmed).union(*failures.values())
    require(not missing, f"Missing PASS for change.md §8: {sorted(missing)}"
            + (f", failed variants: {failures}" if failures else ""))
    require(not defects, f"Important checks require an observation and defect reference (дефект BUG-42): {defects}")
    _check_facts(document, facts or {}, seen, route)
