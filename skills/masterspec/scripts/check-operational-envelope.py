#!/usr/bin/env python3
"""Deterministic hard gate for masterspec operational-envelope coverage."""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
import xml.dom.minidom as minidom
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from xml.parsers.expat import ExpatError

try:
    import yaml
except ImportError as exc:
    yaml = None
    _YAML_IMPORT_ERROR = str(exc)
else:
    _YAML_IMPORT_ERROR = None


_CONTRACT_VALIDATION = None
if yaml is not None:
    scripts = str(Path(__file__).resolve().parent)
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from case_index import CaseIndex, case_paths, read_snapshot
    from case_model import classification, sections
    from evidence_markdown import Document
    from norm_coverage import actions, clauses, step_fields
    from scenario_coverage import check_completeness, oe_references, steps_by_scenario
    from algorithm_basis import check_algorithms

    _CONTRACT_SPEC = importlib.util.spec_from_file_location(
        "masterspec_contract_validation", Path(__file__).with_name("contract_validation.py")
    )
    assert _CONTRACT_SPEC is not None and _CONTRACT_SPEC.loader is not None
    _CONTRACT_VALIDATION = importlib.util.module_from_spec(_CONTRACT_SPEC)
    _CONTRACT_SPEC.loader.exec_module(_CONTRACT_VALIDATION)


def dependency_error(scope: str) -> str | None:
    """Check the selected layer's runtime before reading factory artifacts."""
    error = _YAML_IMPORT_ERROR
    if error is None:
        try:
            from markdown_it import MarkdownIt
        except ImportError as exc:
            error = str(exc)
    if error is None and scope in ("spec", "code"):
        try:
            from jsonschema import validators
            from jsonschema_specifications import REGISTRY
            from referencing import Registry, Resource
            from referencing.jsonschema import DRAFT4, DRAFT7, DRAFT202012
        except ImportError as exc:
            error = str(exc)
    if error is None:
        return None
    requirements = Path(__file__).resolve().with_name("requirements.txt")
    return (
        f"Python verification dependencies unavailable ({error}); "
        f'run: python -m pip install -r "{requirements}"'
    )


EXPECTED = (
    "OE-LOAD",
    "OE-INPUT",
    "OE-EVIDENCE",
    "OE-SOURCES",
    "OE-SECURITY",
    "OE-RESILIENCE",
    "OE-DELIVERY",
    "OE-CONTROL",
)
CRITICALITY_WEIGHTS = {"low": 1, "medium": 3, "high": 5}
CRITICALITY_RANK = {"low": 1, "medium": 2, "high": 3}
CATALOG_COVERAGE_RANK = {"single-fault": 1, "dependent-pairs": 2, "pairwise": 3}
CRITICALITY_MIN_COVERAGE = {"low": 1, "medium": 2, "high": 3}
FIELD_NAMES = ("Статус", "Контракт", "Основание", "Проверка")
DELIVERY_FIELDS = ("delivery_owner", "delivery_decision")
# Дисциплина слоёв: требования code-free. Ловим код-артефакты в полях OE-граней —
# имена файлов (.py), leading-underscore идентификаторы (_RE/_unwrap), SCREAMING_SNAKE-константы.
CODE_ARTIFACT = re.compile(r"\.py\b|\b_[A-Za-z]\w*[A-Za-z0-9]\b|\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b")
BOUNDARY_FIELD = "Внешний инициатор/канал"
INTERNAL_ONLY = "OE: N/A — internal-only"
OE_REF = re.compile(r"->\s*(fn-[a-z0-9-]+)/(?P<oe>OE-[A-Z]+)\b")
SCN_REF = re.compile(r"(?:->|→)\s*(scn-[a-z0-9-]+)\b")
FN_REF = re.compile(r"(?:->|→)\s*(fn-[a-z0-9-]+)\b")
API_REF = re.compile(r"(?:->|→)\s*(api-[a-z0-9-]+)\b")
TC_INT_REF = re.compile(r"(?:->|→)\s*(tc-int-[a-z0-9-]+)\b")
FAULT_REF = re.compile(r"(?:->|→)\s*(tc-flt-[a-z0-9-]+)/(?P<fault>FLT-[A-Z0-9-]+)\b")
AC_ID = r"(?:AC-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*|A[0-9]+)"
AC_REF = re.compile(rf"(?<![\w-]){AC_ID}(?![\w-])")
COMMENT = re.compile(r"<!--.*?-->", re.S)
PLACEHOLDER = re.compile(r"<[^>]+>|\b(?:TBD|TODO|placeholder)\b|…", re.I)

# Форма артефактов спеки (form-detector). notation сценария валидируется по ОТКРЫТОМУ реестру
# scenario-notation-registry.md (ADR-расширяемый), не по зашитому enum. form алгоритма — закрытый
# канонический набор (meta_model §6.3.3 / patterns/sidecar-formats.md).
NOTATIONS_NO_SIDECAR = frozenset({"yaml-graph", "pull-rules"})
NOTATION_SIDECAR_REQUIRED = frozenset({"bpmn"})
DEFAULT_NOTATIONS = frozenset({"yaml-graph", "sequence", "workflow", "bpmn", "pull-rules"})
ALG_FORMS = frozenset({"procedural", "decision-table"})
ALG_FORM_SIDECAR_OK = frozenset({"decision-table"})
# Согласованность notation/form ↔ sidecar_format: объявленный формат обязан соответствовать нотации.
NOTATION_FORMAT_PREFIX = {"bpmn": ("bpmn",), "sequence": ("mermaid", "plantuml"), "workflow": ("mermaid",)}
ALG_FORM_FORMAT_PREFIX = {"decision-table": ("dmn",)}
MIGRATE_TODO = re.compile(r"MIGRATE-TODO|x-migrate-todo", re.I)
CODE_FENCE = re.compile(r"```")
NOTATION_HEADING = re.compile(r"(?m)^###\s+`([a-z0-9-]+)`")
# Мета-секции сценария: ссылка на api тут — не вызов (маппинг/связи/проверка), а описание.
# Исключаются при notation-aware извлечении api-вызовов у ненумерованных нотаций.
SCENARIO_META_SECTIONS = frozenset({
    "Связи",
    "Реализация контракта живой эксплуатации",
    "Реализация контракта живой эксплуатации (OE)",
    "Проверка",
})
# Секции yaml-graph, несущие ВЫЗОВЫ (нумерованные шаги/ветвления). api-ссылка вне них
# (Цель/Предусловия/Постусловия) — не вызов. «Последовательность шагов» — источник нумерации для O_T4.
YAML_GRAPH_STEP_SECTION = "Последовательность шагов"
YAML_GRAPH_CALL_SECTIONS = (YAML_GRAPH_STEP_SECTION, "Ветвления")


@dataclass(frozen=True)
class Facet:
    function: str
    oe: str
    status: str
    criticality: str
    path: Path
    acceptance_resolved: bool = True
    delivery_owner: str = "factory"

    @property
    def ref(self) -> tuple[str, str]:
        return self.function, self.oe

    @property
    def weight(self) -> int:
        return CRITICALITY_WEIGHTS[self.criticality]


@dataclass(frozen=True)
class TestCase:
    slug: str
    kind: str
    criticality: str
    path: Path
    function_refs: set[str]
    oe_refs: set[tuple[str, str]]
    scenario_refs: set[str]
    fault_refs: set[tuple[str, str]]


@dataclass(frozen=True)
class FaultRow:
    fault_id: str
    injection: str
    mode: str
    other_state: str
    expected: str
    feasibility: str
    test: str


@dataclass(frozen=True)
class Heading:
    level: int
    title: str
    line: int


def without_comments(text: str) -> str:
    """Remove comments before parsing fields or scanning cross-references."""
    return COMMENT.sub("", text)


def markdown_lines(text: str) -> list[str]:
    """Return Markdown source lines outside fenced code blocks."""
    result: list[str] = []
    fence: str | None = None
    for line in without_comments(text).splitlines():
        stripped = line.lstrip()
        marker = stripped[:3]
        if marker in ("```", "~~~"):
            if fence is None:
                fence = marker
            elif marker == fence:
                fence = None
            result.append("")
            continue
        result.append("" if fence else line)
    return result


