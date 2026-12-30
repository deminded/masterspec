"""Check changed normative clauses and their step-level evidence in projected specifications."""
from __future__ import annotations

from contextlib import contextmanager
import re
from pathlib import PurePosixPath
from typing import NamedTuple
import unicodedata
from xml.etree import ElementTree

from case_yaml import mapping, operations
from change_projection import SCOPE, body_start, declared_review_sidecar, h2_title, header_text
from evidence_markdown import Document, inline_text, parser


Snapshot = dict[str, bytes]
SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
STEP_ID = r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*"
IDENTIFIER = r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*"
FAULT = rf"tc-flt-{SLUG}/FLT-[A-Z0-9]+(?:-[A-Z0-9]+)*"
# A Markdown soft wrap is folded by the inline reader. Never cross hard
# breaks, list items, paragraphs or cells to assemble a new reference.
# All Unicode space separators, but never a newline or a structural break.
ARROW = r"(?:->|→)[ \t\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]*`?"
CLAUSE = (rf"(?:fn-{SLUG}#(?:AC-{IDENTIFIER}|A[0-9]+)|nfr-{SLUG}#NFR-{IDENTIFIER}|"
          rf"rules-{SLUG}#R-{IDENTIFIER}|alg-{SLUG}#rule-[0-9]+|scn-{SLUG}#(?:branch-[0-9]+|transition-[A-Za-z0-9][A-Za-z0-9_-]*))")
DECORATION = " \r\n\t*_.,;:!?|#()[]{}—–-…«»„“”‘’\"'~"
STEP = re.compile(rf"(tc-(?:acc|int)-{SLUG})#({STEP_ID})")
ANCHOR = re.compile(r"<!--[ \t]*step:([a-z][a-z0-9-]*)[ \t]*-->")
# Consume one delimiter together with its ID. A leading "-5" or ".5" in the
# remaining statement is significant, even immediately after a list number.
DELIMITER = r"\s*(?:[:|—]|–(?!\d)|[.-](?=\s|$))\s*"
# Only sentence punctuation may follow an address before a token boundary.
END = r"(?=[\x60*.,;:!?)…»\]}]*(?:\s|$|\|))"
FAULT_SOURCE = re.compile(rf"{ARROW}((?:scn|alg|api|nfr|rules)-{SLUG}(?:[#/][a-zA-Z0-9][a-zA-Z0-9_.-]*?)?){END}")
EVIDENCE = re.compile(rf"{ARROW}({CLAUSE}|{FAULT}){END}")
REFERENCE = re.compile(rf"{ARROW}([^\s|]+)")
BDD = re.compile(r"^[-+*]\s+(?:Дано|Когда|Тогда|Если|И|Given|When|Then|And)\b\s*:?\s*", re.I)
TC_DIRS = ("01-requirements/08-test-cases/", "02-specifications/08-test-cases/")
NORM_PREFIXES = ("alg-", "fn-", "scn-", "rules-", "nfr-")


@contextmanager
def source_location(path):
    """Keep the original file alongside line numbers from a snapshot reader."""
    try:
        yield
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc


# Older packages and the case inventory use the original 4.1 validation.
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


def _plain(text: str) -> str:
    return text.replace("**", "").replace("__", "").replace("`", "").strip()


def substantive(text: str, *, allow_na: bool = False, outcome: bool = False) -> bool:
    """A reference, Markdown decoration or a placeholder is not a statement."""
    value = re.sub(rf"{ARROW}[a-z]+-[a-z0-9-]+[^\s|]*", "", text, flags=re.I)
    value = _plain(value).strip(DECORATION)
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


def bad_references(text: str):
    """Keep malformed evidence visible even in a case where evidence is optional."""
    for token in REFERENCE.finditer(text):
        if ("#" in token[1] or re.match(r"tc-flt-.*/", token[1], re.I)) and not EVIDENCE.match(text, token.start()):
            yield token[1]


LABELS = {
    "rules": rf"R-{IDENTIFIER}", "nfr": rf"NFR-{IDENTIFIER}", "fn": rf"(?:AC-{IDENTIFIER}|A[0-9]+)",
    "alg": r"[0-9]+[.)]", "scn": r"(?:[ВB][0-9]+|[0-9]+[.)])",
}
AC_SECTION = re.compile(r"(?:критерии при[её]мки|acceptance(?: criteria)?)(?:\s+\(ac\))?")


def _clause_item(line: str, kind: str, number: int, *, strict=True) -> str:
    """Read only the first token as a possible label. Preserve literal values byte for byte."""
    item = re.sub(r"^(?:(?:#{1,6}|[-+*])\s+|\|\s*)", "", line.strip())
    if kind in ("rules", "nfr", "fn"):
        # Here a list number precedes the ID. In an algorithm or scenario
        # the number itself is the ID and the very next token is the value.
        ordinal = re.match(r"[`*_\d.)]+\s+", item)
        if ordinal and re.fullmatch(r"\d+[.)]", inline_text(ordinal[0].rstrip())):
            item = item[ordinal.end():]
        # The value can touch the colon. Render only the decorated ID,
        # never the attached literal (including its own markup or sign).
        decorated = re.match(rf"[`*_]+{LABELS[kind]}[`*_]+(?=[:|—–])", item)
        if decorated and re.fullmatch(LABELS[kind], clean := inline_text(decorated[0])):
            return clean + item[decorated.end():]
    head = re.match(r"[^\s|]+", item)
    if kind not in LABELS or not head or re.fullmatch(r"(?:[^\W_]|[.:)—–-])+", head[0]):
        return item
    # Emphasis and code can close on opposite sides of the separator.
    # Do not peel markers from the whole statement or count a link as a definition.
    visible = inline_text(head[0])
    label = LABELS[kind]
    if (re.fullmatch(r"[A-Za-zВ0-9.:)—–`*_-]+", head[0])
            and re.fullmatch(rf"{label}[:.)—–]?", visible)):
        return visible + item[head.end():]
    if not strict:
        return item
    # A damaged prefix, HTML or a link may still display a real ID. Refuse
    # it at the source instead of treating the edit as an empty delta.
    # This lossy projection is only a tripwire. Never use it to create an
    # address or to compare thresholds. Formatting controls (e.g. a soft
    # hyphen from a clipboard) can occur inside an otherwise ordinary ID.
    probe = "".join(c for c in inline_text(item) if unicodedata.category(c) != "Cf")
    # A pasted code span or escaped markup can leave literal tags around
    # the identifier. Inspect them only for rejection, never for parsing.
    if "<" in probe or "&" in probe:
        probe = inline_text(probe)
    probe = re.sub(r"^(?:>\s*|\[[ xX]\]\s+|[-+*]\s+|#{1,6}\s+|\|\s*)+", "", probe)
    suspect = re.sub(r"[`*_~\\]", "", probe).lstrip("[ ")
    if kind in ("rules", "nfr", "fn"):
        suspect = re.sub(r"^(?:\d+[.)]\s*)+", "", suspect)
    if re.match(label, suspect) and not re.match(rf"{label}(?=\s|$|{DELIMITER})", item):
        raise ValueError(f"line {number}: ambiguous {kind} label. Put the plain ID and separator before the text.")
    return item


