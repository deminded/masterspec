"""Typed edits to md-v1, with the installed reader as the round-trip check."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re

from change_projection import apply_block, body_start
from evidence_markdown import Document
from evidence_profile import ADDRESS, IDENTIFIER, SLUG, STEP_ID, deadlines, profile, steps

API = "evidence-edit/v1"
OWNER = rf"(?:nfr|tc-int|tc-acc)-{SLUG}"
NORM = rf"nfr-{SLUG}#NFR-{IDENTIFIER}"
STEP = rf"tc-(?:acc|int)-{SLUG}#{STEP_ID}"
OBS = STEP + "/" + STEP_ID
OBS_FIELDS = {"expect", "refs", "depends_on"}
# Setting an observation is a partial edit. Adding one requires an explicit
# decision about both its own bases and dependencies, even when empty.
OPERATIONS = {
    "initialize": (OWNER, {"norms", "steps"}),
    "set_deadline": (NORM, {"deadline_s"}),
    "add_deadline": (NORM, {"deadline_s"}),
    "set_step": (STEP, {"action", "data"}),
    "set_observation": (OBS, OBS_FIELDS),
    "add_observation": (OBS, OBS_FIELDS),
}


class Problem(ValueError):
    def __init__(self, code, field, message, action="fix_request", **location):
        super().__init__(message)
        self.detail = dict(code=code, field=field, message=message, next=action, **location)


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Problem("duplicate_key", key, f"Duplicate JSON key {key!r}")
        result[key] = value
    return result


def parse_request(data: bytes) -> dict:
    try:
        request = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique)
        json.dumps(request, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except Problem:
        raise
    except (ValueError, RecursionError) as exc:
        raise Problem("invalid_json", "request", str(exc)) from exc
    if not isinstance(request, dict) or request.get("api", API) != API:
        raise Problem("invalid_request", "api", f"Expected a JSON object for {API}")
    try:
        return validate(request)
    except Problem as exc:
        if isinstance(request.get("target"), str):
            exc.detail["target"] = request["target"]
        raise


def validate(request):
    op = request.get("op")
    if not isinstance(op, str) or op not in OPERATIONS:
        raise Problem("invalid_request", "op", f"Choose one of {sorted(OPERATIONS)}")
    pattern, allowed = OPERATIONS[op]
    for key, regex in [("target", pattern), ("base_revision", r"[a-f0-9]{64}")]:
        if not isinstance(request.get(key), str) or not re.fullmatch(regex, request[key]):
            raise Problem("invalid_request", key, f"Expected {key} from read", "read")
    fields = request.keys() - {"op", "target", "base_revision", "api"}
    if op == "initialize":
        name = "norms" if request["target"].startswith("nfr-") else "steps"
        if fields != {name}:
            raise Problem("invalid_request", name, f"Expected only {name} for initialization")
        if name == "norms":
            validate_items(request[name], name, {"deadline_s"}, rf"NFR-{IDENTIFIER}")
        else:
            validate_items(request[name], name, {"action", "data", "observations"}, STEP_ID)
        return request
    if unknown := sorted(fields - allowed):
        raise Problem("invalid_request", unknown[0], f"Unknown fields for {op}: {unknown}")
    if not fields or (op.startswith("add_") and fields != allowed):
        raise Problem("invalid_request", sorted(allowed - fields)[0], f"Missing fields for {op}")
    validate_values(request, fields)
    return request


def validate_items(items, path, fields, pattern):
    if not isinstance(items, list) or not items:
        raise Problem("invalid_request", path, "Expected a nonempty array")
    seen = set()
    for i, item in enumerate(items):
        where = f"{path}[{i}]"
        if not isinstance(item, dict) or item.keys() != fields | {"id"}:
            raise Problem("invalid_request", where, f"Expected id and {sorted(fields)}")
        key = item["id"]
        if not isinstance(key, str) or not re.fullmatch(pattern, key) or key in seen:
            raise Problem("invalid_request", where + ".id", "Expected a distinct local ID")
        seen.add(key)
        try:
            validate_values(item, fields - {"observations"})
        except Problem as exc:
            exc.detail["field"] = where + "." + exc.detail["field"]
            raise
        if "observations" in fields:
            validate_items(item["observations"], where + ".observations", OBS_FIELDS, STEP_ID)


def validate_values(request, fields):
    for key in sorted(fields):
        value = request[key]
        if key == "deadline_s":
            if type(value) is not int or value <= 0:
                raise Problem("invalid_request", key, "Expected a positive integer in seconds")
        elif key in {"refs", "depends_on"}:
            regex = ADDRESS if key == "refs" else re.compile(STEP_ID)
            if (not isinstance(value, list) or not all(isinstance(x, str) and regex.fullmatch(x) for x in value)
                    or len(value) != len(set(value))):
                raise Problem("invalid_request", key, f"Expected an array of distinct {key} identifiers")
            request[key] = sorted(value)
        elif (not isinstance(value, str) or value.strip() != value or value.splitlines() != [value]
              or any(ord(c) < 32 for c in value) or "->" in value or "→" in value):
            raise Problem("invalid_request", key, "Expected one plain line. Supply links in refs")


@dataclass
class Records:
    values: dict
    lines: dict
    slot: int | None = None


def initial_slot(slug, data):
    """Only a physically empty template heading in a new draft can acquire a profile."""
    doc = Document(data.decode("utf-8-sig"))
    title = "SLA / SLO" if slug.startswith("nfr-") else "Шаги выполнения"
    raw = doc.source.splitlines()
    positions = [i for i, heading in doc.sections.items() if heading == title]
    if len(positions) == 1:
        i, = positions
        first, end = doc.section_range(title)
        if (raw[i] == "## " + title and first == i + 1 and not any(raw[first:end])
                and not any(name.startswith(("Шаг ", "НФТ ")) for name in doc.sections.values())):
            return Records({}, {}, i)
    raise Problem("unsupported_profile", "evidence", f"Expected an empty ## {title} in a new draft", "inspect")


def decode(slug: str, data: bytes) -> Records:
    text = data.decode("utf-8-sig")
    if not profile(text, slug):
        raise Problem("unsupported_profile", "evidence", f"{slug} needs evidence: md-v1", "inventory")
    doc = Document(text)
    values, lines = {}, {}
    if slug.startswith("nfr-"):
        for name, (seconds, line) in deadlines(doc).items():
            address = f"{slug}#{name}"
            values[address] = dict(deadline_s=seconds)
            lines[address] = line
    else:
        for step in steps(doc):
            address = f"{slug}#{step.id}"
            values[address] = dict(action=step.action, data=step.data)
            lines[address] = step.line
            for item in step.observations:
                name = f"{address}/{item.id}"
                values[name] = dict(expect=item.expect, refs=list(item.refs), depends_on=list(item.depends_on))
                lines[name] = item.line
    return Records(values, lines)


def observation(name, expect, refs, depends_on):
    tail = " (зависит от " + ", ".join(depends_on) + ")" if depends_on else ""
    return f"- {name}{tail}: {expect} -> " + (" -> ".join(refs) if refs else "—")


def step_body(action, data, observations):
    return f"Действие: {action}\n\nДанные: {data}\n\n" + "\n".join(observations)


def initialize(data: bytes, records: Records, request: dict) -> bytes:
    if records.slot is None:
        raise Problem("already_exists", "target", "Initialization requires an empty ADDED draft", "read")
    slug = request["target"]
    blocks, expected = [], {}
    for norm in request.get("norms", []):
        expected[f"{slug}#{norm['id']}"] = {"deadline_s": norm["deadline_s"]}
        blocks.append(f"## НФТ {norm['id']}\n\ndeadline_s: {norm['deadline_s']}")
    for step in request.get("steps", []):
        parent = f"{slug}#{step['id']}"
        expected[parent] = dict(action=step["action"], data=step["data"])
        items = []
        for obs in step["observations"]:
            key = parent + "/" + obs["id"]
            expected[key] = {field: obs[field] for field in OBS_FIELDS}
            items.append(observation(obs["id"], **expected[key]))
        body = step_body(step["action"], step["data"], items)
        blocks.append(f"## Шаг {step['id']}\n\n{body}")
    text = data.decode()
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    header = body_start(text.splitlines())
    end = newline if lines[records.slot].endswith("\n") else ""
    lines[records.slot] = "\n\n".join(blocks).replace("\n", newline) + end
    lines.insert(header - 1, "evidence: md-v1" + newline)
    candidate = "".join(lines).encode()
    try:
        parsed = decode(slug, candidate)
    except ValueError as exc:
        raise Problem("invalid_evidence", "target", str(exc)) from exc
    if list(parsed.values.items()) != list(expected.items()):
        raise Problem("roundtrip", "target", "Initial records or their order changed", "inspect")
    return candidate


def rewrite(path: str, data: bytes, records: Records, request: dict) -> tuple[bytes, dict]:
    """Produce one existing change operation, never a freestanding normative file."""
    op, target = request["op"], request["target"]
    if records.slot is not None:
        raise Problem("empty_draft", "op", "Use initialize for this new document")
    slug, local = target.split("#")
    group, _, item = local.partition("/")
    parent = f"{slug}#{group}"
    prior = records.values.get(target)
    fields = {key: request[key] for key in OPERATIONS[op][1] if key in request}
    if op.startswith("add_") and prior is not None and fields != prior:
        raise Problem("already_exists", "target", f"{target} already exists", "read")
    if (not op.startswith("add_") and prior is None) or (item and parent not in records.values):
        raise Problem("unknown_target", "target", f"Unknown address {target}", "read")
    if prior:
        for key in ("refs", "depends_on"):
            if key in fields and (lost := set(prior[key]) - set(fields[key])):
                raise Problem("would_drop", key, f"{target} would lose {sorted(lost)}", "review_change")
    value = {**(prior or {}), **fields}
    if prior == value:
        return data, {}

    original = data.decode("utf-8-sig").splitlines()
    operation = "replace-section"
    if slug.startswith("nfr-"):
        section = "## НФТ " + group
        payload = f"deadline_s: {value['deadline_s']}"
        if prior is None:
            payload = f"{section}\n\n{payload}"
            section = "## НФТ " + next(reversed(records.values)).split("#")[1]
            operation = "add-section"
    else:
        section = "## Шаг " + group
        # Keep untouched observations verbatim, including the author's ordering of refs.
        items = {key: original[records.lines[key] - 1] for key in records.values if key.startswith(parent + "/")}
        if item:
            if prior and fields.keys() == {"expect"}:
                label, _, text = items[target].partition(": ")
                items[target] = label + ": " + value["expect"] + text[len(prior["expect"]):]
            else:
                items[target] = observation(item, **value)
        payload = step_body(**(records.values[parent] if item else value), observations=items.values())
    block = dict(path=path, section=section, operation=operation, after=payload)
    try:
        candidate = apply_block(data, block)
        actual = decode(slug, candidate)
    except ValueError as exc:
        field = next(iter(fields)) if len(fields) == 1 else "target"
        raise Problem("invalid_evidence", field, str(exc)) from exc
    expected = {**records.values, target: value}
    if actual.values != expected or [k for k in actual.values if k in records.values] != list(records.values):
        raise Problem("roundtrip", "target", "Re-reading the proposed section changed its meaning", "inspect")
    return candidate, block