def heading_of(line: str, line_number: int) -> Heading | None:
    """Parse an ATX heading without depending on its incidental Markdown styling."""
    stripped = line.lstrip()
    level = len(stripped) - len(stripped.lstrip("#"))
    if not 1 <= level <= 6 or len(stripped) == level or not stripped[level].isspace():
        return None
    title = stripped[level:].strip().rstrip("#").strip()
    return Heading(level, title, line_number)


def headings_in(lines: list[str]) -> list[Heading]:
    return [heading for number, line in enumerate(lines) if (heading := heading_of(line, number))]


def bullet_body(line: str) -> str | None:
    """Normalize all CommonMark unordered-list markers: '-', '*' and '+'."""
    stripped = line.lstrip()
    if len(stripped) < 2 or stripped[0] not in "-*+" or not stripped[1].isspace():
        return None
    return stripped[2:].strip()


def field_start(line: str, allowed: tuple[str, ...]) -> tuple[str, str] | None:
    """Parse `**Field:** value`, `**Field**: value`, or an unbolded equivalent."""
    body = bullet_body(line)
    if body is None:
        return None
    normalized = body.replace("**", "").replace("__", "")
    if ":" not in normalized:
        return None
    name, value = normalized.split(":", 1)
    name = name.strip()
    if name not in allowed:
        return None
    return name, value.strip()


def fields_in(lines: list[str], allowed: tuple[str, ...]) -> dict[str, str]:
    """Collect named list fields and their continuation lines."""
    values: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines:
        parsed = field_start(line, allowed)
        if parsed:
            current, value = parsed
            values.setdefault(current, []).append(value)
            continue
        if current is not None and heading_of(line, 0) is None:
            body = bullet_body(line)
            values[current].append(body if body is not None else line.strip())
    return {
        name: " ".join(" ".join(parts).split()) if name in DELIVERY_FIELDS else clean(" ".join(parts))
        for name, parts in values.items()
    }


def clean(value: str) -> str:
    value = PLACEHOLDER.sub("", value)
    return " ".join(value.split()).strip(" -:|")


def slug_of(text: str, path: Path) -> str:
    match = re.search(r"(?m)^slug:\s*(fn-[a-z0-9-]+)\s*$", without_comments(text))
    return match.group(1) if match else path.stem


def frontmatter_value(text: str, name: str) -> str:
    source = without_comments(text)
    if not source.startswith("---\n"):
        return ""
    end = source.find("\n---\n", 4)
    if end < 0:
        return ""
    match = re.search(rf"(?m)^{re.escape(name)}:\s*(.*?)\s*$", source[4:end])
    return match.group(1).strip() if match else ""


def frontmatter_parsed(text: str) -> tuple[dict, str | None]:
    """Фронтматтер как YAML-mapping + причина невалидности. Битый фронтматтер НЕ должен молча
    трактоваться как пустой и обходить проверку формы (F1) — возвращаем ошибку, а не {}."""
    source = without_comments(text)
    if not source.startswith("---\n"):
        return {}, "missing frontmatter delimiters"
    end = source.find("\n---\n", 4)
    if end < 0:
        return {}, "unterminated frontmatter"
    try:
        data = yaml.safe_load(source[4:end])
    except yaml.YAMLError as exc:
        return {}, f"invalid YAML frontmatter ({exc.__class__.__name__})"
    if not isinstance(data, dict):
        return {}, "frontmatter is not a mapping"
    return data, None


def frontmatter_map(text: str) -> dict:
    return frontmatter_parsed(text)[0]


def fm(text: str, name: str) -> str:
    """Скалярное значение поля фронтматтера, распарсенного как YAML (пустая строка, если нет)."""
    value = frontmatter_map(text).get(name)
    return "" if value is None else str(value).strip()


def artifact_type(text: str) -> str:
    value = fm(text.lstrip("\ufeff"), "type")
    return {"tc-acc": "test-acceptance", "tc-int": "test-integration", "tc-flt": "test-fault-catalog"}.get(
        value, value
    )


def matches_artifact(path: Path, text: str, kind: str) -> bool:
    """Identity from artifact-routing.md: canonical type/alias or slug/file prefix."""
    aliases, prefix = {
        "function": (("function", "fn"), "fn-"),
        "decision-record": (("decision-record", "dr"), "dr-"),
    }[kind]
    return (
        fm(text, "type") in aliases
        or fm(text, "slug").startswith(prefix)
        or path.stem.startswith(prefix)
    )


def criticality_of(text: str, path: Path, errors: list[str]) -> str:
    value = frontmatter_value(text, "criticality")
    if value not in CRITICALITY_WEIGHTS:
        errors.append(
            f"{path}: criticality must be one of {', '.join(CRITICALITY_WEIGHTS)}, got {value!r}"
        )
        return "low"
    return value


def dated(text: str, field: str) -> str:
    value = frontmatter_value(text, field)
    return value if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) else ""


def business_reject_codes(text: str, path: Path) -> tuple[set[str], list[str]]:
    match = re.search(
        r"(?im)^\s*-\s*\*\*Business-reject codes:\*\*\s*(.*?)\s*$",
        "\n".join(markdown_lines(text)),
    )
    if not match:
        return set(), [f"{path}: missing explicit Business-reject codes registry"]
    value = match.group(1).strip()
    if re.match(r"^N/A\s*[—-]\s*\S", value, re.I):
        return set(), []
    codes = set(re.findall(r"`([A-Z][A-Z0-9_-]+)`", value))
    if not codes:
        return set(), [f"{path}: Business-reject codes must use backticked codes or reasoned N/A"]
    return codes, []


def scenario_behavioral_lines(text: str) -> list[str]:
    """Строки ПОВЕДЕНЧЕСКОЙ части сценария — без мета-секций (Связи, OE-таблица, Проверка),
    где ссылка на api — описание/маппинг, а не вызов. База и для шагов, и для ненумерованного извлечения."""
    lines = markdown_lines(text)
    headings = headings_in(lines)
    excluded: list[tuple[int, int]] = []
    for heading in headings:
        if heading.title in SCENARIO_META_SECTIONS:
            end = len(lines)
            for following in headings:
                if following.line > heading.line and following.level <= heading.level:
                    end = following.line
                    break
            excluded.append((heading.line, end))
    return [
        line
        for index, line in enumerate(lines)
        if not any(start <= index < stop for start, stop in excluded)
    ]


def scenario_section_lines(text: str, title: str) -> list[str]:
    """Строки тела конкретной секции сценария (по заголовку); [] если секции нет."""
    lines = markdown_lines(text)
    headings = headings_in(lines)
    for heading in headings:
        if heading.title == title:
            return section_lines(lines, heading, headings)
    return []


def scenario_api_steps(text: str) -> dict[str, set[str]]:
    # Нумерованные шаги с api-вызовами ТОЛЬКО из «Последовательность шагов» — оттуда же номера для O_T4.
    result: dict[str, set[str]] = {}
    for line in scenario_section_lines(text, YAML_GRAPH_STEP_SECTION):
        step = re.match(r"^\s*(\d+)\.\s+.*", line)
        if not step:
            continue
        for api in API_REF.findall(line):
            result.setdefault(api, set()).add(step.group(1))
    return result


def scenario_behavioral_apis(text: str) -> set[str]:
    """api-вызовы из поведенческой части (диаграмма/«Участники»/правила) — для ненумерованных нотаций."""
    result: set[str] = set()
    for line in scenario_behavioral_lines(text):
        result.update(API_REF.findall(line))
    return result


def section_lines(lines: list[str], heading: Heading, headings: list[Heading]) -> list[str]:
    end = len(lines)
    for following in headings:
        if following.line > heading.line and following.level <= heading.level:
            end = following.line
            break
    return lines[heading.line + 1 : end]


def scenario_section_apis(text: str, title: str) -> set[str]:
    """api-ссылки из конкретной секции сценария (по заголовку)."""
    return set(API_REF.findall("\n".join(scenario_section_lines(text, title))))


def scenario_call_apis(text: str, notation: str) -> set[str]:
    """api-ВЫЗОВЫ сценария — из call-несущих секций его нотации, не из «всего тела минус meta»
    (иначе ссылка в «Цель»/«Предусловия» ложно считается вызовом): yaml-graph — «Последовательность
    шагов»+«Ветвления»; sequence/workflow/bpmn — «Участники»; pull-rules — строки таблицы правил."""
    if notation in ("sequence", "workflow", "bpmn"):
        return scenario_section_apis(text, "Участники")
    if notation == "pull-rules":
        return {
            api
            for line in scenario_behavioral_lines(text)
            if line.lstrip().startswith("|")
            for api in API_REF.findall(line)
        }
    apis: set[str] = set()
    for title in YAML_GRAPH_CALL_SECTIONS:
        apis |= scenario_section_apis(text, title)
    return apis