BRANCH = re.compile(rf"^(?:[ВB](\d+)\b(?:{DELIMITER})?|(\d+)[.)](?:\s+|$))")


def scenario_step(line: str, number: int) -> str:
    """Use exactly the same decorated label and boundary as a branch definition."""
    match = BRANCH.match(_clause_item(line, "scn", number))
    return (match[1] or match[2]) if match else ""


def _definitions(slug: str, data: bytes, malformed: dict[str, list[list[str]]] | None = None,
                 *, strict=True) -> dict[str, list[str]]:
    """Keep each occurrence, including an empty definition next to a valid one."""
    kind = slug.split("-", 1)[0]
    parts = {}
    section = current = None
    clause_level = indent = 0
    paragraph_break = False
    document = Document(data.decode("utf-8-sig"))
    for pos, line in enumerate(document.lines):
        if pos in document.heading_tails:
            continue
        if not line.strip():
            paragraph_break = True
            continue
        # A section boundary always ends the preceding clause. A Markdown
        # heading can also start a new one. Setext uses its whole title and
        # excludes just the underline, including in an H1.
        heading = document.headings.get(pos, 0)
        if pos in document.sections:
            current = None
            if not heading:  # HTML or hidden heading
                section = None
                continue
            setext = pos + 1 in document.heading_tails
            if setext:
                line = " ".join(document.lines[pos:document.heading_end[pos] - 1])
            # Old AC paragraphs sometimes end immediately above a separator.
            if not (setext and kind == "fn"
                    and re.match(r"^(?:AC-|A\d)", _clause_item(line, kind, pos + 1, strict=strict))):
                section = re.sub(r"^\d+[.)]\s+", "", document.sections[pos]).casefold()
                if kind not in ("rules", "nfr"):
                    continue
        # Only a definition context reserves the leading ID. Links and
        # examples in unrelated sections remain ordinary prose.
        active = (kind in ("rules", "nfr") or kind == "fn" and AC_SECTION.fullmatch(section or "")
                  or kind == "alg" and section == "правила" or kind == "scn" and section == "ветвления")
        item = _clause_item(line, kind, pos + 1, strict=strict) if active else ""
        clause = None
        destination = parts
        if kind == "alg" and section == "правила":
            if match := re.match(r"^(\d+)[.)](?:\s+|$)", item):
                clause = "rule-" + match[1]
        elif kind == "scn" and section == "ветвления":
            if match := BRANCH.match(item):
                clause = "branch-" + (match[1] or match[2])
        elif active:
            id_pattern = LABELS[kind]
            # A bare mention such as "AC-03 см. выше" cannot define a criterion.
            separator = DELIMITER if kind == "fn" else rf"{DELIMITER}|\s+"
            if match := re.match(rf"^({id_pattern})(?:{separator}|$)", item):
                clause = match[1]
            elif (kind == "fn" and re.match(r"^(?:[-+*]|\d+[.)]|#{1,6})\s+", _plain(line))
                  and (bare := re.match(rf"^({id_pattern})(?![a-zA-Z0-9-])", item))):
                # Track edits to legacy list items without defining a criterion.
                # In prose a mention belongs to the surrounding paragraph, so
                # leave its boundaries and subsequent thresholds intact.
                if malformed is None:
                    current = None
                    continue
                destination, clause, match = malformed, bare[1], bare
        if clause:
            current = [item[match.end():]]
            destination.setdefault(slug + "#" + clause, []).append(current)
            clause_level = heading
            indent = len(line) - len(line.lstrip())
            paragraph_break = False
            continue
        elif heading and (not clause_level or heading <= clause_level):
            current = None
        elif current and not clause_level and len(line) - len(line.lstrip()) <= indent:
            # Markdown permits wrapping an existing paragraph without indent.
            # A sibling list item or paragraph cannot fill an empty definition.
            sibling = re.match(r"^(?:[-+*]\s+|\d+[.)]\s+|[|>])", _plain(line))
            if not BDD.match(_plain(line)) and (paragraph_break or sibling or not current[-1]):
                current = None
        if current:
            current.append(line)
        paragraph_break = False
    return {key: ["\n".join(line.strip() for line in lines if line.strip()) for lines in entries]
            for key, entries in parts.items()}


def clauses(slug: str, data: bytes, *, reject_duplicates: bool = False, strict=True) -> dict[str, str]:
    result = {}
    for key, entries in _definitions(slug, data, strict=strict).items():
        if reject_duplicates and len(entries) > 1:
            raise ValueError(f"ambiguous clause: {key}")
        result[key] = "\n".join(entries)
    return result


AC_ID = rf"(?:AC-{IDENTIFIER}|A[0-9]+)"
AC_POINTER = re.compile(rf"^(?:ссылк[аи]\s+на\s+)?(?:\[{AC_ID}\](?:\[[^\]]*\])?|{AC_ID}(?![a-z0-9-]))", re.I)


def ac_opening(statement: str) -> str:
    first = _plain(statement.partition("\n")[0])
    first = re.sub(r"^(?:(?:[-+*]|\d+[.)])\s+(?:\[[ xX]\]\s+)?)+", "", first)
    return inline_text(first).strip()


LOCATOR = (r"(?:§|(?:пп?|стр|табл)\.|(?:(?:под)?пункт|протокол|документ|реестр|раздел|"
           r"приложени|отч[её]т|страниц|таблиц)\w*\b)")
