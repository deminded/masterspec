"""Check changed normative clauses and their step-level evidence in projected specifications."""
from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import NamedTuple

from change_projection import h2_title, visible_body_lines


Snapshot = dict[str, bytes]
SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
STEP_ID = r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*"
STEP = re.compile(rf"(tc-(?:acc|int)-{SLUG})#({STEP_ID})")
ANCHOR = re.compile(r"<!--[ \t]*step:([a-z][a-z0-9-]*)[ \t]*-->")
IDENTIFIER = r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*"
FAULT = rf"tc-flt-{SLUG}/FLT-[A-Z0-9]+(?:-[A-Z0-9]+)*"
ARROW = r"(?:->|→)\s*`?"
CLAUSE = (rf"(?:fn-{SLUG}#(?:AC-{IDENTIFIER}|A[0-9]+)|nfr-{SLUG}#NFR-{IDENTIFIER}|"
          rf"rules-{SLUG}#R-{IDENTIFIER}|alg-{SLUG}#rule-[0-9]+|scn-{SLUG}#branch-[0-9]+)")
# Only sentence punctuation may follow an address before a token boundary.
END = r"(?=[\x60*.,;:!?)…»\]}]*(?:\s|$|\|))"
EVIDENCE = re.compile(rf"{ARROW}({CLAUSE}|{FAULT}){END}")
REFERENCE = re.compile(rf"{ARROW}([^\s|]+)")
BDD = re.compile(r"^[-+*]\s+(?:Дано|Когда|Тогда|Если|И|Given|When|Then|And)\b\s*:?\s*", re.I)
DECORATION = " \r\n\t*_.,;:!?|#()[]{}—–-…«»“”\"'~"
GENERIC_RESULT = re.compile(r"(?:(?:всё|все|система) )?(?:(?:работает|обработано) )?"
                            r"(?:успешно|корректно|как ожидается|как ожидалось|корректный результат)", re.I)
TC_DIRS = ("01-requirements/08-test-cases/", "02-specifications/08-test-cases/")


def _plain(text: str) -> str:
    return text.replace("**", "").replace("__", "").replace("`", "").strip()


def bad_references(text: str):
    """Keep malformed evidence visible even in a case where evidence is optional."""
    for token in REFERENCE.finditer(text):
        if ("#" in token[1] or re.match(r"tc-flt-.*/", token[1], re.I)) and not EVIDENCE.match(text, token.start()):
            yield token[1]


def substantive(text: str, *, allow_na: bool = False, outcome: bool = False) -> bool:
    """A reference, Markdown decoration or a placeholder is not a statement."""
    value = re.sub(rf"{ARROW}[a-z]+-[a-z0-9-]+[^\s|]*", "", text, flags=re.I)
    value = _plain(value).strip(DECORATION)
    if allow_na:
        value = re.sub(r"^N/A\s*[—–:-]\s*", "", value, flags=re.I)
    if outcome and GENERIC_RESULT.fullmatch(value):
        return False
    if not any(c.isalnum() for c in value) or re.fullmatch(r"(и|или|and|or)", value, re.I):
        return False
    return not re.match(
        r"^(?:<[^>]+>|(?:N/A|TODO|TC-TODO|MIGRATE-TODO|TBD|OPEN|DEFERRED|placeholder)\b)", value, re.I)


def clauses(slug: str, data: bytes, *, reject_duplicates: bool = False) -> dict[str, str]:
    """Track definitions, including wrapped lines, rather than incidental mentions of IDs."""
    kind = slug.split("-", 1)[0]
    parts = {}
    section = current = None
    clause_level = indent = 0
    paragraph_break = False
    for line in visible_body_lines(data.decode("utf-8-sig")):
        if not line.strip():
            paragraph_break = True
            continue
        if title := h2_title(line):
            section = re.sub(r"^\d+[.)]\s+", "", _plain(title)).casefold()
            current = None
        item = re.sub(r"^(?:(?:#{1,6}|[-+*])\s+|\|\s*)", "", _plain(line))
        clause = None
        if kind == "alg" and section == "правила":
            if match := re.match(r"^(\d+)[.)](?:\s+|$)", item):
                clause = "rule-" + match[1]
        elif kind == "scn" and section == "ветвления":
            if match := re.match(r"^(?:[ВB](\d+)\b|(\d+)[.)](?:\s+|$))", item):
                clause = "branch-" + (match[1] or match[2])
        elif kind in ("rules", "nfr") or (kind == "fn" and section and re.fullmatch(
                r"(?:критерии при[её]мки|acceptance(?: criteria)?)(?:\s+\(ac\))?", section)):
            prefix = {"rules": "R", "nfr": "NFR", "fn": "AC"}[kind]
            id_pattern = prefix + "-" + IDENTIFIER + (r"|A[0-9]+" if kind == "fn" else "")
            item = re.sub(r"^\d+[.)]\s+", "", item)
            if match := re.match(rf"^({id_pattern})(?=\s|[:|—–]|\.(?:\s|$)|$)", item):
                clause = match[1]
        heading = re.match(r"^ {0,3}(#{1,6})\s", line)
        if clause:
            current = slug + "#" + clause
            if reject_duplicates and current in parts:
                raise ValueError(f"ambiguous clause: {current}")
            # Keep the statement separate from its ID so an empty definition
            # stays visible in the matrix without being counted as evidence.
            statement = re.sub(r"^\s*(?:[:|—–-]|\.(?!\.))?\s*", "", item[match.end():])
            parts.setdefault(current, []).append(statement)
            clause_level = len(heading[1]) if heading else 0
            indent = len(line) - len(line.lstrip())
            paragraph_break = False
            continue
        elif heading and (not clause_level or len(heading[1]) <= clause_level):
            current = None
        elif current and not clause_level and len(line) - len(line.lstrip()) <= indent:
            # Markdown permits wrapping an existing paragraph without indent.
            # A sibling list item or paragraph cannot fill an empty definition.
            sibling = re.match(r"^(?:[-+*]\s+|\d+[.)]\s+|[|>])", _plain(line))
            if not BDD.match(_plain(line)) and (paragraph_break or sibling or not parts[current][-1]):
                current = None
        if current:
            parts[current].append(line)
        paragraph_break = False
    return {key: "\n".join(" ".join(line.split()) for line in lines if line.strip()) for key, lines in parts.items()}