def oe_id(title: str) -> str | None:
    match = re.match(r"^(OE-[A-Z]+)\b", title)
    return match.group(1) if match else None


def classify_function(lines: list[str], path: Path) -> tuple[str, list[str]]:
    """Classify the function from its explicit external initiator/channel field."""
    errors: list[str] = []
    boundary = ""
    for line in lines:
        parsed = field_start(line, (BOUNDARY_FIELD,))
        if parsed:
            boundary = clean(parsed[1])
            break
    if not boundary:
        errors.append(
            f"{path}: missing {BOUNDARY_FIELD!r}; cannot determine whether external I/O crosses the system boundary"
        )
        return "unknown", errors
    if re.match(r"^N/A\s*[—-]\s*internal-only$", boundary, re.I):
        return "internal", errors
    if re.match(r"^N/A\b", boundary, re.I):
        errors.append(f"{path}: {BOUNDARY_FIELD} uses N/A but must say 'N/A — internal-only'")
        return "unknown", errors
    return "external", errors


def delivery_ownership(
    values: dict[str, str], oe: str, status: str, slug: str, path: Path
) -> tuple[str, list[str]]:
    """Only an accepted local decision can replace the factory-owned API obligation."""
    errors: list[str] = []
    if not any(name in values for name in DELIVERY_FIELDS):
        return "factory", errors
    prefix = f"{path}: {oe}"
    if oe != "OE-DELIVERY" or status != "APPLICABLE":
        return "factory", [f"{prefix} delivery ownership fields require APPLICABLE OE-DELIVERY"]
    owner = values.get("delivery_owner", "")
    if owner not in ("factory", "external"):
        return "factory", [f"{prefix} delivery_owner must be factory or external, got {owner!r}"]
    if owner == "factory":
        if "delivery_decision" in values:
            errors.append(f"{prefix} delivery_decision requires delivery_owner: external")
        return "factory", errors
    decision = values.get("delivery_decision", "")
    match = re.fullmatch(r"->\s*(dr-[a-z0-9]+(?:-[a-z0-9]+)*)", decision)
    if not match:
        return "factory", [f"{prefix} external delivery requires delivery_decision: -> dr-<slug>"]
    decision_slug = match.group(1)
    candidates: list[tuple[Path, str]] = []
    for candidate in sorted(path.parent.glob("*.md")):
        if candidate.resolve().parent != path.parent.resolve():
            continue
        text = candidate.read_text(encoding="utf-8")
        if matches_artifact(candidate, text, "decision-record"):
            if (fm(text, "slug") or candidate.stem) == decision_slug:
                candidates.append((candidate, text))
    if len(candidates) != 1:
        return "factory", [
            f"{prefix} delivery_decision {decision_slug} must resolve to exactly one local "
            f"decision-record beside its owner (found {len(candidates)})"
        ]
    decision_path, text = candidates[0]
    metadata, metadata_error = frontmatter_parsed(text)
    if metadata_error:
        errors.append(f"{prefix} delivery_decision {decision_path}: {metadata_error}")
    if metadata.get("status") != "accepted":
        errors.append(f"{prefix} delivery_decision {decision_path} must have status: accepted")
    if metadata.get("about") != slug:
        errors.append(f"{prefix} delivery_decision {decision_path} must have about: {slug}")
    lines = markdown_lines(text)
    headings = headings_in(lines)
    choices = [
        " ".join(line for line in section_lines(lines, heading, headings) if heading_of(line, 0) is None)
        for heading in headings
        if heading.title.replace("**", "").replace("__", "").strip(" `") == "Выбор"
    ]
    if len(choices) != 1 or not clean(choices[0]) or PLACEHOLDER.search(choices[0]):
        errors.append(f"{prefix} delivery_decision {decision_path} needs one non-template Выбор section")
    return ("factory" if errors else "external"), errors


def parse_function(path: Path) -> tuple[str, list[Facet], list[str]]:
    text = path.read_text(encoding="utf-8")
    lines = markdown_lines(text)
    headings = headings_in(lines)
    slug = slug_of(text, path)
    io_kind, errors = classify_function(lines, path)
    criticality = criticality_of(text, path, errors)
    oe_headings = [heading for heading in headings if heading.level == 3 and oe_id(heading.title)]
    defined_ac = set()
    try:
        for key, statement in clauses(slug, text.encode(), reject_duplicates=True, strict=False).items():
            if statement.strip():
                defined_ac.add(key.split("#")[1])
    except ValueError as exc:
        errors.append(f"{path}: {exc}")
    present = [oe_id(heading.title) for heading in oe_headings]
    internal_markers = sum(INTERNAL_ONLY in line for line in lines)

    if io_kind == "internal":
        if internal_markers != 1:
            errors.append(f"{path}: internal-only marker occurs {internal_markers} times (expected 1)")
        if oe_headings:
            errors.append(f"{path}: internal-only function must not contain OE facet skeleton")
        return io_kind, [], errors

    if io_kind == "external" and internal_markers:
        errors.append(f"{path}: external-I/O function must not use '{INTERNAL_ONLY}'")

    # For an unclassified function, continue parsing any facets to report all actionable defects.
    for oe in EXPECTED:
        count = present.count(oe)
        if count != 1:
            errors.append(f"{path}: {oe} occurs {count} times (expected 1 for external I/O)")
    unexpected = sorted(set(present) - set(EXPECTED))
    if unexpected:
        errors.append(f"{path}: unexpected OE facets: {', '.join(unexpected)}")

    facets: list[Facet] = []
    for heading in oe_headings:
        oe = oe_id(heading.title)
        if oe not in EXPECTED:
            continue
        values = fields_in(section_lines(lines, heading, headings), FIELD_NAMES + DELIVERY_FIELDS)
        for name in FIELD_NAMES:
            if not values.get(name):
                errors.append(f"{path}: {oe} has empty/template field {name}")

        # Дисциплина слоёв: требования не именуют код. Контракт/Основание не должны нести
        # код-артефакты; Основание должно быть каноничным (интервью/измерение/образец/vendor/гипотеза).
        for name in ("Контракт", "Основание"):
            leak = CODE_ARTIFACT.search(values.get(name, ""))
            if leak:
                errors.append(
                    f"{path}: {oe} {name} names a code artifact {leak.group(0)!r} "
                    f"(layer discipline — requirements are code-free)"
                )
        if re.match(r"^\s*код\b", values.get("Основание", ""), re.IGNORECASE):
            errors.append(
                f"{path}: {oe} Основание uses non-canonical 'код' form — "
                f"use интервью/измерение/образец/vendor/гипотеза"
            )

        status = values.get("Статус", "")
        acceptance_resolved = True
        if status == "APPLICABLE":
            verification = values.get("Проверка", "")
            ac_refs = set(AC_REF.findall(verification))
            acceptance_resolved = bool(ac_refs) and ac_refs <= defined_ac
            for owner, ac in re.findall(rf"\b(fn-[a-z0-9-]+)/({AC_ID})(?![\w-])", verification):
                if owner != slug:
                    acceptance_resolved = False
                    errors.append(f"{path}: {oe} AC {owner}/{ac} belongs to another function")
            if not ac_refs:
                errors.append(f"{path}: {oe} APPLICABLE has no AC in Проверка")
            for ac in sorted(ac_refs - defined_ac):
                errors.append(
                    f"{path}: {oe} unresolved AC {ac} in Проверка; "
                    f"define it in this function's Критерии приёмки section"
                )
            normalized = "APPLICABLE"
        elif re.match(r"^N/A\s*[—-]\s*\S", status):
            if not re.match(r"^N/A\b", values.get("Проверка", "")):
                errors.append(f"{path}: {oe} N/A must have Проверка: N/A")
            normalized = "N/A"
        elif re.match(r"^OPEN\s*[—-]\s*\S", status):
            errors.append(f"{path}: {oe} is OPEN (blocks spec_ready)")
            normalized = "OPEN"
        else:
            errors.append(f"{path}: {oe} invalid status {status!r}")
            normalized = "INVALID"
        delivery_owner, delivery_errors = delivery_ownership(values, oe, normalized, slug, path)
        errors.extend(delivery_errors)
        facets.append(Facet(slug, oe, normalized, criticality, path, acceptance_resolved, delivery_owner))

    return io_kind, facets, errors


