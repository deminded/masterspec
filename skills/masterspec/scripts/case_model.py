"""Portable test cases. The same grammar is used for authoring, review and migration."""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import PurePosixPath
import re

from case_yaml import mapping
from change_projection import header_text
from evidence_markdown import Document
from evidence_profile import Step, profile
from norm_coverage import (
    ARROW, EVIDENCE, SLUG, STEP_ID, TC_DIRS, Action, actions, bad_references, step_fields, substantive,
)


KINDS = {"tc-acc": "test-acceptance", "tc-int": "test-integration"}
CRITICALITY = ("low", "medium", "high")
TAXONOMY = {
    "scope": {"function", "integration", "e2e"},
    "objectives": {"functional", "compatibility", "performance", "resilience", "observability",
                   "operability", "security", "data-integrity", "usability", "accessibility"},
    "path": {"happy", "alternative", "rejection", "fault", "recovery"},
    "techniques": {"contract", "load", "fault-injection", "boundary-values", "state-transition",
                   "concurrency", "decision-table"},
    "impact": {"isolated", "disruptive", "destructive"},
}
ROLES = {"prepare", "control", "stimulate", "observe", "restore"}
TARGET = re.compile(rf"{ARROW}((?:api|cmp|data|scn|ui-view|lp|fn|nfr|rules|alg)-{SLUG}"
                    r"(?:/[a-zA-Z0-9][a-zA-Z0-9_.-]*)?)\x60?")
INTERNAL = re.compile(r"\b(?:(?:внутренн|диагностическ)\w* (?:журнал|лог)\w*|лог(?:и|ах|ов|ам|е)?|"
                      r"traces?|logs?|stacktrace|(?:метрик|трассировк)(?:[аиуе]|ах|ам|ой|ами)?)\b", re.I)
AUDIT = r"журнал\w*\s+аудита"
DIAGNOSTIC = re.compile(rf"{INTERNAL.pattern}|\b{AUDIT}\b", re.I)
PARTICIPANT = r"(?:пользователь|клиент|инициатор)"
VISIBLE_TO = r"доступн\w+\s+(?:клиенту|инициатору|пользователю)"
PUBLIC_AUDIT = re.compile(
    rf"\b(?:{AUDIT}\s+(?:личного кабинета|пользователя|клиента)|"
    rf"{VISIBLE_TO}\s+{AUDIT}|{AUDIT},?\s+{VISIBLE_TO}|"
    rf"в\s+личном\s+кабинете\s+{PARTICIPANT}\s+видит\s+в\s+{AUDIT}|"
    rf"{PARTICIPANT}\s+видит\s+в\s+сво[её]м\s+{AUDIT})\b", re.I)
FIXTURE = re.compile(r"\b(?:(?:correlation[-_]?id|expected-event|time-window|fixture)\s*[:=]|"
                     r"(?:stub|live-e2e|production-like|synthetic|заглушк\w*|"
                     r"operationId|SQL|БД|gRPC|Kafka|HTTP|REST|endpoint|эндпоинт\w*)\b|"
                     r"(?:GET|POST|DELETE|PUT|PATCH)\s+/)", re.I)
IMPLEMENTATION = re.compile(
    r"\b(?:kubectl|curl|docker\s+(?:exec|run)|wiremock|sbermock|postman|localhost|"
    r"DEV|ИФТ|НТ|АТ|"
    r"SELECT\s+.+?\s+FROM|UPDATE\s+\w+\s+SET|DELETE\s+FROM)\b|https?://", re.I)
LOWER_LAYER = re.compile(rf"\b(?:cmp|scn|alg|api|data|lp|ui-view|tc-int|tc-flt|trace|cmap|dmap|cd)-{SLUG}\b")
OWNER = re.compile(rf"{ARROW}((?:fn|nfr|rules|cmp|scn|alg|api|data|lp|ui-view|tc-flt)-{SLUG})(?![\w-])")


def sections(text: str | Document) -> dict[str, list[str]]:
    document = Document(text) if isinstance(text, str) else text
    groups = {"": []}
    title = ""
    for i, line in enumerate(document.case_lines()):
        if i in document.sections:
            title = document.sections[i]
            if title in groups and title in {"Проверяет", "Классификация", "Шаги выполнения", "Поверхности",
                                              "Ограничения воздействия"}:
                raise ValueError(f"duplicate section: {title}")
            groups.setdefault(title, [])
        elif line.strip():
            groups[title].append(line.strip())
    return groups


def fields(acceptance: bool) -> tuple[str, ...]:
    return ("scope", "objectives", "path") if acceptance else tuple(TAXONOMY)