LOCATION_START = re.compile(rf"(?:(?:в|во|из|на|по|от|согласно)\s+(?:[\w-]+\s+)?)?{LOCATOR}", re.I)
QUOTED_TITLE = re.compile(r'«[^»]*»|„[^“]*“|“[^”]*”|"[^"]*"|\[[^]]*\]')
# Legacy descriptions of a link's behaviour. An arbitrary extension of a
# document locator is not positive evidence. New authors can always state the
# outcome explicitly instead of teaching the reader more names of documents.
LINK_EFFECT = re.compile(
    r"\b(?:(?:открывает|открывать|скачивает|вед[её]т|переводит|переносит|показывает|приводит|меняет|становится)"
    r"\s+\w+|(?:не)?видна|недоступна|выделена|подч[её]ркнута|подсвечивается)\b", re.I)


def _citation(tail: str) -> bool:
    """A document location needs an explicit outcome or a stated link effect."""
    location = tail.lstrip(" \t:—–-").rstrip(".!?")
    if not location or re.fullmatch(r"выше|ниже|здесь|там же", location, re.I):
        return True
    if not LOCATION_START.match(location):
        return False
    # A title is an object of a verb, never the source of the verb.
    # Keep "открывает «Карточку»" distinct from "в разделе «Открывает карточку»".
    text = QUOTED_TITLE.sub(lambda m: "объект" if substantive(m[0][1:-1], outcome=True) else " ", location)
    if marker := re.search(r"\bРезультат\s*:", text, re.I):
        return not substantive(text[marker.end():], outcome=True)
    return not LINK_EFFECT.search(text)


def definition_error(key: str, statement: str) -> str | None:
    if key.startswith("scn-") and "#transition-" in key:
        # This statement may be an XML element. The ID is resolved by the notation parser.
        return None if statement else f"incomplete transition: {key}"
    # A placeholder on the first line cannot be rescued by a later note.
    kind = "acceptance criterion" if key.startswith("fn-") else "clause"
    message = f"incomplete {kind}: {key}"
    first = _plain(statement.partition("\n")[0])
    if not substantive(first):
        return message
    if key.startswith("fn-"):
        # A list marker or link label cannot turn a pointer into an outcome.
        # A sentence describing what the link does is still a valid criterion.
        if not substantive(inline_text(first, omit_links=True)):
            return message
        first = ac_opening(statement)
        # A definition can be checked in isolation, without the document's
        # reference-link destinations. Keep the ID of [AC-03][minutes] visible.
        pointer = AC_POINTER.match(first)
        if not substantive(first) or re.match(r"^(?:см\.?|смотри(?:те)?|see|refer to)\s+", first, re.I):
            return message
        if pointer:
            tail = first[pointer.end():].strip()
            for line in statement.splitlines()[1:]:
                if not line.strip() or re.match(r"^(?:[-+*#|>]|\d+[.)]\s)", line):
                    break
                tail += " " + inline_text(line, omit_links=True).strip()
            if not substantive(tail) or _citation(tail) or re.match(
                    r"^(?:\.\d|(?:см\.?|смотри(?:те)?|see|refer to|ещ[её] предстоит|предстоит)\s+)", tail, re.I):
                return message
    for line in map(_plain, statement.splitlines()):
        if (match := BDD.match(line)) and not substantive(line[match.end():]):
            return message
    return None


def _legacy_changes(baseline: Snapshot, after: Snapshot, errors: list[str] | None = None) -> dict[str, str]:
    """Whole-artifact deletions use the separate §2.3 removal review."""
    changes = {}
    for path, data in after.items():
        slug = PurePosixPath(path).stem
        if not path.endswith(".md") or not slug.startswith(NORM_PREFIXES) or baseline.get(path) == data:
            continue
        old_invalid, new_invalid = {}, {}
        with source_location(path):
            old = _definitions(slug, baseline.get(path, b""), old_invalid)
            new = _definitions(slug, data, new_invalid)
        for key in sorted(old.keys() | new.keys() | old_invalid.keys() | new_invalid.keys()):
            if old.get(key) != new.get(key) or old_invalid.get(key) != new_invalid.get(key):
                if key in new_invalid and errors is not None:
                    errors.append(f"{key}: missing acceptance criterion separator, use {key.split('#')[1]}: <result>")
                if key not in new and key not in new_invalid:
                    changes[key] = "removed"
                else:
                    changes[key] = "added" if key not in old and key not in old_invalid else "modified"
                if errors is not None and key in new:
                    if len(new[key]) > 1:
                        errors.append(f"ambiguous clause: {key}")
                    elif error := definition_error(key, new[key][0]):
                        errors.append(error)
    return changes


def norm_content(data: bytes, *, from_draft=False) -> tuple[bytes, bool]:
    """Return the comparable bytes and whether sync may promote this revision."""
    data = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    front = re.match(rb"\A(?:\xef\xbb\xbf)?---\n(.*?)^---(?:\n|\Z)", data, re.M | re.S)
    if not front:
        return data, False
    # Only the two top-level fields written by sync §§7–8. Leave nested
    # metadata, other statuses, and identically named lines in the body intact.
    header = re.sub(rb"(?m)^updated:(?:[ \t].*)?\n", b"", front[1])
    status = re.search(rb"""(?m)^status:[ \t]+(["']?)(draft|actual)\1[ \t]*(?:#.*)?$""", header)
    if from_draft and status and status[2] == b"actual":
        header = header[:status.start(2)] + b"draft" + header[status.end(2):]
    return data[:front.start(1)] + header + data[front.end(1):], bool(status and status[2] == b"draft")


def _section_ids(slug: str, text: str, numbered: bool) -> tuple[set[str], bool]:
    """Keep all mentions, but only a leading ID can give the section its own scope."""
    kind = slug.split("-", 1)[0]
    pattern = {"alg": r"rule-[0-9]+", "scn": r"(?:branch-|[ВB])[0-9]+"}.get(kind, LABELS[kind])
    token = re.compile(rf"(?<![A-Za-z0-9]){pattern}")
    found, defines = set(), False
    for line in text.splitlines():
        # A link destination, a code span or a comment can contain an ID too.
        # Rendering additionally catches IDs interrupted by inline decoration.
        displayed = "".join(c for c in inline_text(line) if unicodedata.category(c) != "Cf")
        for value in {line, displayed}:
            found.update(token.findall(value))
        cells = table_cells(line) if "|" in line else []
        for cell in (map(inline_text, cells) if cells else (displayed,)):
            item = re.sub(r"^(?:(?:#{1,6}|[-+*])\s+|>\s*)+", "", cell.strip())
            if token.match(re.sub(r"^(?:\d+[.)]\s*)+", "", item)):
                defines = True
            if numbered:
                # A nested heading can carry a section number before the list item.
                match = re.match(r"^(?:\d+(?:\.\d+)+[.)]\s+)?([0-9]+)[.)](?![0-9])", item)
                if match:
                    found.add(("rule-" if kind == "alg" else "branch-") + match[1])
                    defines = True
    keys = {slug + "#" + re.sub(r"^[ВB](?=[0-9])", "branch-", key) for key in found}
    return keys, defines


