"""Versioned short observations, one source coordinate and one set of bases per result."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
import re

from case_yaml import mapping
from change_projection import body_start, header_text, require
from evidence_markdown import Document, parser


SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
STEP_ID = r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*"
IDENTIFIER = r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*"
FAULT = rf"tc-flt-{SLUG}/FLT-[A-Z0-9]+(?:-[A-Z0-9]+)*"
# A Markdown soft wrap is folded by the inline reader. Never cross hard
# breaks, list items, paragraphs or cells to assemble a new reference.
# All Unicode space separators, but never a newline or a structural break.
ARROW = r"(?:->|→)[ \t\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]*`?"
CLAUSE = (rf"(?:fn-{SLUG}#(?:AC-{IDENTIFIER}|A[0-9]+)|nfr-{SLUG}#NFR-{IDENTIFIER}|"
          rf"rules-{SLUG}#R-{IDENTIFIER}|alg-{SLUG}#rule-[0-9]+|scn-{SLUG}#branch-[0-9]+)")
DECORATION = " \r\n\t*_.,;:!?|#()[]{}—–-…«»„“”‘’\"'~"
GENERIC_RESULT = re.compile(r"\b(?:(?:всё|все|система)\s+)?(?:(?:работает|обработано)\s+)?"
                            r"(?:успешно|корректно|как\s+ожидается|как\s+ожидалось|корректный\s+результат)\b", re.I)
OPEN_RESULT = re.compile(r"\b(?:TODO|TC-TODO|MIGRATE-TODO|TBD|OPEN|DEFERRED|placeholder)\b", re.I)
VERDICT_TOKEN = re.compile(
    r"\b(?:PASS(?:ED)?|OK|FAIL(?:ED)?|SUCCESS|OBSERVED|N/A|ОК|ПРОЙДЕН[АОЫ]?|УСПЕХ|[a-f0-9]{64})\b"
    r"|https?://\S+", re.I)
OPEN_VALUE = re.compile(r'\b(?:статус(?:а|е|ом|у)?|состояни[еяию]|status|state)\b'
                        r'[ \t]*(?:[:=—][ \t]*)?["«„“‘`\x27]?OPEN\b', re.I)


def pending_result(value: str) -> bool:
    """OPEN is a possible business value only when a state field names it."""
    return bool(OPEN_RESULT.search(OPEN_VALUE.sub("status", value)))


def plain(text: str) -> str:
    return text.replace("**", "").replace("__", "").replace("`", "").strip()


def substantive(text: str, *, allow_na: bool = False, outcome: bool = False) -> bool:
    """A reference, Markdown decoration or a placeholder is not a statement."""
    value = re.sub(rf"{ARROW}[a-z]+-[a-z0-9-]+[^\s|]*", "", text, flags=re.I)
    value = plain(value).strip(DECORATION)
    if allow_na:
        value = re.sub(r"^N/A\s*[—–:-]\s*", "", value, flags=re.I)
    if outcome:
        if pending_result(value):
            return False
        # A series of stock phrases joined by punctuation is still empty.
        value = GENERIC_RESULT.sub(" ", value)
        value = re.sub(r"\b(?:и|или|and|or)\b", " ", value, flags=re.I).strip(DECORATION)
    if not any(c.isalnum() for c in value) or re.fullmatch(r"(и|или|and|or)", value, re.I):
        return False
    return not re.match(
        r"^(?:<[^>]+>|(?:N/A|TODO|TC-TODO|MIGRATE-TODO|TBD|OPEN|DEFERRED|placeholder)\b)", value, re.I)


@dataclass(frozen=True)
class Observation:
    id: str
    expect: str
    refs: tuple[str, ...]
    depends_on: tuple[str, ...]
    line: int  # one-based, deliberately not part of semantic identity


@dataclass(frozen=True)
class Step:
    id: str
    action: str
    data: str
    observations: tuple[Observation, ...]
    line: int

    @property
    def references(self) -> set[str]:
        return {key for obs in self.observations for key in obs.refs}

    def order(self) -> tuple[str, ...]:
        """Dependency order is independent of the order of the list in Markdown."""
        graph = {o.id: o.depends_on for o in self.observations}
        for o in self.observations:
            missing = set(o.depends_on) - graph.keys()
            require(not missing, f"line {o.line}: {self.id}/{o.id}: unknown dependencies {sorted(missing)}")
        try:
            return tuple(TopologicalSorter(graph).static_order())
        except CycleError as exc:
            raise ValueError(f"line {self.line}: {self.id}: dependency cycle {exc.args[1]}") from exc


@contextmanager
def source_location(path):
    """Keep the original file alongside line numbers from a snapshot reader."""
    try:
        yield
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc


def profile(text: str, owner: str | None = None) -> str | None:
    header = header_text(text)
    if not header:
        return None
    key_lines = {}
    meta = mapping(header, key_lines=key_lines, line_offset=1)
    if "evidence" not in meta:
        return None
    line = key_lines["evidence"]
    require(meta["evidence"] == "md-v1", f"line {line}: unsupported evidence profile: {meta['evidence']!r}")
    if owner:
        require(meta.get("slug") == owner,
                f"line {key_lines.get('slug', 1)}: {owner}: evidence slug does not match path")
    return "md-v1"


def render_deadline(seconds: int) -> str:
    return f"deadline_s: {seconds}"


def render_observation(name, expect, refs, depends_on):
    tail = " (зависит от " + ", ".join(depends_on) + ")" if depends_on else ""
    return f"- {name}{tail}: {expect} -> " + (" -> ".join(refs) if refs else "—")


def render_step(action, data, observations):
    return f"Действие: {action}\n\nДанные: {data}\n\n" + "\n".join(observations)


def _canonical(source, start, raw, payload):
    """Compare the actual UTF-8 block. The section editor preserves the heading gap
    and the document's newline style. Blank lines between sections are outside it.
    """
    heading = source[start - 1]
    newline = "\r\n" if heading.endswith("\r\n") else "\n"
    gap = "\n" * (raw[0][0] - start)
    expected = (heading.rstrip("\r\n") + gap + payload).replace("\n", newline)
    actual = "".join(source[start - 1:raw[-1][0]]).removesuffix(newline)
    if actual.encode() != expected.encode():
        line = next((i for i, (a, b) in enumerate(zip(actual.splitlines(True), expected.splitlines(True)), start)
                     if a != b), start)
        raise ValueError(f"md-v1 line {line}: noncanonical block. Rewrite with the md-v1 template or editor.")


def _blocks(document: Document, title: str, pattern: str, *, old_spacing=False):
    """Contiguous H2 blocks. No fallback to a different profile or a hidden heading."""
    lines = document.source.splitlines()
    sections = list(document.sections)
    seen = set()
    closed = False
    owned = set()
    for start, end in zip(sections, [*sections[1:], len(lines)]):
        name = document.sections[start]
        where = f"md-v1 line {start + 1}"
        require(name != "Шаги выполнения", f"{where}: legacy steps in an md-v1 document")
        if not re.match(rf"^{title}(?:\s|$)", name):
            if name in ("Постусловия", "Связи"):
                closed = True
            elif seen and not closed:
                raise ValueError(f"{where}: unexpected section {name!r} in {title}")
            continue
        require(not closed, f"{where}: {title} after postconditions or links")
        match = re.fullmatch(rf"## {title} ({pattern})", lines[start])
        require(match and lines[start] == "## " + name, f"{where}: expected ## {title} <id>")
        key = match[1]
        require(key not in seen, f"{where}: duplicate {title} {key}")
        seen.add(key)
        owned.update(range(start, end))
        raw = [(i + 1, lines[i]) for i in range(start + 1, end) if lines[i]]
        require(raw, f"{where}: empty {title} {key}")
        require(old_spacing or raw[0][0] <= start + 3, f"md-v1 line {start + 3}: extra blank line after {title} {key}")
        yield key, start + 1, raw
    # A misplaced item must not silently disappear at a section boundary.
    # Ordinary explanatory prose and links outside the blocks carry no evidence.
    marker = (r"(?:Действие:|Данные:|- [a-z0-9-]+(?: \(зависит от [^)]+\))?: .* -> )"
              if title == "Шаг" else r"deadline_s:")
    first = next((i for i in range(body_start(lines), len(lines)) if lines[i].strip()), None)
    for i, line in enumerate(lines):
        # tpl-nfr.md uses a document H1 distinct from an addressed H2.
        # Do not exempt a misplaced rule ID, a field, or a later heading.
        if (title == "НФТ" and i == first and document.headings.get(i) == 1
                and re.fullmatch(r"# НФТ(?:: \S.*)?", line)
                and not re.search(r"NFR-|deadline_s\s*:", line, re.I)):
            continue
        if i not in owned and re.match(rf"^[ \t>]*(?:#{{1,6}}\s+(?i:{title})\b|{marker})", line):
            raise ValueError(f"md-v1 line {i + 1}: orphaned {title} field or heading. Use ## {title} <id>")
    require(seen, f"md-v1: missing top-level ## {title} <id>")


ITEM = rf"- ({STEP_ID})(?: \(зависит от ({STEP_ID}(?:, {STEP_ID})*)\))?:"
OBSERVATION = re.compile(ITEM + r" (.+)")
# The reader accepts exactly ITEM. The guard must also catch a marker damaged
# while pasting two lines together, even when spaces or a colon moved.
# The forbidden *start* of a pasted item is deliberately wider than STEP_ID.
# An invalid name or a typographic bullet must not turn a second field into prose.
BULLET = r"[-+*•‣·‐‑‒–—−]"
FIELD_MARKER = re.compile(
    r"(?:\b(?i:Действие|Данные)|(?<=[a-zа-яё0-9])(?:Действие|Данные))\s*:"
    rf"|(?:(?<!\w){BULLET}\s*|{BULLET}\s+)[\w.-]+\s*(?:\([^)]*\)\s*)?[:：]")
ADDRESS = re.compile(rf"{CLAUSE}|{FAULT}")
PRIOR_MARKER = re.compile(
    rf"(?:Действие|Данные)\s*:|(?:[-+*]\s+|(?<![a-z0-9])-){STEP_ID}\s*(?:\([^)]*\)\s*)?:", re.I)


def _literal(value: str, line: int, *, data=False, outcome=False, prior=False):
    require(not FIELD_MARKER.search(value) or prior and not PRIOR_MARKER.search(value),
            f"md-v1 line {line}: start each field or observation on its own line. "
            "Rewrite with the md-v1 template or editor.")
    tokens = parser().parseInline(value)[0].children
    statement = VERDICT_TOKEN.sub(" ", value) if outcome and not prior else value
    require(value == value.strip() and not re.search(r"->|→|[`\\\x00-\x1f\x7f]", value)
            and all(token.type == "text" for token in tokens)
            and "".join(token.content for token in tokens) == value
            and substantive(statement, allow_na=data, outcome=outcome),
            f"md-v1 line {line}: expected one plain, non-placeholder value")
    return value


def steps(document: Document, *, old_spacing=False) -> tuple[Step, ...]:
    # Only the baseline may retain extra blank lines and previously legal
    # literal text. Never reconstruct an ID or split a pasted sentence.
    def separated(first, second):
        return second >= first + 2 if old_spacing else second == first + 2

    result = []
    source = document.source.splitlines(keepends=True)
    for key, start, raw in _blocks(document, "Шаг", STEP_ID, old_spacing=old_spacing):
        require(len(raw) >= 3, f"md-v1 line {start}: {key} needs action, data and observations")
        (a, verb), (d, inputs) = raw[:2]
        require(verb.startswith("Действие: "), f"md-v1 line {a}: expected Действие")
        require(inputs.startswith("Данные: ") and separated(a, d),
                f"md-v1 line {d}: expected Данные after exactly one blank line")
        require(separated(d, raw[2][0]), f"md-v1 line {raw[2][0]}: expected one blank line before observations")
        action = _literal(verb.removeprefix("Действие: "), a, prior=old_spacing)
        data = _literal(inputs.removeprefix("Данные: "), d, data=True, prior=old_spacing)
        seen, rendered = {}, []
        for number, line in raw[2:]:
            where = f"md-v1 line {number}: {key}"
            require(old_spacing or number == d + 2 + len(seen), f"{where}: extra blank line between observations")
            match = OBSERVATION.fullmatch(line)
            require(number - 1 in document.list_items and match, f"{where}: expected one visible '- id: result -> basis'")
            local, depends, text = match.groups()
            require(local not in seen, f"{where}: duplicate observation {local}")
            expected, *refs = text.split(" -> ")
            require(refs and (refs == ["—"] or all(ADDRESS.fullmatch(ref) for ref in refs)),
                    f"{where}/{local}: expected full clause or FLT addresses after ->")
            edges = depends.split(", ") if depends else []
            require(len(set(refs)) == len(refs) and len(set(edges)) == len(edges),
                    f"{where}/{local}: duplicate address or dependency")
            _literal(expected, number, outcome=True, prior=old_spacing)
            refs = refs if refs != ["—"] else []
            # Keep display order for writing. Semantic comparisons use sorted addresses.
            rendered.append(render_observation(local, expected, refs, edges))
            seen[local] = Observation(local, expected,
                                      tuple(sorted(refs)), tuple(sorted(edges)), number)
        if not old_spacing:
            _canonical(source, start, raw, render_step(action, data, rendered))
        step = Step(key, action, data, tuple(seen.values()), start)
        require(not step.references or all(o.refs for o in step.observations),
                f"md-v1 line {start}: {key}: move supporting observations to a separate step")
        step.order()
        result.append(step)
    return tuple(result)


def deadlines(document: Document, *, old_spacing=False) -> dict[str, tuple[int, int]]:
    result = {}
    source = document.source.splitlines(keepends=True)
    for key, start, raw in _blocks(document, "НФТ", rf"NFR-{IDENTIFIER}", old_spacing=old_spacing):
        deadline = re.fullmatch(r"deadline_s: ([1-9][0-9]*)", raw[0][1])
        require(len(raw) == 1 and deadline, f"md-v1 line {raw[-1][0]}: {key}: expected one positive deadline_s")
        seconds = int(deadline[1])
        if not old_spacing:
            _canonical(source, start, raw, render_deadline(seconds))
        result[key] = (seconds, raw[0][0])
    return result
