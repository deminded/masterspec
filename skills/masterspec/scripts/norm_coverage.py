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
FAULT = rf"tc-flt-{SLUG}/FLT-[A-Z0-9-]+"
ARROW = r"(?:->|→)\s*`?"
TC_DIRS = ("01-requirements/08-test-cases/", "02-specifications/08-test-cases/")


def _plain(text: str) -> str:
    return text.replace("**", "").replace("__", "").replace("`", "").strip()


def clauses(slug: str, data: bytes, *, reject_duplicates: bool = False) -> dict[str, str]:
    """Track definitions, including wrapped lines, rather than incidental mentions of IDs."""
    kind = slug.split("-", 1)[0]
    parts = {}
    section = current = None
    paragraph_break = False
    clause_level = 0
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
            if match := re.match(r"^(\d+)[.)]\s+", item):
                clause = "rule-" + match[1]
        elif kind == "scn" and section == "ветвления":
            if match := re.match(r"^(?:[ВB](\d+)\b|(\d+)[.)]\s+)", item):
                clause = "branch-" + (match[1] or match[2])
        elif kind in ("rules", "nfr") or (kind == "fn" and section and re.fullmatch(
                r"(?:критерии при[её]мки|acceptance(?: criteria)?)(?:\s+\(ac\))?", section)):
            prefix = {"rules": "R", "nfr": "NFR", "fn": "AC"}[kind]
            id_pattern = prefix + r"-[A-Za-z0-9-]+" + (r"|A[0-9]+" if kind == "fn" else "")
            item = re.sub(r"^\d+[.)]\s+", "", item)
            if match := re.match(rf"^({id_pattern})(?=\s|[:.|—–]|$)", item):
                clause = match[1]
        heading = re.match(r"^ {0,3}(#{1,6})\s", line)
        if clause:
            current = slug + "#" + clause
            if reject_duplicates and current in parts:
                raise ValueError(f"ambiguous clause: {current}")
            parts.setdefault(current, [])
            clause_level = len(heading[1]) if heading else 0
        elif heading and (not clause_level or len(heading[1]) <= clause_level):
            current = None
        elif not clause_level and (line.startswith("|") or (paragraph_break and re.match(r"^[^\s*+-]", line))):
            current = None
        if current:
            parts[current].append(line)
        paragraph_break = False
    return {key: " ".join(" ".join(lines).split()) for key, lines in parts.items()}


def _changes(baseline: Snapshot, after: Snapshot) -> dict[str, str]:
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
    return changes


def coverage_keys(baseline: Snapshot, after: Snapshot) -> list[str]:
    return sorted(_changes(baseline, after))


def _substantive(text: str) -> bool:
    value = re.sub(rf"{ARROW}{FAULT}`?|<[^>]+>", "", text).strip(" -*.\t\n…—:")
    return bool(value) and value.upper() not in ("N/A", "TODO", "TBD", "OPEN", "DEFERRED")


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
    if not fields or not all(_substantive(field.strip()) for field in fields.groups()):
        raise ValueError("step needs an action, test data and an expected result")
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


def fault_owner(after: Snapshot, ref: str, tc: str) -> str:
    slug, fault = ref.split("/")
    matches = [row for row in rows(_test_case(after, slug), "Матрица отказов") if row[0] == fault]
    if (len(matches) != 1 or len(matches[0]) != 8 or matches[0][6] != "feasible" or not tc.startswith("tc-int-")
            or not re.search(rf"{ARROW}{re.escape(tc)}(?![\w-])", matches[0][-1])):
        raise ValueError(f"{ref}: expected one feasible fault row linked back to {tc}")
    return slug


def _fault_links(after: Snapshot, link: str, declared: str) -> set[str]:
    """An FLT mention in a case header is not evidence for a particular action."""
    block = _step(after, link)
    refs = set(re.findall(rf"{ARROW}({FAULT})(?![\w-])", block))
    if declared not in ("", "—", "-") and declared not in refs:
        raise ValueError(f"{declared}: missing fault reference on the linked step")
    return {fault_owner(after, ref, link.split("#")[0]) for ref in sorted(refs)}


def check_coverage(baseline: Snapshot, after: Snapshot, route_text: str) -> list[str]:
    """Validate structural evidence. Reviewing whether the oracle matches remains a separate axis."""
    errors = []
    changes = _changes(baseline, after)
    covered, named = set(), set()
    for row in rows(route_text, "Покрытие норм"):
        if len(row) not in (3, 4) or row[0] not in changes or not _substantive(row[2]):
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
            if len(row) == 2 and _substantive(row[1]):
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