def refs_in(paths: list[Path], pattern: re.Pattern[str] = OE_REF) -> set:
    refs: set = set()
    for path in paths:
        text = "\n".join(markdown_lines(path.read_text(encoding="utf-8")))
        if pattern is OE_REF:
            refs.update((match.group(1), match.group("oe")) for match in pattern.finditer(text))
        else:
            refs.update(match.group(1) for match in pattern.finditer(text))
    return refs


# Каталоги спецификаций обходятся за прогон по нескольку раз (02-scenarios — 3, 04-apis/external — 4):
# о пропущенном локальном dr сообщаем один раз на файл за прогон, иначе строка тонет в повторах.
# Память живёт только внутри run(); вне прогона (прямой вызов) — сообщаем на каждый обход, как раньше.
_ANNOUNCED_LOCAL_DECISIONS: set[Path] | None = None


def markdown_files(root: Path, relative: str) -> list[Path]:
    """Scan owner artifacts, excluding local decisions from checks AND reference coverage."""
    directory = root / relative
    result: list[Path] = []
    for path in sorted(directory.rglob("*.md")) if directory.exists() else []:
        if matches_artifact(path, path.read_text(encoding="utf-8"), "decision-record"):
            # Как в проверке api/data: локальный dr рядом с владельцем — не сам владелец.
            if _ANNOUNCED_LOCAL_DECISIONS is None or path not in _ANNOUNCED_LOCAL_DECISIONS:
                if _ANNOUNCED_LOCAL_DECISIONS is not None:
                    _ANNOUNCED_LOCAL_DECISIONS.add(path)
                print(f"INFO: {path}: пропущен: decision-record рядом с владельцем")
            continue
        result.append(path)
    return result


def paths_of_type(root: Path, relative: str, kind: str) -> list[Path]:
    result: list[Path] = []
    for path in markdown_files(root, relative):
        text = path.read_text(encoding="utf-8-sig")
        if artifact_type(text) == kind and fm(text, "status") != "deprecated":
            result.append(path)
    return result


def validate_step_contract(document: Document, path: Path) -> list[str]:
    """Use the same fields as coverage, including in unmarked legacy cases."""
    try:
        if "Шаги выполнения" not in document.sections.values():
            return [f"{path}: missing 'Шаги выполнения' section"]
        steps = list(actions(document))
    except ValueError as exc:
        return [f"{path}: {exc}"]
    if not steps:
        return [f"{path}: no executable steps with '**Действие:**'"]
    errors = []
    for position, step in enumerate(steps, 1):
        try:
            step_fields(step.block, plan=True)
        except ValueError as exc:
            errors.append(f"{path}: step {position}: {exc}")
    return errors


def describes_failure(description: str) -> bool:
    """Exclude explicit absence phrases, not every sentence containing a negation."""
    description = re.sub(
        r"\b(?:(?:без|нет|отсутствие)\s+(?:ошиб\w*|отказ\w*|сбо(?:я|ев))"
        r"|не\s+превращается\s+в\s+отказ\w*"
        r"|не\s+(?:отказ|ошибка|сбой)"
        r"|(?:no|without)\s+(?:errors?|failures?))\b",
        "", description, flags=re.I,
    )
    return bool(re.search(r"\b(?:ошиб\w*|отказ\w*|сбо(?:й|я|и|ев|ем|ям|ями|ях)|errors?|failures?)\b", description, re.I))


def parse_test_cases(paths: list[Path], evidence_functions: set[str] | None = None) -> tuple[list[TestCase], list[str]]:
    result: list[TestCase] = []
    errors: list[str] = []
    for path in paths:
        text = path.read_text(encoding="utf-8-sig")
        kind = artifact_type(text)
        criticality = criticality_of(text, path, errors)
        try:
            document = Document(text)
        except ValueError as exc:
            errors.append(f"{path}: {exc}")
            continue
        visible = "\n".join(document.case_lines())
        result.append(
            TestCase(
                slug=path.stem,
                kind=kind,
                criticality=criticality,
                path=path,
                function_refs=set(FN_REF.findall(visible)),
                oe_refs={(m.group(1), m.group("oe")) for m in OE_REF.finditer(visible)},
                scenario_refs=set(SCN_REF.findall(visible)),
                fault_refs={(m.group(1), m.group("fault")) for m in FAULT_REF.finditer(visible)},
            )
        )
        errors.extend(validate_step_contract(document, path))

        descriptions = [heading.title for heading in headings_in(visible.splitlines())]
        descriptions.extend(
            parsed[1] for line in visible.splitlines() if (parsed := field_start(line, ("Путь",)))
        )
        # A structured path supersedes legacy prose. Diagnostics belong to explicit
        # requirements, not to every negative test or every word "failure" in a title.
        try:
            labels = sections(document).get("Классификация", [])
        except ValueError as exc:
            errors.append(f"{path}: {exc}")
            labels = []
        # The inventory reports classification errors. Legacy cases still
        # describe the path in their heading or in the Путь field.
        branch = classification(labels, path.stem.startswith("tc-acc-"), []).get("path") if labels else None
        negative = (branch in ("fault", "rejection", "recovery") if branch else
                    any(describes_failure(value) for value in descriptions))
        error_case = negative or any(
            fault != "FLT-000" for _, fault in result[-1].fault_refs
        )
        if error_case and evidence_functions is None and not re.search(r"->\s*fn-[a-z0-9-]+/OE-EVIDENCE\b", visible):
            errors.append(f"{path}: error/failure tc has no OE-EVIDENCE reference")
        elif error_case and evidence_functions is not None:
            for fn in sorted(evidence_functions & result[-1].function_refs):
                if (fn, "OE-EVIDENCE") not in result[-1].oe_refs:
                    errors.append(f"{path}: error/failure tc has no OE-EVIDENCE reference for {fn}")
    return result, errors


def parse_fault_rows(text: str, path: Path) -> tuple[list[FaultRow], list[str]]:
    errors: list[str] = []
    rows: list[FaultRow] = []
    for line in markdown_lines(text):
        if not line.lstrip().startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) != 8 or cells[0] in {"fault-id", "---"} or set(cells[0]) <= {"-", ":"}:
            continue
        if not re.fullmatch(r"FLT-[A-Z0-9-]+", cells[0]):
            continue
        rows.append(
            FaultRow(cells[0], cells[1], cells[2], cells[3], cells[4], cells[6], cells[7])
        )
    if not rows:
        errors.append(f"{path}: fault catalog has no FLT rows")
    ids = [row.fault_id for row in rows]
    duplicates = sorted({fault_id for fault_id in ids if ids.count(fault_id) > 1})
    if duplicates:
        errors.append(f"{path}: duplicate fault-id: {', '.join(duplicates)}")
    outcomes: dict[tuple[str, str, str], set[str]] = {}
    for row in rows:
        key = (row.injection, row.mode, row.other_state)
        outcomes.setdefault(key, set()).add(clean(row.expected))
    for key, values in outcomes.items():
        if len(values) > 1:
            errors.append(
                f"{path}: same injection/mode/state has conflicting results: {' / '.join(key)} (O_T2)"
            )
    return rows, errors


def load_notations() -> frozenset[str]:
    """Допустимые notation — из открытого реестра (ADR-расширяемый), не из зашитого enum."""
    registry = (
        Path(__file__).resolve().parents[1] / "references" / "scenario-notation-registry.md"
    )
    try:
        values = NOTATION_HEADING.findall(registry.read_text(encoding="utf-8"))
    except OSError:
        return DEFAULT_NOTATIONS
    return frozenset(values) or DEFAULT_NOTATIONS


def resolve_sidecar(companion: Path, declared: str) -> tuple[Path | None, list[str]]:
    """Локальность+владение сайдкара: только basename вида `<slug>.*` рядом с компаньоном, без обхода
    директории (traversal / symlink наружу / Windows-drive). Возвращает РАЗРЕШЁННЫЙ путь для владения."""
    win = PureWindowsPath(declared)
    if (
        declared in ("", ".", "..")
        or "/" in declared or "\\" in declared
        or win.drive or win.root
        or declared != Path(declared).name
    ):
        return None, [f"{companion}: sidecar {declared!r} must be a local filename beside the companion (F2)"]
    if not declared.startswith(companion.stem + "."):
        return None, [f"{companion}: sidecar {declared!r} must share the companion slug ({companion.stem}.*) (F2)"]
    sidecar = companion.parent / declared
    if not sidecar.is_file():
        return None, [f"{companion}: declared sidecar {declared!r} is missing or not a regular file (F2)"]
    real = sidecar.resolve()
    if real.parent != companion.parent.resolve():
        return None, [f"{companion}: sidecar {declared!r} resolves outside the companion directory (F2)"]
    return real, []