def case_actions(text: str | Document, *, old_spacing=False) -> list[Action]:
    """Every visible numbered step must participate, even without an existing ID."""
    return list(actions(text, strict=True, old_spacing=old_spacing))


def classification(lines: list[str], acceptance: bool, errors: list[str]) -> dict:
    result = {}
    seen = set()
    required = fields(acceptance)
    for line in lines:
        match = re.fullmatch(r"- ([a-z]+):\s*(.+)", line)
        if not match or match[1] not in required or match[1] in seen:
            errors.append(f"unexpected or duplicate classification field: {line}")
            continue
        name, raw = match.groups()
        seen.add(name)
        if raw == "OPEN":
            errors.append(f"{name}: decision required")
            continue
        multi = name in ("objectives", "techniques")
        if multi and not re.fullmatch(r"\[.*\]", raw):
            errors.append(f"{name}: expected a bracketed list")
            continue
        values = [v.strip() for v in raw[1:-1].split(",")] if multi else [raw]
        if multi and not raw[1:-1].strip():
            values = []
        if (len(set(values)) != len(values) or (not values and name != "techniques")
                or not set(values) <= TAXONOMY[name]):
            errors.append(f"{name}: invalid or duplicate value in {raw}")
            continue
        result[name] = values if multi else raw
    for name in required:
        if name not in seen:
            errors.append(f"missing valid classification field: {name}")
    return result


@dataclass
class Case:
    path: str
    slug: str
    acceptance: bool
    revision: str
    title: str = ""
    factory: str = ""
    owner: str = ""
    status: str = ""
    criticality: str = ""
    legacy: bool = True
    labels: dict = field(default_factory=dict)
    steps: dict[str, list[str]] = field(default_factory=dict)
    observed_steps: dict[str, Step] = field(default_factory=dict)
    preconditions: dict[str, list[str]] = field(default_factory=dict)
    surfaces: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)

    @property
    def references(self):
        return {key for refs in self.steps.values() for key in refs}

    @property
    def active(self):
        return self.status != "deprecated"

    @property
    def tags(self):
        tags = {"tc-acc" if self.acceptance else "tc-int"}
        if self.criticality in CRITICALITY:
            tags.add(self.criticality)
        if self.criticality == "high":
            tags.add("critical")
        if set(self.labels.get("objectives", [])) - {"functional"}:
            tags.add("nonfunctional")
        if self.labels.get("path") in ("rejection", "fault"):
            tags.add("negative")
        for value in self.labels.values():
            tags.update(value if isinstance(value, list) else [value])
        return sorted(tags)


def check_surfaces(case: Case, groups: dict) -> None:
    seen = set()
    unresolved = []
    table = groups.get("Поверхности", [])
    for number, line in enumerate(table):
        cells = [cell.strip().strip(chr(96)) for cell in re.split(r"(?<!\\)\|", line)[1:-1]]
        if not line.startswith("|") or not line.endswith("|") or len(cells) != 4:
            case.errors.append("expected a four-column surface table")
            continue
        if number == 0 and cells == ["Шаг", "Роль", "Поверхность", "Условие"]:
            continue
        if number == 1 and all(re.fullmatch(r":?-+:?", x) for x in cells):
            continue
        if number < 2:
            case.errors.append("expected surface table header and separator")
        step, role, target, condition = cells
        owner = TARGET.fullmatch(target)
        if step not in case.steps or step in seen:
            case.errors.append(f"unknown or duplicate surface step: {step}")
        seen.add(step)
        if (role, target, condition) == ("OPEN", "OPEN", "OPEN"):
            unresolved.append(step)
            continue
        if role not in ROLES or not owner or not substantive(condition):
            case.errors.append(f"{step}: expected role, -> owner[/point] and observable condition")
            continue
        case.surfaces.append(dict(step=step, role=role, target=owner[1], condition=condition))
    if unresolved:
        case.errors.append("surface decisions required: " + ", ".join(unresolved))
    if missing := case.steps.keys() - seen:
        case.errors.append(f"missing surface bindings: {sorted(missing)}")
    if not case.surfaces:
        if not table:
            case.errors.append("missing Поверхности with ordered step bindings")
        return
    order = {step: i for i, step in enumerate(case.steps)}
    case.surfaces.sort(key=lambda s: order.get(s["step"], -1))
    controls = set()
    restoring = False
    work_after_control = True
    for surface in case.surfaces:
        role, target = surface["role"], surface["target"]
        step = case.observed_steps.get(surface["step"])
        if step and not step.references and role not in ("prepare", "control", "restore"):
            case.errors.append(f"line {step.line}: {step.id}: {role} needs a product basis, got -> —")
        if role == "restore":
            restoring = True
            controls.discard(target)
            if case.steps.get(surface["step"]):
                case.errors.append(f"{surface['step']}: cleanup is not product evidence")
        elif restoring:
            case.errors.append("unconditional restore steps must come last")
        if role == "control":
            controls.add(target)
            work_after_control = False
        if role in ("stimulate", "observe"):
            work_after_control = True
    if not work_after_control:
        case.errors.append("missing stimulus or observation after control")
    if controls:
        case.errors.append(f"control without paired restore: {sorted(controls)}")
    roles = {s["role"] for s in case.surfaces}
    if not roles.intersection({"stimulate", "observe"}):
        case.errors.append("missing stimulus or observation")
    if "fault-injection" in case.labels.get("techniques", []) and "control" not in roles:
        case.errors.append("fault-injection needs explicit control")
    if case.labels.get("impact") in ("disruptive", "destructive") or "control" in roles:
        if not restoring:
            case.errors.append("missing unconditional restore")
        limits = groups.get("Ограничения воздействия", [])
        for name in ("Область", "Остановка", "Восстановление"):
            values = [line.split(":", 1)[1].strip() for line in limits if line.startswith(f"- {name}:")]
            if len(values) != 1 or not substantive(values[0]):
                case.errors.append(f"missing explicit Ограничения воздействия / {name}")


