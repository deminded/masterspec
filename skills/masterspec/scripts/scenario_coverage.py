"""Release-scoped scenario checks over projected or committed normative snapshots."""
from __future__ import annotations

from collections import defaultdict
from pathlib import PurePosixPath
import re

from algorithm_basis import fields
from case_index import CaseIndex, case_paths
from change_projection import declared_review_sidecar
from evidence_markdown import Document, inline_text, parser
from norm_coverage import ARROW, END, EVIDENCE, SLUG, Snapshot, actions, rows, step_fields, substantive
from operation_codes import contract_dependencies, read_codes
from scenario_notation import DIAGRAM_NOTATIONS, ID, notation_of, parse_scenario, scenario_rows

LINK = re.compile(rf"{ARROW}((?:api|rules|alg|scn|tc-(?:acc|int|flt)|fn|nfr|cmp|data)-{SLUG})(?![\w-])")
OE = re.compile(rf"{ARROW}(fn-{SLUG}/OE-[A-Z]+){END}")
FAULT_POINT = re.compile(rf"шаг\s+({ID})\s*(?:→|->)?\s*(?:->\s*)?"
                         rf"(api-{SLUG}/[A-Za-z0-9][A-Za-z0-9_.-]*|internal:{SLUG})", re.I)


def _machine(path, data):
    name = declared_review_sidecar(data)
    return str(PurePosixPath(path).with_name(name)) if name else None


def _link_prose(document):
    body = "\n".join(document.lines)
    if "`" not in body:
        return body
    # A complete arrow inside a code span is an example. An arrow in
    # prose followed by a formatted target (-> `api-name`) is a real link.
    parts = []
    for block in parser().parse(body, document.env):
        if block.type == "html_block":
            parts.append(block.content)
        if block.type == "inline":
            parts.append("".join(token.content if token.type == "text" or
                                 token.type == "code_inline" and not LINK.search(token.content)
                                 else "\n" for token in block.children))
    return "\n".join(parts)


def _reference_text(tree, path, slug, text):
    try:
        diagram = slug.startswith("scn-") and notation_of(text) in DIAGRAM_NOTATIONS
    except ValueError:
        # Keep possible dependencies when the carrier cannot be identified.
        # check_completeness classifies a broken legacy header by release scope.
        return text
    if not diagram and not LINK.search(text):
        return ""
    document = Document(text)
    body = _link_prose(document)
    if diagram:
        # Fenced examples are not dependencies. Extract only the real
        # messages, tasks and transitions from the notation carrier.
        body += "\n" + "\n".join(parse_scenario(tree, path, document=document).labels)
    return body


def affected_scenarios(before: Snapshot, after: Snapshot, changed=None, *, include_diff=True) -> set[str]:
    """Take reverse dependencies on both sides, including deleted links and intermediate edits."""
    touched = set()
    if include_diff:
        touched.update(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))
    touched.update(str(name).replace("\\", "/").removeprefix("openspec/specs/") for name in changed or ())
    if not touched:
        return set()
    machine_changes = {path for path in touched if not path.endswith(".md")}
    seeds = set()
    users = defaultdict(set)
    for revision, tree in enumerate((before, after)):
        for path, data in tree.items():
            if not path.endswith(".md") or not path.startswith(
                    ("01-requirements/", "02-specifications/", "04-decisions/")):
                continue
            slug = PurePosixPath(path).stem
            sidecar = _machine(path, data)
            if path in touched or sidecar in touched:
                seeds.add(slug)
            if not slug.startswith(("scn-", "tc-", "api-", "alg-", "rules-", "cmp-", "fn-", "nfr-", "data-")):
                continue
            if machine_changes and slug.startswith("api-") and sidecar in tree:
                if machine_changes & contract_dependencies(sidecar, tree):
                    seeds.add(slug)
            if revision and before.get(path) == data and (not sidecar or before.get(sidecar) == tree.get(sidecar)):
                continue
            if slug.startswith("alg-") and b"basis_ref" in data:
                target = str(fields(data).get("basis_ref") or "").strip().partition("#")[0]
                if target.startswith(("rules-", "adr-", "dr-")):
                    users[target].add(slug)
            body = _reference_text(tree, path, slug, data.decode("utf-8-sig"))
            for ref in LINK.findall(body):
                users[ref].add(slug)
                if ref.startswith("scn-") and slug.startswith(("tc-", "api-", "rules-", "alg-")):
                    users[slug].add(ref)
                if slug.startswith("tc-int-") and ref.startswith("tc-flt-"):
                    users[slug].add(ref)
    pending = list(seeds)
    while pending:
        slug = pending.pop()
        # A scenario is a consumer, never a bridge between unrelated cases.
        for user in users[slug] - seeds:
            if slug.startswith("scn-") and not user.startswith("scn-"):
                continue
            seeds.add(user)
            pending.append(user)
    return {slug for slug in seeds if slug.startswith("scn-")}