# JSON Schema sidecars retain a format marker check. API contracts use bundled
# official versioned schemas and offline reference resolution in contract_validation.
SIDECAR_REQUIRED_KEYS: dict[str, tuple[str, ...]] = {
    "json-schema": ("$schema", "type", "properties", "$defs", "definitions"),  # достаточно ОДНОГО из
}


def semantic_minimum(sidecar: Path, doc: object, fmt: str) -> list[str]:
    """Validate API contracts against official schemas; check other format markers."""
    if fmt in ("", "yaml", "yml", "json"):
        # The carrier alone does not identify the API schema. A conventional filename
        # also identifies a contract whose required version field has been dropped.
        filename_family = Path(sidecar.stem).suffix.lower().lstrip(".")
        families = ("openapi", "asyncapi")
        if filename_family in families:
            fmt = filename_family
        elif isinstance(doc, dict):
            fmt = next((family for family in families if family in doc), fmt)
    if fmt.startswith(("openapi", "asyncapi")):
        return _CONTRACT_VALIDATION.validate_contract(sidecar, doc, fmt)
    for prefix, keys in SIDECAR_REQUIRED_KEYS.items():
        if not fmt.startswith(prefix):
            continue
        if not isinstance(doc, dict):
            return [f"{sidecar}: declared {fmt} but document is not a mapping (F2)"]
        if not any(key in doc for key in keys):
            return [f"{sidecar}: declared {fmt} but has none of {list(keys)} — not a schema (F2)"]
    return []


def check_contract_origin(path: Path, text: str) -> list[str]:
    """contract_origin/contract_source: владение контрактом объявляется явно и воспроизводимо."""
    origin = fm(text, "contract_origin")
    if not origin:
        return [f"{path}: api/data has no contract_origin (authored|imported) — ownership undeclared (F1)"]
    if origin not in ("authored", "imported"):
        return [f"{path}: contract_origin {origin!r} must be authored|imported (F1)"]
    if origin == "imported":
        raw = frontmatter_map(text).get("contract_source")
        if not isinstance(raw, dict) or not all(k in raw for k in ("uri", "revision", "sha256")):
            return [
                f"{path}: contract_origin: imported requires contract_source {{uri, revision, sha256}} — "
                f"без ревизии и дайджеста «as-is» невоспроизводим, а ре-импорт неотличим от подмены (F1)"
            ]
    return []


def parse_sidecar(sidecar: Path, raw: str, sidecar_format: str) -> list[str]:
    """Parse declared formats; validate OpenAPI/AsyncAPI schemas and offline refs (F2)."""
    fmt = sidecar_format.strip().lower()
    ext = sidecar.suffix.lower()
    try:
        if fmt.startswith(("openapi", "asyncapi")) or fmt in ("yaml", "yml") or (not fmt and ext in (".yaml", ".yml")):
            doc = yaml.safe_load(raw)
            if doc is None:
                return [f"{sidecar}: sidecar parses to empty YAML (F2)"]
            return semantic_minimum(sidecar, doc, fmt)
        elif "json-schema" in fmt or fmt == "json" or (not fmt and ext == ".json"):
            return semantic_minimum(sidecar, json.loads(raw), fmt)
        elif fmt.startswith(("bpmn", "dmn", "wsdl")) or fmt == "xml" or (not fmt and ext in (".bpmn", ".dmn", ".xml", ".wsdl")):
            minidom.parseString(raw)
        # прочие объявленные форматы (mermaid/plantuml/protobuf/graphql/avro/…): встроенного валидатора
        # нет — открытый список канона (patterns/sidecar-formats.md). Ограничиваемся структурной проверкой
        # (непустота + отсутствие огородок, уже в check_sidecar); F2 НЕ выдаём, иначе легитимный
        # открытый формат ложно блокируется.
    except (yaml.YAMLError, json.JSONDecodeError, ExpatError) as exc:
        return [f"{sidecar}: does not parse as declared {sidecar_format or ext!r} ({exc.__class__.__name__}) (F2)"]
    return []


def check_sidecar(sidecar: Path, sidecar_format: str) -> list[str]:
    """F2/F3: content checks, parsing, and versioned API schema/reference validation."""
    try:
        raw = sidecar.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError) as exc:
        return [f"{sidecar}: sidecar unreadable ({exc.__class__.__name__}) (F2)"]
    if not raw.strip():
        return [f"{sidecar}: sidecar is empty (F2)"]
    errors: list[str] = []
    if CODE_FENCE.search(raw):
        errors.append(f"{sidecar}: machine sidecar must not contain markdown fences ``` (F2)")
    if MIGRATE_TODO.search(raw):
        errors.append(f"{sidecar}: open MIGRATE-TODO in sidecar — form incomplete (F3)")
    errors.extend(parse_sidecar(sidecar, raw, sidecar_format))
    return errors


def _companion_todo(text: str, path: Path) -> list[str]:
    # Сырой текст, НЕ markdown_lines: open TODO часто в <!-- ... -->, которые парсер иначе срезает.
    if MIGRATE_TODO.search(text):
        return [f"{path}: open MIGRATE-TODO in companion — form incomplete (F3)"]
    return []


SPEC_FORM_DIRS = (
    "02-specifications/02-scenarios",
    "02-specifications/03-algorithms",
    "02-specifications/04-apis",
    "02-specifications/05-data",
    "02-specifications/06-diagrams",
)


