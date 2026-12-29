"""Extract call and outcome IDs at their point of definition, including diagram sidecars."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import PurePosixPath
import re
from xml.etree import ElementTree

from case_yaml import mapping
from change_projection import declared_review_sidecar, header_text
from evidence_markdown import Document, parser
from norm_coverage import ARROW, SLUG, clauses, scenario_step, table_cells

DIAGRAM_NOTATIONS = ("sequence", "workflow", "bpmn")
ID = r"[A-Za-z0-9][A-Za-z0-9_-]*"
API = re.compile(rf"{ARROW}(api-{SLUG})(?:/([A-Za-z0-9][A-Za-z0-9_.-]*))?(?![\w/-])")
INTERNAL = re.compile(rf"\[internal:({SLUG})\]")
OUTCOME = re.compile(rf"\[outcome:({ID})\]")
STEP = re.compile(rf"\[call:({ID})\]")


@dataclass
class Call:
    step: str
    target: str
    write: bool
    codes: set[str] = field(default_factory=set)


@dataclass
class Scenario:
    calls: list[Call] = field(default_factory=list)
    outcomes: dict[str, str] = field(default_factory=dict)
    labels: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def call(self, step: str, line: str) -> None:
        apis = API.findall(line)
        internal = INTERNAL.findall(line)
        flags = re.findall(r"\[(read|write)\]", line)
        if not (apis or internal or flags or "[internal:" in line or "[call:" in line):
            return
        if not step or len(apis) + len(internal) != 1 or len(flags) != 1:
            self.errors.append(f"{step or line}: expected one call with step ID, operation and [read] or [write]")
            return
        codes = set()
        if apis:
            if "[codes:" in line:
                self.errors.append(f"{step}: API codes must be declared only in the operation registry")
            api, operation = apis[0]
            if not operation:
                self.errors.append(f"{step} {api}: missing operationId")
            target = f"{api}/{operation}"
        else:
            target = "internal:" + internal[0]
            if "[codes:" in line:
                matches = re.findall(r"\[codes:([^\]]*)\]", line)
                codes = {part.strip() for raw in matches for part in raw.split(",")}
                if len(matches) != 1 or not all(re.fullmatch(r"[a-zA-Z0-9_.-]+", c) for c in codes):
                    self.errors.append(f"{step} {target}: invalid [codes:...]")
        if any(call.step == step for call in self.calls):
            self.errors.append(f"{step}: duplicate call step")
        self.calls.append(Call(step, target, flags[0] == "write", codes))

    def outcome(self, name: str, line: str) -> None:
        key = "transition-" + name
        if not re.fullmatch(ID, name) or key in self.outcomes:
            self.errors.append(f"{name}: missing, invalid or duplicate transition ID")
        else:
            self.outcomes[key] = line


def _bpmn(raw: str, result: Scenario) -> None:
    try:
        tree = ElementTree.fromstring(raw)
    except ElementTree.ParseError as exc:
        result.errors.append(f"invalid BPMN: {exc}")
        return
    flows = []
    for node in tree.iter():
        kind = node.tag.rsplit("}", 1)[-1]
        if kind == "sequenceFlow":
            flows.append(node)
        elif kind.casefold().endswith("task") or kind in ("callActivity", "sendEvent"):
            docs = [child.text or "" for child in node if child.tag.rsplit("}", 1)[-1] == "documentation"]
            label = " ".join([node.get("name", ""), *docs])
            result.labels.append(label)
            result.call(node.get("id", ""), label)
    sources = Counter(flow.get("sourceRef") for flow in flows)
    for flow in flows:
        if sources[flow.get("sourceRef")] > 1 or flow.get("name") or len(flow):
            result.labels.append(flow.get("name", ""))
            result.outcome(flow.get("id", ""), ElementTree.tostring(flow, encoding="unicode"))


# The two diagram grammars attach labels differently. Anchor the edge at
# its endpoints so an arrow *inside* quoted text or a node cannot be an edge.
_QUOTED = r'"(?:[^"\\]|\\.)*"'
_SHAPE = rf'(?:[\[({{]+(?:{_QUOTED}|[^"\[\](){{}}])*[\])}}]+)'
_NODE_CLASS = r':::[\w-]+'
_NODE = rf'[\w.][\w.-]*?(?:\s*{_SHAPE})?(?:{_NODE_CLASS})*'
_ARROW = r'(?:<?[-=.]+>+|<-+|o--o)'
# Unrecognized node syntax must not hide an outgoing edge. Only inspect
# operators outside node labels and quoted text such as click tooltips.
_WORKFLOW_LITERAL = re.compile(rf'{_SHAPE}|{_QUOTED}')
_WORKFLOW_OPERATOR = re.compile(rf'{_ARROW}|--\s|---|~~~|[ox]?--[ox]')
# Accessibility text is prose, even when it contains an arrow.
_WORKFLOW_TEXT = re.compile(r"^acc(?:Title|Descr)\s*:")
_WORKFLOW = re.compile(
    rf'^{_NODE}\s*(?:{_ARROW}\s*(?:\|(?P<label>[^|]*)\|)?'
    rf'|--\s+(?P<text>.+?)\s+-->)\s*{_NODE}\s*;?$'
)
_PARTICIPANT = r'(?:"[^"]+"|[\w.][\w.-]*?)'
_MESSAGE = re.compile(
    rf'^{_PARTICIPANT}\s*(?:<?[-=.]+[>x)]+|<+[-=.]+|--?)\s*[+-]?{_PARTICIPANT}\s*:\s*(.*)$'
)
_DECISION = re.compile(r"^(?:alt|else|opt|break)\b(.*)$", re.I)


def _diagram(kind: str, raw: str, result: Scenario) -> None:
    if not raw.strip():
        result.errors.append(f"{kind}: missing diagram")
    raw = re.sub(r"/'.*?'/", "", raw, flags=re.S)  # PlantUML block comments
    if kind == "workflow":
        raw = re.sub(r"(?m)^[ \t]*accDescr\s*\{[^}]*\}", "", raw)
    note = False
    for line in raw.splitlines():
        line = line.partition("%%")[0].strip()
        if note:
            note = not re.fullmatch(r"end\s*note", line, re.I)
            continue
        if kind == "sequence" and re.match(r"^note\s+(?:left|right|over)\b", line, re.I):
            note = ":" not in line
            continue
        if line.startswith(("'", "//")) or (kind == "workflow" and _WORKFLOW_TEXT.match(line)):
            continue
        decision = kind == "sequence" and _DECISION.match(line)
        if decision:
            label = decision[1]
        elif kind == "sequence" and (message := _MESSAGE.match(line)):
            label = message[1]
        elif kind == "workflow" and (edge := _WORKFLOW.match(line)):
            label = edge["label"] or edge["text"] or ""
        else:
            if kind == "workflow" and line != "---" and _WORKFLOW_OPERATOR.search(_WORKFLOW_LITERAL.sub(" ", line)):
                # Retain possible dependencies so changing a referenced rule
                # surfaces the invalid edge during release-scoped validation.
                result.labels.append(line)
                result.errors.append(f"{line}: unsupported workflow edge, use one transition per line")
            elif STEP.search(line) or OUTCOME.search(line):
                result.errors.append(f"{line}: detached transition ID")
            continue
        label = label.strip().strip('"')
        if STEP.findall(line) != STEP.findall(label) or OUTCOME.findall(line) != OUTCOME.findall(label):
            result.errors.append(f"{line}: detached transition ID")
        result.labels.append(label)
        calls = STEP.findall(label)
        if len(calls) > 1:
            result.errors.append(f"{line}: one call per transition")
        result.call(calls[0] if calls else "", label)
        ids = OUTCOME.findall(label)
        if decision or (kind == "workflow" and not calls):
            if len(ids) != 1:
                result.errors.append(f"{line}: expected one [outcome:ID] per transition")
        for identity in ids:
            result.outcome(identity, line)


def scenario_rows(document: Document):
    """Yield visible top-level Markdown data rows with their actual table headings."""
    section = ""
    for pos, line in enumerate(document.lines):
        section = document.sections.get(pos, section)
        if pos not in document.table_headers:
            continue
        headers = table_cells(document.lines[document.table_headers[pos]])
        cells = table_cells(line)
        if headers and cells and any(cells):
            yield section, headers, cells, line


def pull_rules(document: Document):
    for section, headers, cells, line in scenario_rows(document):
        title = re.sub(r"^\d+[.)]\s+", "", section).casefold()
        if title in {"", "правила реакции", "правила"} and headers[0].casefold() == "rule-id":
            yield cells[0], line


def notation_of(text: str):
    header = header_text(text)
    return mapping(header).get("notation", "yaml-graph") if header else "yaml-graph"


def parse_scenario(snapshot, path: str, *, document=None) -> Scenario:
    result = Scenario()
    data = snapshot[path]
    text = data.decode("utf-8-sig")
    slug = PurePosixPath(path).stem
    notation = notation_of(text)
    document = document or Document(text)
    active = ""
    if notation in DIAGRAM_NOTATIONS:
        carrier = declared_review_sidecar(data)
        if carrier:
            key = str(PurePosixPath(path).with_name(carrier))
            if key not in snapshot:
                result.errors.append(f"missing scenario sidecar {key}")
                return result
            raw = snapshot[key].decode("utf-8-sig")
        else:
            raw = "\n".join(token.content for token in parser().parse(text)
                            if token.type == "fence" and token.info.strip().casefold() in {"mermaid", "plantuml"})
        if notation == "bpmn":
            _bpmn(raw, result)
        else:
            _diagram(notation, raw, result)
        participants = set()
        for pos, line in enumerate(document.lines):
            active = document.sections.get(pos, active)
            if active == "Участники":
                participants.update(api for api, _ in API.findall(line))
        seen = {call.target.partition("/")[0] for call in result.calls if call.target.startswith("api-")}
        for api in sorted(seen ^ participants):
            result.errors.append(f"{api}: calls in diagram and Участники disagree")
    elif notation == "pull-rules":
        seen = set()
        for identity, line in pull_rules(document):
            if not re.fullmatch(ID, identity):
                result.errors.append(f"{line}: missing or invalid rule-id")
                continue
            if identity in seen:
                result.errors.append(f"{line}: duplicate rule-id {identity}")
                continue
            seen.add(identity)
            result.call(identity, line)
            for side in ("yes", "no"):
                result.outcome(f"{identity}-{side}", line)
        if not seen and not result.errors:
            result.errors.append("pull-rules: missing reaction table with rule-id")
    else:
        for key, statement in clauses(slug, data, reject_duplicates=True).items():
            result.outcomes[key.split("#", 1)[1]] = statement
        for pos, line in enumerate(document.lines):
            if pos in document.sections:
                active = document.sections[pos]
                continue
            if active not in ("Ветвления", "Последовательность шагов") or not line.strip():
                continue
            key = scenario_step(line, pos + 1)
            if active == "Ветвления":
                if not key and line == line.lstrip() and not line.startswith("N/A"):
                    result.errors.append(f"{line}: unnumbered scenario outcome")
                if key:
                    key = "branch-" + key
            result.call(key, line)
    return result