def _step_index(index):
    """Only unambiguous product observations can witness an outcome or OE facet."""
    by_scenario = defaultdict(lambda: defaultdict(set))
    for path in case_paths(index.data):
        if not PurePosixPath(path).stem.startswith("tc-int-"):
            continue
        case = index.case(path)
        if not case.active or case.legacy:
            continue
        checks = {s["step"] for s in case.surfaces if s["role"] in ("stimulate", "observe")}
        owners = {key for key in case.sources if key.startswith("scn-")}
        if not owners:
            continue
        text = index.data[path].decode("utf-8-sig")
        for action in actions(text):
            if len(action.anchors) != 1 or action.anchors[0] not in checks:
                continue
            try:
                result = step_fields(action.block, plan=True)[2]
            except ValueError:
                continue
            if not substantive(result, outcome=True):
                continue
            refs = set(OE.findall(result)) | set(EVIDENCE.findall(result))
            for scenario in owners:
                for ref in refs:
                    by_scenario[scenario][ref].add(case.slug + "#" + action.anchors[0])
    return by_scenario


def steps_by_scenario(snapshot: Snapshot, *, index=None):
    return _step_index(index or CaseIndex(snapshot, plan=True))


def oe_references(text: str) -> set[str]:
    """An incidental link under Связи is not an operational mapping."""
    result = set()
    for section, headers, cells, _ in scenario_rows(Document(text)):
        if section.removesuffix(" (OE)") != "Реализация контракта живой эксплуатации" or len(headers) != len(cells):
            continue
        owners = [cell for header, cell in zip(headers, cells)
                  if header.startswith(("Шаг", "Владелец"))]
        # A local step or an explicit spec owner (-> lp-send, -> api-channel)
        # is meaningful here even though a bare link is not a test result.
        if not owners or not all(substantive(re.sub(rf"^{ARROW}", "", inline_text(c).strip())) for c in owners):
            continue
        for header, cell in zip(headers, cells):
            if header in ("Грань", "Грань требования") and (match := OE.fullmatch(inline_text(cell).strip())):
                result.add(match[1])
    return result


def _fault_matrix(index, name, expected, steps):
    """Resolve the actual row, its source and the *same* result step in its linked case."""
    errors = []
    actual = defaultdict(set)
    used = set()
    control = False
    text = index.data[index.source(name)].decode("utf-8-sig")
    for cells in rows(text, "Матрица отказов"):
        key = name + "/" + cells[0]
        if len(cells) != 8 or not re.fullmatch(r"FLT-[A-Z0-9-]+", cells[0]) or key in used:
            errors.append(f"{key}: malformed or duplicate fault row")
            continue
        used.add(key)
        fault, injection, mode, state, result, source, status, test = cells
        if not substantive(state):
            errors.append(f"{key}: missing other participant state")
        if fault == "FLT-000":
            control = mode == "happy-path" and status == "feasible"
        else:
            match = FAULT_POINT.fullmatch(injection)
            if not match or match.groups() not in expected:
                errors.append(f"{key}: unresolved point {injection} (O_T4)")
            else:
                point = match.groups()
                if mode.startswith("business-reject:") and mode not in expected[point]:
                    errors.append(f"{key}: {injection} undeclared {mode}")
                actual[point].add(mode)
        if status != "feasible":
            reason = re.fullmatch(r"infeasible\s*[—:-]\s*(.+)", status)
            if not reason or not substantive(reason[1], outcome=True):
                errors.append(f"{key}: expected feasible or infeasible with a reason")
            continue
        if not substantive(result, outcome=True) or not source:
            errors.append(f"{key}: expected observable outcome and source")
        cases = re.findall(rf"{ARROW}(tc-int-{SLUG}){END}", test)
        if len(cases) != 1:
            errors.append(f"{key}: expected one integration case")
        for case in cases:
            if not any(step.startswith(case + "#") for step in steps.get(key, ())):
                errors.append(f"{key}: {case} missing direct checking step (O_T6)")
            try:
                index.check_fault(key, case)
            except ValueError as exc:
                errors.append(f"{key}: {exc}")
    if not control:
        errors.append(f"{name}/FLT-000: missing feasible happy-path control")
    for point, required in expected.items():
        for mode in sorted(required - actual[point]):
            errors.append(f"{name}: шаг {point[0]} → {point[1]} has no mandatory mode {mode} (O_T1)")
    return errors