def validate_forms(root: Path) -> list[str]:
    """F1 membership; F2 sidecar ownership/parsing/API schema/refs; F3 MIGRATE-TODO."""
    errors: list[str] = []
    notations = load_notations()
    owner: dict[Path, Path] = {}  # resolved sidecar → компаньон (запрет двойного владения)
    declared: set[Path] = set()  # все объявленные сайдкары (для обратной проверки на сироты)

    def sidecar_common(path: Path, text: str) -> str:
        """Общая часть для всех типов: XOR парности, локальность/владение, парсимость, TODO компаньона."""
        sidecar = fm(text, "sidecar")
        fmt = fm(text, "sidecar_format")
        if bool(sidecar) != bool(fmt):
            errors.append(f"{path}: sidecar and sidecar_format must be declared together, not one alone (F1)")
        if sidecar:
            resolved, errs = resolve_sidecar(path, sidecar)
            errors.extend(errs)
            if resolved is not None:
                declared.add(resolved)
                if resolved in owner:
                    errors.append(f"{path}: sidecar {sidecar!r} already owned by {owner[resolved].name} (F2)")
                else:
                    owner[resolved] = path
                    errors.extend(check_sidecar(resolved, fmt))
        errors.extend(_companion_todo(text, path))
        return sidecar

    for path in markdown_files(root, "02-specifications/02-scenarios"):
        if not path.name.startswith("scn-"):
            continue
        text = path.read_text(encoding="utf-8")
        data, fm_err = frontmatter_parsed(text)
        if fm_err:
            errors.append(f"{path}: unreadable frontmatter — {fm_err} — form checks bypassed (F1)")
            continue
        if data.get("type") not in ("scenario", "scn"):
            errors.append(f"{path}: scn-* file has wrong/absent type — form checks bypassed (F1)")
            continue
        notation = fm(text, "notation")
        fmt = fm(text, "sidecar_format")
        sidecar = sidecar_common(path, text)
        if not notation:
            errors.append(f"{path}: scenario has no notation — form undefined (F1)")
        else:
            if notation not in notations:
                errors.append(f"{path}: notation {notation!r} not in scenario-notation-registry (F1)")
            if notation in NOTATIONS_NO_SIDECAR and sidecar:
                errors.append(f"{path}: notation {notation} is inline — must not declare a sidecar (F1)")
            if notation in NOTATION_SIDECAR_REQUIRED and not sidecar:
                errors.append(f"{path}: notation {notation} requires a sidecar as sole carrier (F1)")
            expected_fmt = NOTATION_FORMAT_PREFIX.get(notation)
            if sidecar and expected_fmt and not fmt.lower().startswith(expected_fmt):
                errors.append(
                    f"{path}: sidecar_format {fmt!r} incompatible with notation {notation} "
                    f"(expected {'/'.join(expected_fmt)}*) (F1)"
                )

    for path in markdown_files(root, "02-specifications/03-algorithms"):
        if not path.name.startswith("alg-"):
            continue
        text = path.read_text(encoding="utf-8")
        data, fm_err = frontmatter_parsed(text)
        if fm_err:
            errors.append(f"{path}: unreadable frontmatter — {fm_err} — form checks bypassed (F1)")
            continue
        if data.get("type") not in ("algorithm", "alg"):
            errors.append(f"{path}: alg-* file has wrong/absent type — form checks bypassed (F1)")
            continue
        form = fm(text, "form")
        fmt = fm(text, "sidecar_format")
        sidecar = sidecar_common(path, text)
        if not form:
            errors.append(f"{path}: algorithm has no form (procedural|decision-table) (F1)")
        else:
            if form not in ALG_FORMS:
                errors.append(f"{path}: form {form!r} not in {sorted(ALG_FORMS)} (F1)")
            if sidecar and form not in ALG_FORM_SIDECAR_OK:
                errors.append(f"{path}: form {form} is inline — must not declare a sidecar (F1)")
            expected_fmt = ALG_FORM_FORMAT_PREFIX.get(form)
            if sidecar and expected_fmt and not fmt.lower().startswith(expected_fmt):
                errors.append(
                    f"{path}: sidecar_format {fmt!r} incompatible with form {form} "
                    f"(expected {'/'.join(expected_fmt)}*) (F1)"
                )

    for relative in ("02-specifications/04-apis", "02-specifications/05-data"):
        for path in markdown_files(root, relative):
            text = path.read_text(encoding="utf-8")
            _, fm_err = frontmatter_parsed(text)
            if fm_err:
                errors.append(f"{path}: unreadable frontmatter — {fm_err} (F1)")
                continue
            kind = artifact_type(text)
            # В каталогах контрактов легитимно живут и другие типы (локальный dr- рядом с артефактом,
            # которого касается решение). Требование сайдкара относится ТОЛЬКО к самим контрактам.
            if kind not in ("api", "data-schema", "data"):
                continue
            sidecar = sidecar_common(path, text)
            # schema-first: структуру контракта несёт САЙДКАР (patterns/sidecar-formats.md).
            # Компаньон без сайдкара = контракт без нормативного носителя: либо структура осталась
            # прозой в .md (вторая редакция, O0), либо её нет вовсе. И то, и другое — блокер.
            if not sidecar:
                errors.append(
                    f"{path}: api/data has no sidecar — contract structure has no normative carrier "
                    f"(schema-first, F1). Формат под транспорт не определён? Это белое пятно к владельцу, "
                    f"а не повод описать контракт прозой"
                )
            errors.extend(check_contract_origin(path, text))

    # Диаграмма может оставаться в .md. При объявлении машинного представления действуют
    # те же правила пары, локальности и структурной формы, что и для остальных сайдкаров.
    for path in markdown_files(root, "02-specifications/06-diagrams"):
        text = path.read_text(encoding="utf-8")
        _, fm_err = frontmatter_parsed(text)
        if fm_err:
            errors.append(f"{path}: unreadable frontmatter — {fm_err} (F1)")
            continue
        sidecar_common(path, text)

    # Обратная сторона: любой не-.md рядом в слое спеки, не объявленный ни одним компаньоном — сирота.
    # Сравнение по РАЗРЕШЁННОМУ пути (declared хранит resolved), иначе symlink/относительность разойдутся.
    for relative in SPEC_FORM_DIRS:
        directory = root / relative
        if not directory.exists():
            continue
        for file in sorted(directory.rglob("*")):
            if file.is_file() and file.suffix.lower() != ".md" and file.resolve() not in declared:
                errors.append(f"{file}: machine sidecar without a companion declaring it (F2)")

    return errors


def validate_fault_catalogs(
    root: Path, catalogs: list[Path], tests: list[TestCase], *, affected=None, debt=None
) -> tuple[list[str], int, int]:
    errors: list[str] = []
    if debt is None:
        debt = []

    def log(scenarios):
        return errors if affected is None or not scenarios or affected.intersection(scenarios) else debt

    tc_by_slug = {test.slug: test for test in tests}
    catalog_by_scenario: dict[str, list[Path]] = {}
    scenario_paths = markdown_files(root, "02-specifications/02-scenarios")
    api_paths = {
        path.stem: path for path in markdown_files(root, "02-specifications/04-apis")
    }
    steps_by_scenario: dict[str, dict[str, set[str]]] = {}
    notation_by_scenario: dict[str, str] = {}
    scenarios_with_api: dict[str, tuple[Path, set[str]]] = {}
    for path in scenario_paths:
        text = path.read_text(encoding="utf-8")
        slug = frontmatter_value(text, "slug") or path.stem
        if fm(text, "status") == "deprecated":
            continue
        notation = fm(text, "notation")
        notation_by_scenario[slug] = notation
        # api-вызовы notation-aware из конструкции нотации (scenario_call_apis): yaml-graph — шаги,
        # sequence/workflow/bpmn — «Участники», pull-rules — таблица правил. Ссылка в «Цель»/«Связи» не вызов.
        step_apis = scenario_api_steps(text)
        steps_by_scenario[slug] = step_apis
        referenced_apis = scenario_call_apis(text, notation)
        missing_apis = referenced_apis - set(api_paths)
        for api in sorted(missing_apis):
            log({slug}).append(f"{path}: scenario references missing api {api}")
        if known := referenced_apis & api_paths.keys():
            scenarios_with_api[slug] = (path, known)

    total_feasible = 0
    covered_feasible = 0
    known_fault_refs: set[tuple[str, str]] = set()
    for path in catalogs:
        text = path.read_text(encoding="utf-8")
        errors_local: list[str] = []
        criticality = criticality_of(text, path, errors_local)
        coverage = frontmatter_value(text, "coverage")
        if coverage not in CATALOG_COVERAGE_RANK:
            errors_local.append(f"{path}: invalid fault coverage {coverage!r}")
        elif CATALOG_COVERAGE_RANK[coverage] < CRITICALITY_MIN_COVERAGE[criticality]:
            errors_local.append(
                f"{path}: coverage {coverage} is below minimum for criticality {criticality}"
            )
        scenario_refs = set(SCN_REF.findall("\n".join(markdown_lines(text))))
        if len(scenario_refs) != 1:
            errors_local.append(f"{path}: fault catalog must reference exactly one scenario")
        for scenario in scenario_refs:
            catalog_by_scenario.setdefault(scenario, []).append(path)
        rows, row_errors = parse_fault_rows(text, path)
        errors_local.extend(row_errors)
        catalog_slug = frontmatter_value(text, "slug") or path.stem
        known_fault_refs.update((catalog_slug, row.fault_id) for row in rows)

        # O_T4/O_T1 — из ТОЧНЫХ api-ссылок точки инъекции (не подстрокой, не по всему каталогу):
        # substring ловил бы api-a в «-> api-a-v2», а упоминание в заголовке засчитывалось бы за вызов.
        injection_apis: set[str] = set()
        for row in rows:
            row_apis = set(API_REF.findall(row.injection))
            if len(row_apis) > 1:
                errors_local.append(
                    f"{path}: {row.fault_id} injection resolves to >1 api {sorted(row_apis)} — ambiguous (O_T4)"
                )
            injection_apis |= row_apis
        for scenario in scenario_refs:
            expected_apis = scenarios_with_api.get(scenario, (path, set()))[1]
            for api in sorted(expected_apis - injection_apis):
                errors_local.append(f"{path}: missing derived api reference {api}")
            for api in sorted(expected_apis):
                api_rows = [row for row in rows if api in set(API_REF.findall(row.injection))]
                modes = {row.mode for row in api_rows}
                for mode in ("unavailable", "tech-error"):
                    if mode not in modes:
                        errors_local.append(f"{path}: {api} has no mandatory mode {mode} (O_T1)")
                api_path = api_paths.get(api)
                if api_path and "**Business-reject codes:**" in api_path.read_text(encoding="utf-8"):
                    business_codes, registry_errors = business_reject_codes(
                        api_path.read_text(encoding="utf-8"), api_path
                    )
                    errors_local.extend(registry_errors)
                    for code in sorted(business_codes):
                        if f"business-reject:{code}" not in modes:
                            errors_local.append(
                                f"{path}: {api} has no business-reject:{code} row (O_T1)"
                            )
                # Legacy injector links predate operation/transition IDs. The new shape and all
                # notation-specific addresses are verified by check_completeness on both snapshots.
                valid_steps = steps_by_scenario.get(scenario, {}).get(api, set())
                if notation_by_scenario.get(scenario) == "yaml-graph" and valid_steps:
                    for row in api_rows:
                        if "шаг branch-" in row.injection:
                            continue  # resolved against the branch by check_completeness
                        match = re.search(r"\bшаг\s+(\d+)\b", row.injection, re.I)
                        if not match or match.group(1) not in valid_steps:
                            errors_local.append(
                                f"{path}: {row.fault_id} does not resolve to a scenario step for {api} (O_T4)"
                            )
            for api in sorted(injection_apis - expected_apis):
                errors_local.append(f"{path}: api {api} is not called by scenario {scenario} (O_T4)")

        for row in rows:
            if "TC-TODO" in row.expected or not clean(row.expected):
                errors_local.append(f"{path}: {row.fault_id} has no specified expected result")
            feasible = row.feasibility == "feasible"
            if feasible:
                total_feasible += 1
                refs = set(TC_INT_REF.findall(row.test))
                if not refs:
                    errors_local.append(f"{path}: feasible {row.fault_id} has no tc-int link (O_T6)")
                else:
                    covered_feasible += 1
                for tc_slug in refs:
                    tc = tc_by_slug.get(tc_slug)
                    if tc is None:
                        errors_local.append(f"{path}: {row.fault_id} references missing {tc_slug}")
                    elif (catalog_slug, row.fault_id) not in tc.fault_refs:
                        errors_local.append(
                            f"{path}: {row.fault_id} link is not reciprocated by {tc_slug}"
                        )
            elif not re.match(r"^infeasible\s*[—:-]\s*\S", row.feasibility, re.I):
                errors_local.append(f"{path}: {row.fault_id} infeasible status has no reason")

        source_dates: list[str] = []
        for scenario in scenario_refs:
            if scenario in scenarios_with_api:
                source_dates.append(dated(scenarios_with_api[scenario][0].read_text(encoding="utf-8"), "updated"))
        for api in injection_apis:
            matches = [p for p in markdown_files(root, "02-specifications/04-apis") if p.stem == api]
            source_dates.extend(dated(p.read_text(encoding="utf-8"), "updated") for p in matches)
        catalog_date = dated(text, "updated")
        if source_dates and catalog_date and any(d and d > catalog_date for d in source_dates):
            errors_local.append(f"{path}: catalog is older than a derived scn/api source (O_T5)")
        log(scenario_refs).extend(errors_local)

    for scenario in sorted(scenarios_with_api):
        count = len(catalog_by_scenario.get(scenario, []))
        if count != 1:
            log({scenario}).append(f"scenario {scenario} with api calls has {count} fault catalogs (expected 1)")
    for test in tests:
        for ref in sorted(test.fault_refs - known_fault_refs):
            log(test.scenario_refs).append(f"{test.path}: unresolved fault reference {ref[0]}/{ref[1]}")
    return errors, covered_feasible, total_feasible