class _NormHeading(NamedTuple):
    level: int
    ids: set[str]
    defines: bool
    numbered: bool


def _norm_sections(slug: str, data: bytes):
    """Keep the original text, including frontmatter, blank lines and hidden Markdown."""
    text = data.decode("utf-8")
    lines = text.splitlines(keepends=True)
    # Use Markdown only to locate top-level headings, including Setext.
    # Never run the body through case validation or the visibility filter.
    source = text.splitlines()
    offset = body_start(source)
    tokens = parser().parse("\n".join(source[offset:]).removeprefix("\ufeff"))
    headings = {offset + t.map[0]: (offset + t.map[1], int(t.tag[1]), tokens[i + 1].content)
                for i, t in enumerate(tokens) if t.type == "heading_open" and not t.level}
    starts = sorted({0, *headings})
    sections, counts, ids = {}, {}, set()
    title = {"alg": "правила", "scn": "ветвления"}.get(slug.split("-", 1)[0])
    ancestors = []
    for start, end in zip(starts, starts[1:] + [len(lines)]):
        stop, level, label = headings.get(start, (start, 0, ""))
        heading = "".join(lines[start:stop])
        raw = "".join(lines[start:end])
        # Leave the previous subtree *before* interpreting this heading's number.
        while ancestors and ancestors[-1].level >= level:
            ancestors.pop()
        container = bool(title and re.match(rf"^(?:\d+(?:\.\d+)*[.)]\s+)?{title}\b",
                                            inline_text(label).strip().casefold()))
        numbered = any(parent.numbered for parent in ancestors)
        head, owns_head = _section_ids(slug, heading, numbered and not container)
        body, owns_body = _section_ids(slug, raw[len(heading):],
                                       container or numbered or bool(title and not headings))
        ids.update(head | body)
        # A reference in general prose cannot narrow the document-wide fallback.
        keys = set()
        if owns_head or owns_body or any(parent.defines for parent in ancestors):
            keys = (head | body).union(*(parent.ids for parent in ancestors))
        if heading:
            ancestors.append(_NormHeading(level, head, owns_head, container))
        # Repeated headings remain separate. An insertion elsewhere must not
        # shift all subsequent sections into unrelated old counterparts.
        counts[heading] = counts.get(heading, 0) + 1
        sections[heading, counts[heading]] = raw, keys
    return sections, ids


def dmn_path(snapshot: Snapshot, path: str) -> str | None:
    data = snapshot.get(path, b"")
    name = declared_review_sidecar(data)
    if not name:
        return None
    if name.lower().endswith(".dmn") or str(mapping(header_text(data.decode("utf-8-sig"))).get(
            "sidecar_format", "")).casefold().startswith("dmn"):
        return str(PurePosixPath(path).with_name(name))
    return None


def dmn_rules(snapshot: Snapshot, path: str) -> dict[str, str] | None:
    """A DMN table owns its rule IDs, even when its last rule has gone."""
    machine = dmn_path(snapshot, path)
    return _dmn_model(snapshot, machine, PurePosixPath(path).stem)[0] if machine else None


def _dmn_model(snapshot: Snapshot, machine: str, slug: str) -> tuple[dict[str, str], dict[str, bytes]]:
    """Separate row bodies from their shared context, retaining rule order."""
    if machine not in snapshot:
        raise ValueError(f"{machine}: missing DMN sidecar")
    try:
        root = ElementTree.fromstring(snapshot[machine])
    except (ElementTree.ParseError, LookupError) as exc:
        raise ValueError(f"{machine}: invalid DMN XML: {exc}") from exc
    namespace, _, local = root.tag.rpartition("}")
    if local != "definitions":
        raise ValueError(f"{machine}: expected DMN definitions")
    prefix = namespace + "}" if namespace else ""
    # ElementTree already discards comments. Ignore indentation between
    # elements as well, but preserve leaf text (including FEEL literals).
    for node in root.iter():
        if len(node) and not (node.text or "").strip():
            node.text = None
        if not (node.tail or "").strip():
            node.tail = None
    result, context = {}, {}
    seen = set()
    for table in root.iter(prefix + "decisionTable"):
        keys = []
        for rule in table.findall(prefix + "rule"):
            name = rule.get("id")
            if not name or name in seen:
                raise ValueError(f"{machine}: missing or duplicate DMN rule ID {name!r}")
            seen.add(name)
            if re.fullmatch(r"rule-[0-9]+", name):
                key = f"{slug}#{name}"
                keys.append(key)
                result[key] = f"DMN {name} " + ElementTree.tostring(rule, encoding="unicode")
                rule.clear()
                rule.set("id", name)
        if keys:
            # Several independent decisions can share one DMN document.
            context.update(dict.fromkeys(keys, ElementTree.tostring(table)))
            table.clear()
    context[slug] = ElementTree.tostring(root)
    return result, context


def _dmn_changes(baseline: Snapshot, after: Snapshot) -> tuple[set[str], dict[str, str]]:
    """Compare machine-owned norms, including migrations to and from Markdown."""
    managed, changes = set(), {}
    for path, data in after.items():
        slug = PurePosixPath(path).stem
        if not path.endswith(".md") or not slug.startswith("alg-"):
            continue
        machine = dmn_path(after, path)
        previous = dmn_path(baseline, path)
        if not (machine or previous):
            continue
        managed.add(path)
        owner, draft = norm_content(baseline.get(path, b""))
        companion_changed = owner != norm_content(data, from_draft=draft)[0]
        if not companion_changed and baseline.get(previous) == after.get(machine):
            continue
        old, old_context = (_dmn_model(baseline, previous, slug) if previous else
                            (clauses(slug, baseline.get(path, b"")), {}))
        new, new_context = _dmn_model(after, machine, slug) if machine else (clauses(slug, data), {})
        keys = old.keys() | new.keys()
        changed = {key for key in keys if old.get(key) != new.get(key)
                   or old_context.get(key) != new_context.get(key)}
        if companion_changed or old_context.get(slug) != new_context.get(slug):
            changed = keys or {slug}
        for key in sorted(changed):
            if key == slug:
                changes[key] = "modified" if path in baseline else "added"
            else:
                changes[key] = "removed" if key not in new else "modified" if key in old else "added"
    return managed, changes