def check_acceptance(case: Case, basis: str) -> None:
    """Local AC numbers are only unique within their owning function."""
    results = {key for key in case.references if key.startswith("fn-")}
    if not results:
        case.errors.append("acceptance needs a step result linked to -> fn-…#AC-…")
    declared = {key for key in EVIDENCE.findall(basis) if key.startswith("fn-")}
    owners = {slug for slug in OWNER.findall(basis) if slug.startswith("fn-")}
    if not owners:
        owners = {key.split("#")[0] for key in results}
    for line in basis.splitlines():
        local = re.findall(r"\b(?:AC-[A-Za-z0-9-]+|A[0-9]+)\b", EVIDENCE.sub("", line))
        if not local:
            continue
        names = {slug for slug in OWNER.findall(line) if slug.startswith("fn-")} or owners
        if len(names) != 1:
            case.errors.append(f"ambiguous acceptance claim {local}: specify -> fn-…#AC-…")
            continue
        name, = names
        declared.update(name + "#" + claim for claim in local)
    for key in sorted(declared - results):
        case.errors.append(f"{key}: acceptance claim without a step result")


def parse_case(path: str, data: bytes, *, old_spacing=False) -> Case:
    """Parse data even when incomplete. Failed and old cases remain visible in the inventory."""
    slug = PurePosixPath(path).stem
    acceptance = slug.startswith("tc-acc-")
    kind = "tc-acc" if acceptance else "tc-int"
    revision = sha256(data.replace(b"\r\n", b"\n")).hexdigest()
    case = Case(path, slug, acceptance, revision)
    if path != TC_DIRS[0 if acceptance else 1] + slug + ".md" or not re.fullmatch(kind + "-" + SLUG, slug):
        case.errors.append("case must have a canonical flat path and slug")
    try:
        text = data.decode("utf-8-sig")
        document = Document(text)
        body = "\n".join(document.case_lines())
        case.legacy = "Классификация" not in document.sections.values()
        groups = sections(document)
        meta = mapping(header_text(text), line_offset=1)
        if profile(text, slug):
            context = ("Граница наблюдения", "Предварительные действия", "Условия и границы проверки")
            case.preconditions = {key: groups[key] for key in context if key in groups}
    except ValueError as exc:
        case.errors.append(str(exc))
        return case
    if meta.get("type") not in (kind, KINDS[kind]) or meta.get("slug") != slug:
        case.errors.append("case type or slug does not match path")
    for name in ("status", "factory", "criticality", "owner"):
        if isinstance(meta.get(name), str):
            setattr(case, name, meta[name])
    if case.status not in ("actual", "draft", "deprecated") or not case.factory:
        case.errors.append("expected status and factory")
    if case.criticality not in CRITICALITY:
        case.errors.append("missing or invalid criticality")
    case.sources = sorted(set(OWNER.findall(body)))
    for title, lines in groups.items():
        if title != "Шаги выполнения":
            case.errors.extend(f"invalid reference: {token}" for token in bad_references("\n".join(lines)))
    if heading := re.search(r"(?m)^#\s+(.+)$", body):
        case.title = heading[1].strip()
    if case.legacy:
        case.errors.append("missing ## Классификация (preview /mspx-migrate cases)")
    else:
        case.labels = classification(groups["Классификация"], acceptance, case.errors)
    if "MIGRATE-TODO" in text:
        case.errors.append("unresolved MIGRATE-TODO")
    if IMPLEMENTATION.search("\n".join(document.lines)) or re.search(r"(?m)^[ \t]{0,3}(?:\x60{3}|~{3})", text):
        case.errors.append("move environment instructions or implementation out of the case")
    content = "\n".join(line for title, lines in groups.items() if title != "Классификация" for line in lines)
    # A named customer view is a possible acceptance surface. It never excuses
    # a separate internal log or a diagnostic qualifier in the same sentence.
    if acceptance and (INTERNAL.search(content) or DIAGNOSTIC.search(PUBLIC_AUDIT.sub("", content))
                       or FIXTURE.search(content) or LOWER_LAYER.search(content)
                       or "Поверхности" in groups or "Ограничения воздействия" in groups):
        case.errors.append("acceptance needs a participant-visible outcome, without internal diagnostics or spec references")
    try:
        items = case_actions(document, old_spacing=old_spacing)
    except ValueError as exc:
        case.errors.append(str(exc))
        return case
    for action in items:
        if len(action.anchors) != 1 or not re.fullmatch(STEP_ID, action.anchors[0]):
            case.errors.append(f"line {action.line + 1}: expected one stable step ID")
            continue
        step = action.anchors[0]
        if step in case.steps:
            case.errors.append(f"duplicate step ID: {step}")
            continue
        try:
            verb, _, expected = step_fields(action.block)
        except ValueError as exc:
            case.errors.append(f"{step}: {exc}")
            continue
        if isinstance(action.block, Step):
            case.observed_steps[step] = action.block
            refs = sorted(action.block.references)
            if acceptance and not refs:
                case.errors.append(f"line {action.block.line}: {step}: acceptance outcome needs a basis")
            for obs in action.block.observations:
                if not acceptance and DIAGNOSTIC.search(obs.expect) and not any(
                        ref.startswith(("nfr-", "rules-")) for ref in obs.refs):
                    case.errors.append(f"line {obs.line}: {step}/{obs.id}: diagnostic assertion needs its own NFR or rule")
        else:
            refs = sorted(set(EVIDENCE.findall(expected)))
        if not acceptance and DIAGNOSTIC.search(verb + " " + expected) and not any(
                ref.startswith(("nfr-", "rules-")) for ref in refs):
            case.errors.append(f"{step}: diagnostic assertion needs -> nfr-…#NFR-… or -> rules-…#R-…")
        case.steps[step] = refs
    if not case.steps:
        case.errors.append("no addressable steps in Шаги выполнения")
    if acceptance:
        check_acceptance(case, "\n".join(groups.get("Проверяет", [])))
    else:
        check_surfaces(case, groups)
        techniques = case.labels.get("techniques", [])
        if "observability" in case.labels.get("objectives", []) and not any(
                key.startswith(("nfr-", "rules-")) for key in case.references):
            case.errors.append("observability needs a result linked to a diagnostic requirement or rule")
        if "load" in techniques and not re.search(rf"{ARROW}lp-{SLUG}\b", body):
            case.errors.append("load needs -> lp-…")
        if "contract" in techniques and not any(s["target"].startswith("api-") and "/" in s["target"]
                                                and s["role"] in ("stimulate", "observe") for s in case.surfaces):
            case.errors.append("contract needs a surface linked to an API operation")
        if not case.references and "contract" not in techniques:
            case.errors.append("expected a result linked to a clause or fault row")
        faults = {key for key in EVIDENCE.findall(body) if key.startswith("tc-flt-")}
        if faults - case.references:
            case.errors.append(f"fault reference missing on expected result: {sorted(faults - case.references)}")
        negative = {f for f in faults if not f.endswith("/FLT-000")}
        branch = case.labels.get("path")
        if len(faults) > 1:
            case.errors.append("split different fault rows into independently verifiable cases")
        internal_fault = (not any(s.startswith(("api-", "tc-flt-")) for s in case.sources)
                          and any(key.startswith(("nfr-", "rules-", "alg-", "scn-")) for key in case.references))
        if branch and ((branch == "fault" and not (negative or internal_fault))
                       or (negative and branch not in ("fault", "rejection", "recovery"))):
            case.errors.append("fault path and non-control FLT reference disagree")
    return case