def coverage(expected: set[tuple[str, str]], covered: set[tuple[str, str]], facets: dict[tuple[str, str], Facet]) -> tuple[int, int, int, int]:
    covered_expected = {ref for ref in expected & covered if facets[ref].acceptance_resolved}
    total_weight = sum(facets[ref].weight for ref in expected)
    covered_weight = sum(facets[ref].weight for ref in covered_expected)
    return len(covered_expected), len(expected), covered_weight, total_weight


def percentage(part: int, total: int) -> str:
    # 0/0 — покрытие вакуумно (нечего покрывать), а не полно: честнее n/a, чем ложные 100%.
    return f"{part / total * 100:.2f}%" if total else "n/a"


def scenario_oe_coverage(root: Path, *, affected=None) -> tuple[set[tuple[str, str]], dict[str, set[tuple[str, str]]]]:
    by_scenario: dict[str, set[tuple[str, str]]] = {}
    for path in markdown_files(root, "02-specifications/02-scenarios"):
        text = path.read_text(encoding="utf-8")
        slug_match = re.search(r"(?m)^slug:\s*(scn-[a-z0-9-]+)\s*$", without_comments(text))
        slug = slug_match.group(1) if slug_match else path.stem
        if fm(text, "status") != "deprecated":
            if affected is not None and slug not in affected:
                # The pre-5.0 gate counted visible links outside the OE table.
                # check_completeness reports these as debt until the next edit.
                by_scenario[slug] = refs_in([path])
            else:
                by_scenario[slug] = {tuple(ref.split("/")) for ref in oe_references(text)}
    union = set().union(*by_scenario.values()) if by_scenario else set()
    return union, by_scenario


def run(root: Path, scope: str, **kwargs) -> int:
    global _ANNOUNCED_LOCAL_DECISIONS
    _ANNOUNCED_LOCAL_DECISIONS = set()
    try:
        return _run(root, scope, **kwargs)
    except (ValueError, OSError) as exc:
        print(f"BLOCKER: {exc}")
        return 1
    finally:
        _ANNOUNCED_LOCAL_DECISIONS = None