def _api_registry(index, slug):
    path = index.source(slug)
    md = index.data[path]
    machine = _machine(path, md)
    if machine not in index.data:
        raise ValueError(f"{slug}: missing declared operation contract")
    return read_codes(md.decode("utf-8-sig"), index.data[machine], path=machine, snapshot=index.data)


def check_completeness(snapshot: Snapshot, affected=None, *, changed=None,
                       index=None, direct=None) -> tuple[list[str], list[str]]:
    """With a release scope, obligations outside the scope stay visible as debt."""
    errors, debt = [], []
    index = index or CaseIndex(snapshot, plan=True)
    by_scenario = _step_index(index) if direct is None else direct
    if affected is not None:
        affected = set(affected)
    catalogs = defaultdict(list)
    apis = {}
    api_users = defaultdict(set)
    scenarios = {}
    for slug, path in sorted(index.paths.items()):
        if not slug.startswith(("scn-", "tc-flt-", "api-")):
            continue
        try:
            if index.metadata(slug).get("status") == "deprecated":
                continue
            if slug.startswith("scn-"):
                scenarios[slug] = parse_scenario(snapshot, path)
            elif slug.startswith("tc-flt-"):
                for owner in set(LINK.findall("\n".join(Document(snapshot[path].decode("utf-8-sig")).lines))):
                    if owner.startswith("scn-"):
                        catalogs[owner].append(slug)
            else:
                apis[slug] = _api_registry(index, slug)
        except ValueError as exc:
            current = affected is None or slug in affected or changed is not None and path in changed
            (errors if current else debt).append(f"{slug}: {exc}")
    for slug in sorted(catalogs.keys() - scenarios.keys()):
        if affected is None or slug in affected:
            errors.append(f"{slug}: unresolved scenario for fault catalog {catalogs[slug]}")
    for slug, scenario in scenarios.items():
        target = errors if affected is None or slug in affected else debt
        issues = scenario.errors.copy()
        path = index.paths[slug]
        steps = by_scenario[slug]
        outcomes = {slug + "#" + key for key in scenario.outcomes}
        text = snapshot[path].decode("utf-8-sig")
        facets = oe_references(text)
        if target is debt:
            # 4.x accepted a link anywhere in visible Markdown. Keep that
            # credit for untouched scenarios, but surface the missing table.
            historical = set(OE.findall("\n".join(Document(text).lines)))
            for ref in sorted(historical - facets):
                issues.append(f"{ref}: legacy OE link outside the scenario mapping table")
        for ref in sorted((outcomes | facets) - steps.keys()):
            issues.append(f"{ref}: no direct integration step result")
        for ref in sorted(steps.keys() - outcomes):
            if ref.startswith(slug + "#"):
                issues.append(f"{ref}: unresolved scenario outcome")
        expected = {}
        for call in scenario.calls:
            codes = call.codes
            if call.target.startswith("api-"):
                api, _, operation = call.target.partition("/")
                api_users[api].add(slug)
                if api not in apis or operation not in apis[api].operations:
                    issues.append(f"шаг {call.step} → {call.target}: unresolved API operation")
                else:
                    codes = apis[api].for_operation(operation)
            modes = {"unavailable", "tech-error"}
            if call.write:
                modes.update({"unknown-outcome", "duplicate", "restart"})
            if codes:
                modes.add("unknown-code")
                modes.update("business-reject:" + code for code in codes)
            expected[(call.step, call.target)] = modes
        if expected or catalogs[slug]:
            if len(catalogs[slug]) != 1:
                issues.append(f"expected one fault catalog, found {len(catalogs[slug])}")
            else:
                try:
                    issues.extend(_fault_matrix(index, catalogs[slug][0], expected, steps))
                except ValueError as exc:
                    issues.append(str(exc))
        target.extend(f"{slug}: {msg}" for msg in issues)
    for api, registry in apis.items():
        path = index.paths[api]
        touched = affected is None or bool(api_users[api] & affected)
        if changed is not None:
            touched |= path in changed or _machine(path, snapshot[path]) in changed
        target = errors if touched else debt
        target.extend(f"{api}: {msg}" for msg in registry.errors)
    return list(dict.fromkeys(errors)), list(dict.fromkeys(debt))