def definition_error(key: str, statement: str) -> str | None:
    # A placeholder on the first line cannot be rescued by a later note.
    kind = "acceptance criterion" if key.startswith("fn-") else "clause"
    message = f"incomplete {kind}: {key}"
    if not substantive(statement.partition("\n")[0]):
        return message
    for line in map(_plain, statement.splitlines()):
        if (match := BDD.match(line)) and not substantive(line[match.end():]):
            return message
    return None


def _changes(baseline: Snapshot, after: Snapshot, errors: list[str] | None = None) -> dict[str, str]:
    """Whole-artifact deletions use the separate §2.3 removal review."""
    changes = {}
    for path, data in after.items():
        slug = PurePosixPath(path).stem
        if (not path.endswith(".md") or not slug.startswith(("alg-", "fn-", "scn-", "rules-", "nfr-"))
                or baseline.get(path) == data):
            continue
        old = clauses(slug, baseline.get(path, b""))
        new = clauses(slug, data)
        for key in old.keys() | new.keys():
            if old.get(key) != new.get(key):
                changes[key] = "removed" if key not in new else "added" if key not in old else "modified"
                if errors is not None and key in new and (error := definition_error(key, new[key])):
                    errors.append(error)
    return changes


def coverage_keys(baseline: Snapshot, after: Snapshot) -> list[str]:
    return sorted(_changes(baseline, after))


def _test_case(after: Snapshot, slug: str) -> str:
    directory = TC_DIRS[0] if slug.startswith("tc-acc-") else TC_DIRS[1]
    path = directory + slug + ".md"
    if path not in after:
        raise ValueError(f"{slug}: missing test case in {directory}")
    return after[path].decode("utf-8-sig")


class Action(NamedTuple):
    line: int
    anchors: list[str]
    block: str


def actions(text: str):
    """Keep source offsets for migration. Only visible numbered actions are steps."""
    original = text.splitlines()
    lines = visible_body_lines(text)
    in_steps = False
    for index, line in enumerate(lines):
        if title := h2_title(line):
            in_steps = title == "Шаги выполнения"
        if in_steps and re.match(r"^\s*\d+\.\s+\*\*Действие:\*\*", line):
            end = next((i for i in range(index + 1, len(lines))
                        if re.match(r"^\s*(?:\d+\.|#{1,6})\s+", lines[i])), len(lines))
            yield Action(index, ANCHOR.findall(original[index]), "\n".join(lines[index:end]))


def step_fields(block: str) -> tuple[str, str, str]:
    if any(block.count(f"**{label}:**") != 1 for label in ("Действие", "Тестовые данные", "Ожидаемый результат")):
        raise ValueError("step needs an action, test data and an expected result exactly once")
    fields = re.fullmatch(r"\s*\d+\.\s+\*\*Действие:\*\*(.*?)\n[ \t]*"
                          r"\*\*Тестовые данные:\*\*(.*?)\n[ \t]*"
                          r"\*\*Ожидаемый результат:\*\*(.*)", block, flags=re.S)
    if not fields or not substantive(fields[1]) or not substantive(fields[2], allow_na=True):
        raise ValueError("step needs an action, test data and an expected result")
    if invalid := list(bad_references(block)):
        raise ValueError(f"invalid reference: {', '.join(invalid)}")
    if not substantive(fields[3], outcome=True):
        raise ValueError("missing, generic or reference-only text is not an observable result")
    return fields[1].strip(), fields[2].strip(), fields[3].strip()