def _run(root: Path, scope: str, *, affected=None, evidence_affected=None,
         project=None, code_roots=None, verify_report=None) -> int:
    if affected is not None:
        affected = set(affected)
    if evidence_affected is None:
        evidence_affected = affected
    elif scope != "code" or affected is None or not set(evidence_affected) <= affected:
        raise ValueError("--evidence-affected requires --layer code and a subset of --affected")
    if error := dependency_error(scope):
        print(f"BLOCKER: {error}")
        return 2
    errors: list[str] = []
    fn_files: list[Path] = []
    for path in markdown_files(root, "01-requirements/02-functions"):
        if matches_artifact(path, path.read_text(encoding="utf-8"), "function"):
            fn_files.append(path)
        else:
            errors.append(
                f"{path}: unrecognized artifact in 02-functions — "
                "expected type function/fn or fn- slug/filename"
            )
    if not fn_files:
        for error in errors:
            print(f"BLOCKER: {error}")
        print(f"BLOCKER: no fn files under {root}/01-requirements/02-functions")
        return 2

    facets: list[Facet] = []
    external_count = 0
    internal_count = 0
    function_criticalities: dict[str, str] = {}
    for path in fn_files:
        text = path.read_text(encoding="utf-8")
        function_criticalities[slug_of(text, path)] = frontmatter_value(text, "criticality")
        io_kind, parsed, parse_errors = parse_function(path)
        external_count += io_kind == "external"
        internal_count += io_kind == "internal"
        facets.extend(parsed)
        errors.extend(parse_errors)

    applicable = {facet.ref for facet in facets if facet.status == "APPLICABLE"}
    n_a = {facet.ref for facet in facets if facet.status == "N/A"}
    opened = {facet.ref for facet in facets if facet.status == "OPEN"}

    facets_by_ref = {facet.ref: facet for facet in facets}
    resolved_acceptance = {facet.ref for facet in facets if facet.acceptance_resolved}
    tc_acc_paths = paths_of_type(
        root, "01-requirements/08-test-cases", "test-acceptance"
    )
    evidence_functions = {fn for fn, facet in applicable if facet == "OE-EVIDENCE"}
    tc_acc, tc_errors = parse_test_cases(tc_acc_paths, evidence_functions)
    errors.extend(tc_errors)
    tc_refs = set().union(*(test.oe_refs for test in tc_acc)) if tc_acc else set()
    tc_refs &= resolved_acceptance
    for test in tc_acc:
        for function in sorted(test.function_refs):
            function_criticality = function_criticalities.get(function)
            if function_criticality and test.criticality in CRITICALITY_RANK:
                if CRITICALITY_RANK[test.criticality] < CRITICALITY_RANK.get(function_criticality, 0):
                    errors.append(
                        f"{test.path}: criticality {test.criticality} is below {function} "
                        f"criticality {function_criticality}"
                    )
    for ref in sorted(applicable - tc_refs):
        errors.append(f"uncovered by tc-acc: {ref[0]}/{ref[1]}")

    tc_acc_count, tc_acc_total, tc_acc_weight, tc_acc_total_weight = coverage(
        applicable, tc_refs, facets_by_ref
    )

    unrealized: set[tuple[str, str]] = set()
    uncovered_by_tc_int: set[tuple[str, str]] = set()
    untested_oe_scenarios: set[str] = set()
    debt: list[str] = []
    snapshot = read_snapshot(root, scope, decisions=True)
    index = CaseIndex(snapshot, plan=True)
    evidence_errors = []
    tc_int_count = tc_int_total = tc_int_weight = tc_int_total_weight = 0
    fault_covered = fault_total = 0
    if scope in ("spec", "code"):
        errors.extend(validate_forms(root))
        direct = steps_by_scenario(snapshot, index=index)
        for check in (check_algorithms(snapshot), check_completeness(snapshot, affected, index=index, direct=direct)):
            errors.extend(check[0])
            debt.extend(check[1])
        scn_refs, refs_by_scenario = scenario_oe_coverage(root, affected=affected)
        unrealized = applicable - scn_refs
        for ref in sorted(unrealized):
            errors.append(f"unrealized in scn: {ref[0]}/{ref[1]}")

        load_expected = {ref for ref in applicable if ref[1] == "OE-LOAD"}
        lp_refs = refs_in(markdown_files(root, "02-specifications/07-load-profiles"))
        for ref in sorted(load_expected - lp_refs):
            errors.append(f"OE-LOAD has no lp: {ref[0]}/{ref[1]}")

        delivery_expected = {ref for ref in applicable if ref[1] == "OE-DELIVERY"}
        delivery_api_expected = {
            ref for ref in delivery_expected if facets_by_ref[ref].delivery_owner != "external"
        }
        api_refs = refs_in(markdown_files(root, "02-specifications/04-apis/external"))
        context_refs = refs_in(markdown_files(root, "01-requirements/05-landscape"))
        for ref in sorted(delivery_api_expected - api_refs):
            errors.append(f"OE-DELIVERY has no external api: {ref[0]}/{ref[1]}")
        for ref in sorted(delivery_expected - context_refs):
            errors.append(f"OE-DELIVERY has no context path: {ref[0]}/{ref[1]}")

        tc_int_paths = paths_of_type(
            root, "02-specifications/08-test-cases", "test-integration"
        )
        tc_int, tc_int_errors = parse_test_cases(tc_int_paths, evidence_functions)
        errors.extend(tc_int_errors)
        for test in tc_int:
            for function in sorted(test.function_refs):
                function_criticality = function_criticalities.get(function)
                if function_criticality and test.criticality in CRITICALITY_RANK:
                    if CRITICALITY_RANK[test.criticality] < CRITICALITY_RANK.get(function_criticality, 0):
                        errors.append(
                            f"{test.path}: criticality {test.criticality} is below {function} "
                            f"criticality {function_criticality}"
                        )
        tc_int_scenarios = set().union(*(test.scenario_refs for test in tc_int)) if tc_int else set()
        untested_oe_scenarios = {
            scenario for scenario, refs in refs_by_scenario.items() if refs
        } - tc_int_scenarios
        for scenario in sorted(untested_oe_scenarios):
            target = errors if affected is None or scenario in affected else debt
            target.append(f"scn with OE mapping has no tc-int: {scenario}")
        tested_oe = {ref for scenario, refs in refs_by_scenario.items() for ref in refs
                     if "/".join(ref) in direct.get(scenario, {})} & resolved_acceptance
        uncovered_by_tc_int = applicable - tested_oe
        for ref in sorted(uncovered_by_tc_int):
            current = affected is None or any(ref in refs_by_scenario.get(s, ()) for s in affected)
            (errors if current else debt).append(f"uncovered by tc-int via scn: {ref[0]}/{ref[1]}")
        tc_int_count, tc_int_total, tc_int_weight, tc_int_total_weight = coverage(
            applicable, tested_oe, facets_by_ref
        )

        fault_catalogs = paths_of_type(
            root, "02-specifications/08-test-cases", "test-fault-catalog"
        )
        for path in fault_catalogs:
            text = path.read_text(encoding="utf-8")
            test_criticality = frontmatter_value(text, "criticality")
            for function in set(FN_REF.findall("\n".join(markdown_lines(text)))):
                function_criticality = function_criticalities.get(function)
                if (
                    test_criticality in CRITICALITY_RANK
                    and function_criticality in CRITICALITY_RANK
                    and CRITICALITY_RANK[test_criticality]
                    < CRITICALITY_RANK[function_criticality]
                ):
                    errors.append(
                        f"{path}: criticality {test_criticality} is below {function} "
                        f"criticality {function_criticality}"
                    )
        fault_errors, fault_covered, fault_total = validate_fault_catalogs(
            root, fault_catalogs, tc_int, affected=affected, debt=debt
        )
        errors.extend(fault_errors)

    if scope == "code":
        from oe_evidence import validate_evidence
        required = {scenario: refs & applicable for scenario, refs in refs_by_scenario.items()
                    if evidence_affected is None or scenario in evidence_affected}
        evidence_errors = validate_evidence(root, required, project, code_roots, verify_report,
                                            snapshot=snapshot, steps=direct)
        errors.extend(evidence_errors)

    try:
        legacy = 0
        for path in case_paths(index.data):
            case = index.case(path)
            if not case.active:
                continue
            if case.legacy:
                legacy += 1
            else:
                owners = {key for key in case.sources if key.startswith("scn-")}
                target = errors if affected is None or not owners or affected & owners else debt
                target.extend(f"{path}: {msg}" for msg in case.errors)
        print(f"Case inventory: legacy={legacy} (OE metrics count links only; see /mspx-cases for steps)")
    except (ValueError, OSError) as exc:
        errors.append(f"case inventory: {exc}")

    print(
        "OE metrics: "
        f"functions={len(fn_files)} external_io={external_count} internal_only={internal_count} "
        f"expected_facets={external_count * len(EXPECTED)} applicable={len(applicable)} "
        f"n_a_with_reason={len(n_a)} open={len(opened)} "
        f"tc_acc_coverage={tc_acc_count}/{tc_acc_total}({percentage(tc_acc_count, tc_acc_total)}) "
        f"tc_acc_weighted={tc_acc_weight}/{tc_acc_total_weight}({percentage(tc_acc_weight, tc_acc_total_weight)}) "
        f"uncovered_by_tc={len(applicable - tc_refs)} unrealized_in_spec={len(unrealized)} "
        f"uncovered_by_tc_int={len(uncovered_by_tc_int)} "
        f"tc_int_coverage={tc_int_count}/{tc_int_total}({percentage(tc_int_count, tc_int_total)}) "
        f"tc_int_weighted={tc_int_weight}/{tc_int_total_weight}({percentage(tc_int_weight, tc_int_total_weight)}) "
        f"fault_tc_coverage={fault_covered}/{fault_total}({percentage(fault_covered, fault_total)}) "
        f"untested_oe_scenarios={len(untested_oe_scenarios)} code_evidence_errors={len(evidence_errors)}"
    )
    for message in dict.fromkeys(debt):
        print(f"DEBT: {message}")
    for error in dict.fromkeys(errors):
        print(f"BLOCKER: {error}")
    return 1 if errors else 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path, help="masterspec factory root")
    parser.add_argument("--layer", choices=("req", "spec", "code"), default="req")
    parser.add_argument("--affected", type=json.loads, help="release scenario slugs as a JSON list (default: all)")
    parser.add_argument("--evidence-affected", type=json.loads,
                        help="scenarios requiring code evidence from this package (default: all affected)")
    parser.add_argument("--project", type=Path)
    parser.add_argument("--code-root", dest="code_roots", action="append")
    parser.add_argument("--verify-report", type=Path)
    args = parser.parse_args()
    for name, slugs in (("--affected", args.affected), ("--evidence-affected", args.evidence_affected)):
        if slugs is not None and (not isinstance(slugs, list) or not all(
                isinstance(s, str) and re.fullmatch(r"scn-[a-z0-9-]+", s) for s in slugs)):
            parser.error(f"{name} expects a JSON list of scenario slugs")
    return run(args.root, args.layer, affected=args.affected, evidence_affected=args.evidence_affected,
               project=args.project,
               code_roots=args.code_roots, verify_report=args.verify_report)


if __name__ == "__main__":
    sys.exit(main())