def transition_clauses(snapshot: Snapshot, path: str) -> dict[str, str]:
    from scenario_notation import DIAGRAM_NOTATIONS, notation_of, parse_scenario

    slug = PurePosixPath(path).stem
    if path not in snapshot or notation_of(snapshot[path].decode("utf-8-sig")) not in (*DIAGRAM_NOTATIONS, "pull-rules"):
        return {}
    scenario = parse_scenario(snapshot, path)
    return {f"{slug}#{key}": text for key, text in scenario.outcomes.items()}


def clause_changes(baseline: Snapshot, after: Snapshot, errors: list[str] | None = None,
                   *, legacy=False) -> dict[str, str]:
    """4.2 covers both revisions of each changed section. Whole-file deletions belong to §2.3."""
    managed, changes = _dmn_changes(baseline, after)
    if legacy:
        markdown = {p: d for p, d in after.items() if p not in managed} if managed else after
        return _legacy_changes(baseline, markdown, errors) | changes
    for path, data in after.items():
        if path in managed:
            continue
        slug = PurePosixPath(path).stem
        if not path.endswith(".md") or not slug.startswith(NORM_PREFIXES) or baseline.get(path) == data:
            continue
        before, draft = norm_content(baseline.get(path, b""))
        data, _ = norm_content(data, from_draft=draft)
        if path in baseline and before == data:
            continue
        with source_location(path):
            old, prior = _norm_sections(slug, before) if path in baseline else ({}, set())
            new, current = _norm_sections(slug, data)
        common = [key for key in old if key in new]
        reordered = [key for key in new if key in old]
        moved = {key for key, other in zip(common, reordered) if key != other}
        required = set()
        for section in old.keys() | new.keys():
            if section not in moved and old.get(section) == new.get(section):
                continue
            # A local section can become general, or the reverse. Either
            # revision can independently require the whole document.
            for revision in (old, new):
                if section in revision:
                    keys = revision[section][1]
                    required.update(keys or prior | current)
        for key in sorted(required or {slug}):
            if key == slug:
                changes[key] = "modified" if path in baseline else "added"
            else:
                changes[key] = "removed" if key not in current else "modified" if key in prior else "added"
    # Diagram content can change without a byte changing in its companion.
    for path, data in after.items():
        owner = PurePosixPath(path)
        if not path.endswith(".md") or not owner.stem.startswith("scn-"):
            continue
        if data == baseline.get(path):
            name = declared_review_sidecar(data)
            if not name or baseline.get(str(owner.with_name(name))) == after.get(str(owner.with_name(name))):
                continue
        old = transition_clauses(baseline, path)
        new = transition_clauses(after, path)
        for key in old.keys() | new.keys():
            if old.get(key) != new.get(key):
                changes[key] = "removed" if key not in new else "modified" if key in old else "added"
    return changes


def coverage_keys(baseline: Snapshot, after: Snapshot, *, legacy=False) -> list[str]:
    return sorted(clause_changes(baseline, after, legacy=legacy))


def case_path(slug: str) -> str:
    directory = TC_DIRS[0] if slug.startswith("tc-acc-") else TC_DIRS[1]
    return directory + slug + ".md"


def _test_case(after: Snapshot, slug: str) -> str:
    path = case_path(slug)
    if path not in after:
        raise ValueError(f"{slug}: missing test case in {path}")
    return after[path].decode("utf-8-sig")


class StepBlock(NamedTuple):
    text: str
    prose: str
    rows: tuple[tuple[int, int], ...] = ()
    nested_bases: frozenset[int] = frozenset()


class Action(NamedTuple):
    line: int
    anchors: list[str]
    block: StepBlock
    source: str  # Original layout for migration IDs and insertion offsets only.


def _action_end(document: Document, start: int) -> int:
    """Keep neighbouring prose, quotes and other numbered steps out of the result."""
    lines = document.lines
    end = document.list_items[start]
    # Older cases keep three spaces on continuation lines after renumbering
    # 9. to 10. Keep adjacent bullets aligned with the result field.
    if re.match(r"^\s*\d{2,}\.", lines[start]) and (
            field := re.fullmatch(r"([ \t]+)\*\*Ожидаемый результат:\*\*\s*", lines[end - 1])):
        while (end in document.list_items and lines[end - 1].strip()
               and re.match(re.escape(field[1]) + r"[-+*]\s+", lines[end])):
            end = document.list_items[end]
    return next((i for i in range(start + 1, end)
                 if i in document.nested_headings or (re.match(r"^\s*\d+[.)]\s+", lines[i])
                     and not _result_item(document, i))), end)


def _result_item(document: Document, line: int) -> bool:
    """Only real child list items can continue a step, never a lazy '2. ...' line."""
    if line not in document.list_items or re.match(r"^\s*\d+[.)]\s+\*\*Действие:", document.lines[line]):
        return False
    return any(begin < line < end and document.list_depth[begin] < document.list_depth[line]
               and re.match(r"^\s*\d+\.\s+\*\*Действие:", document.lines[begin])
               for begin, end in document.list_items.items())