def _step(after: Snapshot, link: str) -> str:
    target = STEP.fullmatch(link)
    if not target:
        raise ValueError("expected tc-int-<slug>#<id> or tc-acc-<slug>#<id>")
    matches = [a for a in actions(_test_case(after, target[1])) if target[2] in a.anchors]
    if len(matches) != 1:
        raise ValueError(f"expected exactly one anchored action in Шаги выполнения, found {len(matches)}")
    if len(matches[0].anchors) != 1:
        raise ValueError("expected one stable ID per action")
    step_fields(matches[0].block)
    return matches[0].block


def check_step(after: Snapshot, link: str) -> list[str]:
    """Shared resolver for review and code tests. Only check the named step."""
    try:
        _step(after, link)
    except ValueError as exc:
        return [f"{link}: {exc}"]
    return []


def rows(text: str, section: str):
    active = False
    for line in visible_body_lines(text):
        if title := h2_title(line):
            active = title.casefold() == section.casefold()
        line = line.strip()
        if active and line.startswith("|") and line.endswith("|"):
            cells = [cell.strip().strip("`") for cell in re.split(r"(?<!\\)\|", line)[1:-1]]
            if any(cells) and cells[0] not in ("Пункт", "Сосед", "fault-id") and not re.fullmatch(r":?-+:?", cells[0]):
                yield cells


def fault_sources(after: Snapshot, ref: str, tc: str) -> list[str]:
    slug, fault = ref.split("/")
    matches = [row for row in rows(_test_case(after, slug), "Матрица отказов") if row[0] == fault]
    if (len(matches) != 1 or len(matches[0]) != 8 or matches[0][6] != "feasible" or not tc.startswith("tc-int-")
            or not re.search(rf"{ARROW}{re.escape(tc)}{END}", matches[0][-1])):
        raise ValueError(f"{ref}: expected one feasible fault row linked back to {tc}")
    result, basis = matches[0][4:6]
    if not substantive(result, outcome=True):
        raise ValueError(f"{ref}: missing observable fault outcome")
    sources = re.findall(rf"{ARROW}((?:scn|alg|api)-{SLUG}(?:[#/][a-zA-Z0-9][a-zA-Z0-9_.-]*?)?){END}", basis)
    if not sources or list(bad_references(basis)):
        raise ValueError(f"{ref}: expected a fault outcome source in scn, alg or api")
    return sources


def _fault_links(after: Snapshot, link: str, declared: str) -> set[str]:
    """An FLT mention in a case header is not evidence for a particular action."""
    block = _step(after, link)
    refs = {ref for ref in EVIDENCE.findall(block) if ref.startswith("tc-flt-")}
    if declared not in ("", "—", "-") and declared not in refs:
        raise ValueError(f"{declared}: missing fault reference on the linked step")
    for ref in sorted(refs):
        for source in fault_sources(after, ref, link.split("#")[0]):
            owner = re.split("[#/]", source)[0]
            if not any(path.endswith("/" + owner + ".md") for path in after):
                raise ValueError(f"{ref}: missing fault outcome source: {source}")
    return {ref.split("/")[0] for ref in refs}


def check_coverage(baseline: Snapshot, after: Snapshot, route_text: str) -> list[str]:
    """Validate structural evidence. Reviewing whether the oracle matches remains a separate axis."""
    errors = []
    changes = _changes(baseline, after, errors)
    covered, named = set(), set()
    for row in rows(route_text, "Покрытие норм"):
        if len(row) not in (3, 4) or row[0] not in changes or not substantive(row[2]):
            errors.append(f"Покрытие норм: invalid, unexplained or stale mapping: {row}")
            continue
        key, link = row[:2]
        fault = row[3] if len(row) == 4 else ""
        if link in ("editorial", "removed"):
            kind = "modified" if link == "editorial" else "removed"
            if changes[key] != kind or fault not in ("", "-", "—"):
                errors.append(f"{key}: {link} cannot account for this {changes[key]} clause or fault")
            else:
                covered.add(key)
            continue
        try:
            named.update(_fault_links(after, link, fault))
            named.add(link.split("#")[0])
            covered.add(key)
        except ValueError as exc:
            errors.append(f"{key} → {link}: {exc}")
    for key in sorted(changes.keys() - covered):
        kind = "changed" if changes[key] == "modified" else changes[key]
        errors.append(f"{key}: {kind} clause has no test step in route-run / Покрытие норм")

    sources = {key.split("#")[0] for key in changes}
    if sources:
        for row in rows(route_text, "Scope-fence"):
            if len(row) == 2 and substantive(row[1]):
                named.add(row[0])
        for path, data in sorted(after.items()):
            if not path.startswith(TC_DIRS) or not path.endswith(".md") or data != baseline.get(path):
                continue
            case = PurePosixPath(path).stem
            if (case in named or not case.startswith(("tc-acc-", "tc-int-", "tc-flt-"))
                    or not any(slug.encode() in data for slug in sources)):
                continue
            text = "\n".join(visible_body_lines(data.decode("utf-8-sig")))
            touched = sources.intersection(re.findall(rf"{ARROW}({SLUG})(?![\w-])", text))
            if touched:
                errors.append(f"{case}: missing Scope-fence verdict for {sorted(touched)}")
    return errors