def actions(text: str | Document, *, strict: bool = False):
    """Resolve real list items. Inventory and migration also flag malformed neighbours."""
    document = Document(text) if isinstance(text, str) else text
    if strict and "Шаги выполнения" not in document.sections.values():
        for index, title in document.sections.items():
            if title == "Шаги":
                raise ValueError(f"line {index + 1}: rename the heading «Шаги» to «## Шаги выполнения»")
    lines = document.lines
    for index, line in enumerate(lines):
        if index not in document.step_lines or not re.match(r"^\s*\d+[.)]\s+", line):
            continue
        if _result_item(document, index):
            continue
        prefix = re.match(r"^\s*\d+\.\s+(?=\*\*Действие:\*\*)", line)
        if index not in document.list_items or index not in document.paragraphs or not prefix:
            if strict:
                raise ValueError(f"line {index + 1}: unrecognized numbered step in Шаги выполнения. "
                                 "Split the step manually into three fields, one per line.\n"
                                 "1. **Действие:** …\n   **Тестовые данные:** …\n   **Ожидаемый результат:** …")
            continue
        anchors = []
        for comment in document.item_comments.get(index, ()):
            if match := ANCHOR.fullmatch(comment):
                anchors.append(match[1])
            elif strict and re.match(r"<!--\s*step\s*:", comment, re.I):
                raise ValueError(f"malformed step marker on line {index + 1}")
        # A list item's line range also includes invisible definitions, raw
        # HTML and examples. Only its paragraphs can supply fields or links.
        end = _action_end(document, index)
        paragraphs = []
        nested_bases = set()
        rows = []
        offset = len(prefix[0])
        for i in range(index, end):
            if i not in document.paragraphs:
                continue
            paragraph = document.paragraphs[i]
            # A reference explicitly nested under a result item belongs to
            # that parent. A sibling or a new paragraph gets no such credit.
            if i in document.list_depth and document.list_depth[i] > document.list_depth[index] + 2:
                nested_bases.add(offset)
            paragraphs.append(paragraph)
            rows.extend((offset + a, offset + b) for a, b in paragraph.rows)
            offset += len(paragraph.text) + 1
        block = StepBlock(prefix[0] + "\n".join(p.text for p in paragraphs),
                          prefix[0] + "\n".join(p.prose for p in paragraphs), tuple(rows), frozenset(nested_bases))
        # A misindented numbered neighbour can be a lazy continuation in
        # CommonMark. It must not finish the preceding step's paragraph.
        if paragraphs[-1].end > end and (cut := re.search(r"\n[ \t]*\d+[.)]\s+", block.text)):
            block = StepBlock(block.text[:cut.start()], block.prose[:cut.start()],
                              tuple((a, b) for a, b in rows if b <= cut.start()), block.nested_bases)
        yield Action(index, anchors, block, "\n".join(lines[index:min(end, paragraphs[-1].end)]))


def step_fields(step: StepBlock, *, plan=False) -> tuple[str, str, str]:
    block = step.text
    if any(block.count(f"**{label}:**") != 1 for label in ("Действие", "Тестовые данные", "Ожидаемый результат")):
        raise ValueError("step needs an action, test data and an expected result exactly once")
    fields = re.fullmatch(r"\s*\d+\.\s+\*\*Действие:\*\*(.*?)\n[ \t]*"
                          r"\*\*Тестовые данные:\*\*(.*?)\n[ \t]*"
                          r"\*\*Ожидаемый результат:\*\*(.*)", block, flags=re.S)
    if not fields or not all(value.strip() for value in fields.groups()):
        raise ValueError("step needs an action, test data and an expected result")
    if not plan and (not substantive(fields[1]) or not substantive(fields[2], allow_na=True)):
        raise ValueError("step needs an action, test data and an expected result")
    if invalid := list(bad_references(block)):
        raise ValueError(f"invalid reference: {', '.join(invalid)}")
    # Even an unclassified legacy case can carry a fault in its setup.
    # Only an explicit result reference is evidence for that fault.
    faults = set(re.findall(rf"(?<![\w-])({FAULT}){END}", block))
    references = list(EVIDENCE.finditer(fields[3]))
    misplaced = faults.difference(match[1] for match in references)
    if misplaced:
        raise ValueError(f"{sorted(misplaced)}: missing fault reference on the linked step result")
    if plan:
        return fields[1].strip(), fields[2].strip(), fields[3].strip()
    # A linked placeholder is still pending. Check visible labels before
    # masking link text, without reserving words inside a valid address.
    # Test a detached ellipsis before masking its neighbour. An ellipsis
    # attached to a reference is also legal sentence punctuation.
    if pending_result(EVIDENCE.sub(" ", fields[3])) or re.search(r"(?<!\w)(?:…|\.{3,})(?!\w)", fields[3]):
        raise ValueError("a pending check is not an observable result: resolve it or move it to an open question")
    # Mask the whole reference, including its arrow when the ID is linked.
    observation = list(step.prose[fields.start(3):])
    for match in references:
        observation[match.start():match.end()] = " " * len(match[0])
    # An explicit basis column binds the row. A reference in an individual
    # result cell must have its own outcome, even with a valid sibling cell.
    for start, end in step.rows:
        if start < fields.start(3):
            continue
        a, b = start - fields.start(3), end - fields.start(3)
        row = "".join(observation[a:b]).replace("\n", " ")
        if EVIDENCE.search(block[start:end]) and not substantive(VERDICT_TOKEN.sub(" ", row), outcome=True):
            raise ValueError("table row or cell with a basis needs an observable result in Итог, Результат, "
                             "Ожидаемый результат or a measurement column. Use Основание for row references.")
        observation[a:b] = row
    # Soft wraps are already joined. Each remaining boundary starts an
    # independent assertion, even when it contains only a reference.
    visible = "".join(observation)
    found = False
    pos = 0
    for part in visible.split("\n"):
        end = pos + len(part)
        standalone = fields.start(3) + pos not in step.nested_bases
        if part.strip(DECORATION) or (standalone and EVIDENCE.search(fields[3][pos:end])):
            if not substantive(VERDICT_TOKEN.sub(" ", part), outcome=True):
                raise ValueError("missing, generic or reference-only text is not an observable result")
            found = True
        pos = end + 1
    if not found:
        raise ValueError("missing, generic or reference-only text is not an observable result")
    return fields[1].strip(), fields[2].strip(), fields[3].strip()


def _anchored_actions(text: str) -> dict[str, list[Action]]:
    grouped = {}
    for action in actions(text):
        for anchor in set(action.anchors):
            grouped.setdefault(anchor, []).append(action)
    return grouped


def _resolved_result(matches: list[Action], *, plan=False) -> str:
    if len(matches) != 1:
        hint = " (кейс есть, шаг не размечен)" if not matches else ""
        raise ValueError(f"expected exactly one anchored action in Шаги выполнения, found {len(matches)}{hint}")
    if len(matches[0].anchors) != 1:
        raise ValueError("expected one stable ID per action")
    return step_fields(matches[0].block, plan=plan)[2]


def resolvable_evidence(text: str, *, unassigned: set[str] | None = None, plan=False) -> dict[str, list[str]]:
    """Keep the address and outcome links of each independently usable old step."""
    result = {}
    for anchor, matches in _anchored_actions(text).items():
        if not re.fullmatch(STEP_ID, anchor):
            continue
        try:
            outcome = _resolved_result(matches, plan=plan)
        except ValueError:
            # A damaged result in a classified case still carries obligations.
            # Do not assign coverage or guess between duplicate old step IDs.
            if unassigned is not None and len(matches) == 1:
                visible = matches[0].block.text.partition("**Ожидаемый результат:**")[2]
                unassigned.update(EVIDENCE.findall(visible))
            continue
        result[anchor] = sorted(set(EVIDENCE.findall(outcome)))
    return result


def resolvable_steps(text: str) -> set[str]:
    return set(resolvable_evidence(text))


def _step_result(after: Snapshot, link: str, *, plan=False) -> str:
    target = STEP.fullmatch(link)
    if not target:
        raise ValueError("expected tc-int-<slug>#<id> or tc-acc-<slug>#<id>")
    text = _test_case(after, target[1])
    with source_location(case_path(target[1])):
        grouped = _anchored_actions(text)
        return _resolved_result(grouped.get(target[2], []), plan=plan)


def check_step(after: Snapshot, link: str) -> list[str]:
    """Shared resolver for review and code tests. Only check the named step."""
    try:
        _step_result(after, link)
    except ValueError as exc:
        return [f"{link}: {exc}"]
    return []


def table_cells(line: str, *, keep_last_markup=False) -> list[str]:
    """Split unescaped pipes before removing either optional outer delimiter."""
    fields = re.split(r"(?<!\\)\|", line.strip())
    if len(fields) == 1:
        return []
    if not fields[0]:
        fields.pop(0)
    if fields and not fields[-1]:
        fields.pop()
    return [cell.strip() if keep_last_markup and i == len(fields) - 1
            else re.sub(r"^`([^`]+)`$", r"\1", cell.strip()) for i, cell in enumerate(fields)]


def rows(text: str, section: str):
    active = False
    in_table = False
    document = Document(text)
    for i, line in enumerate(document.lines):
        if title := h2_title(line):
            active = title.casefold() == section.casefold()
            in_table = False
            continue
        if active and i in document.nested_tables:
            raise ValueError(f"Nested table in ## {section} at line {i + 1}")
        line = line.strip()
        if not active or not line or re.match(r"^(?:(?:#{1,6}|[-*+]|\d+[.)])\s|>)", line):
            in_table = False
            continue
        cells = table_cells(line)
        if not cells:
            if in_table and re.fullmatch(r"FLT-[A-Z0-9-]+", fault := inline_text(line, document.env).strip()):
                yield [fault]  # Truncated rows still participate in duplicate checks.
            in_table = False
            continue
        if section == "Матрица отказов":
            cells[0] = inline_text(cells[0], document.env).strip()
        if cells[0] in ("Пункт", "Сосед", "fault-id") or re.fullmatch(r":?-+:?", cells[0]):
            in_table = True
            continue
        # Older routes and fault catalogs also contain headerless rows.
        if in_table or line.startswith("|") or re.match(r"^(?:FLT-|[a-z]+-)", cells[0]):
            in_table = True
            if any(cells):
                yield cells


def fault_sources(after: Snapshot, ref: str, tc: str, *, plan=False) -> list[str]:
    slug, fault = ref.split("/")
    matches = [row for row in rows(_test_case(after, slug), "Матрица отказов") if row[0] == fault]
    if (len(matches) != 1 or len(matches[0]) != 8 or matches[0][6] != "feasible" or not tc.startswith("tc-int-")
            or not re.search(rf"{ARROW}{re.escape(tc)}{END}", matches[0][-1])):
        raise ValueError(f"{ref}: expected one feasible fault row linked back to {tc}")
    result, basis = matches[0][4:6]
    if not result or (not plan and not substantive(result, outcome=True)):
        raise ValueError(f"{ref}: missing observable fault outcome")
    sources = FAULT_SOURCE.findall(basis)
    if not sources or list(bad_references(basis)):
        raise ValueError(f"{ref}: expected a fault outcome source in scn, alg, api, nfr or rules")
    return sources


class SourceIndex:
    """Resolve the same projected definitions for the route, case inventory and surfaces."""

    def __init__(self, snapshot: Snapshot, *, plan=False):
        self.data = snapshot
        self.plan = plan
        self.paths = {}
        self.duplicates = set()
        for name in snapshot:
            if name.endswith(".md"):
                slug = PurePosixPath(name).stem
                if slug in self.paths:
                    self.duplicates.add(slug)
                self.paths[slug] = name
        self._clauses = {}
        self._operations = {}
        self._metadata = {}
        self._headers = {}
        self._key_lines = {}
        self._types = None

    def source(self, slug: str) -> str:
        if slug not in self.paths or slug in self.duplicates:
            raise ValueError(f"missing or ambiguous owner: {slug}")
        return self.paths[slug]

    def _header(self, slug: str) -> dict:
        if slug not in self._headers:
            path = self.source(slug)
            with source_location(path):
                header = header_text(self.data[path].decode("utf-8-sig"))
                lines = self._key_lines[slug] = {}
                self._headers[slug] = mapping(header, key_lines=lines, line_offset=1) if header else {}
        return self._headers[slug]

    def metadata(self, slug: str) -> dict:
        if slug not in self._metadata:
            if self._types is None:
                self._types, _ = SCOPE.routing_types()
            meta = self._header(slug)
            prefix = next((name for name in self._types if slug.startswith(name + "-")), "")
            kind = meta.get("type")
            if (not prefix or not isinstance(kind, str) or self._types.get(kind) != self._types[prefix]
                    or meta.get("slug") != slug):
                key = "slug" if meta.get("slug") != slug else "type"
                line = self._key_lines[slug].get(key, 1)
                raise ValueError(f"{self.source(slug)}: line {line}: {slug}: source type or slug does not match path")
            self._metadata[slug] = meta
        return self._metadata[slug]

    def norms(self, slug: str) -> dict:
        if slug not in self._clauses:
            path = self.source(slug)
            with source_location(path):
                rules = dmn_rules(self.data, path) if slug.startswith("alg-") else None
                if rules is not None:
                    self._clauses[slug] = rules
                elif self.plan:
                    keys = _norm_sections(slug, self.data[path])[1]
                    self._clauses[slug] = dict.fromkeys(keys, "")
                else:
                    self._clauses[slug] = clauses(slug, self.data[path], reject_duplicates=True)
                if slug.startswith("scn-"):
                    self._clauses[slug].update(transition_clauses(self.data, path))
        return self._clauses[slug]

    def active_source(self, ref: str, factory: str | None = None, *, kind: str = "source") -> dict:
        """A readable address is not evidence if the owner has been retired."""
        slug = re.split("[#/]", ref)[0]
        meta = self._header(slug)
        if meta.get("status") == "deprecated" or (factory and meta.get("factory", factory) != factory):
            raise ValueError(f"retired or foreign {kind}: {ref}")
        return meta

    def check_clause(self, key: str, factory: str | None = None) -> None:
        slug = key.split("#")[0]
        self.active_source(key, factory)
        definition = self.norms(slug).get(key) if slug.startswith(NORM_PREFIXES) else None
        if definition is None:
            raise ValueError(f"unresolved clause: {key}")
        if not self.plan and (error := definition_error(key, definition)):
            raise ValueError(error)

    def check_target(self, target: str) -> None:
        slug, _, point = target.partition("/")
        path = self.source(slug)
        if not point:
            return
        if slug.startswith("api-"):
            if slug not in self._operations:
                machine = declared_review_sidecar(self.data[path])
                key = (PurePosixPath(path).parent / machine).as_posix() if machine else ""
                if key not in self.data:
                    raise ValueError(f"{slug}: cannot resolve operation without API contract")
                document = mapping(self.data[key].decode("utf-8-sig"), contract=True)
                ids = list(operations(document, path=key, snapshot=self.data))
                if len(ids) != len(set(ids)):
                    raise ValueError(f"{slug}: ambiguous operationId")
                self._operations[slug] = set(ids)
            if point not in self._operations[slug]:
                raise ValueError(f"unresolved API operation: {target}")
        elif (slug.startswith(("nfr-", "rules-")) or (slug.startswith("alg-") and point.startswith("rule-"))
              or (slug.startswith("scn-") and point.startswith(("branch-", "transition-")))
              or (slug.startswith("fn-") and re.match(r"AC-|A\d", point))):
            try:
                self.check_clause(slug + "#" + point)
            except ValueError as exc:
                raise ValueError(f"unresolved surface point: {target} ({exc})") from exc
        else:
            body = "\n".join(Document(self.data[path].decode("utf-8-sig")).lines)
            anchor = r"^ {0,3}#{2,6}[ \t]+(?:\x60|\*\*)?"
            if len(re.findall(rf"{anchor}{re.escape(point)}(?:\x60|\*\*)?(?=[ \t:—–]|\.(?:\s|$)|$)", body, re.M)) != 1:
                raise ValueError(f"unresolved surface point: {target}")

    def check_fault(self, ref: str, tc: str, factory: str | None = None) -> None:
        if factory is None:
            factory = self.active_source(tc).get("factory")
        self.active_source(ref, factory)
        for target in fault_sources(self.data, ref, tc, plan=self.plan):
            owner = re.split("[#/]", target)[0]
            if owner not in self.paths:
                raise ValueError(f"{ref}: missing fault outcome source: {target}")
            try:
                meta = self.active_source(target, factory, kind="fault outcome source")
                # Older standalone coverage snapshots may have no frontmatter.
                if factory is not None or meta:
                    self.metadata(owner)
                if "#" in target:
                    self.check_clause(target)
                elif "/" in target:
                    self.check_target(target)
            except ValueError as exc:
                raise ValueError(f"{ref}: {exc}") from exc


def step_faults(index: SourceIndex, link: str) -> set[str]:
    """Resolve the evidence in the selected result and return its fault IDs."""
    result = _step_result(index.data, link, plan=index.plan)
    factory = index.active_source(link).get("factory")
    refs = set(EVIDENCE.findall(result))
    faults = {ref for ref in refs if ref.startswith("tc-flt-")}
    for ref in sorted(faults):
        index.check_fault(ref, link.split("#")[0], factory)
    for ref in sorted(refs - faults):
        index.check_clause(ref, factory)
    return faults


def step_dependencies(text: str, cases: Snapshot) -> set[str]:
    """Find direct outcome owners and those behind selected FLT rows.

    The route and plan may still be drafts. Pin the source documents that
    already exist. Coverage resolves the complete projected links before PASS.
    """
    selected = set(re.findall(FAULT, text))
    owners = set()
    for link in {match[0] for match in STEP.finditer(text)}:
        try:
            result = _step_result(cases, link, plan=True)
        except ValueError:
            continue
        for ref in EVIDENCE.findall(result):
            if ref.startswith("tc-flt-"):
                selected.add(ref)
            else:
                owners.add(ref.split("#")[0])
    for catalog in {ref.split("/")[0] for ref in selected}:
        try:
            for row in rows(_test_case(cases, catalog), "Матрица отказов"):
                if len(row) == 8 and f"{catalog}/{row[0]}" in selected:
                    owners.update(re.split("[#/]", src)[0] for src in FAULT_SOURCE.findall(row[5]))
        except ValueError:
            continue
    return owners


def check_coverage(baseline: Snapshot, after: Snapshot, route_text: str) -> list[str]:
    """Validate structural evidence. Reviewing whether the oracle matches remains a separate axis."""
    errors = []
    changes = clause_changes(baseline, after, errors, legacy=True)
    index = SourceIndex(after)
    covered, named = set(), set()
    route_faults = {}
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
            refs = step_faults(index, link)
            if fault not in ("", "—", "-") and fault not in refs:
                raise ValueError(f"{fault}: missing fault reference on the linked step result")
            if refs:
                if fault not in refs:
                    raise ValueError(f"specify the integration fault in Покрытие норм: {sorted(refs)}")
                route_faults.setdefault((key, link), refs.copy()).discard(fault)
            named.update(ref.split("/")[0] for ref in refs)
            named.add(link.split("#")[0])
            covered.add(key)
        except ValueError as exc:
            errors.append(f"{key} → {link}: {exc}")
    for (key, link), missing in route_faults.items():
        if missing:
            errors.append(f"{key} → {link}: missing integration faults in Покрытие норм: {sorted(missing)}")
    for key in sorted(changes.keys() - covered):
        kind = "changed" if changes[key] == "modified" else changes[key]
        errors.append(f"{key}: {kind} clause has no test step in route-run / Покрытие норм")

    return errors + scope_fence_errors(baseline, after, route_text, changes, named)


def scope_fence_errors(baseline: Snapshot, after: Snapshot, route_text: str, changes, named: set[str]) -> list[str]:
    """Unchanged consumers need a disposition unless a check already names them."""
    errors = []
    named = set(named)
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
            text = "\n".join(Document(data.decode("utf-8-sig")).case_lines())
            touched = sources.intersection(re.findall(rf"{ARROW}({SLUG})(?![\w-])", text))
            if touched:
                errors.append(f"{case}: missing Scope-fence verdict for {sorted(touched)}")
    return errors
