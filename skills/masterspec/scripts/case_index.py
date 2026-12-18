"""Resolve step evidence and surface owners against a single specification snapshot."""
from __future__ import annotations

from collections import defaultdict
import os
from pathlib import Path, PurePosixPath
import re
import stat

from case_model import CRITICALITY, Case, mapping, parse_case
from change_projection import SCOPE, declared_review_sidecar, header_text, require, safe_path, visible_body_lines
from norm_coverage import (
    ARROW, END, SLUG, STEP, TC_DIRS, Snapshot, clauses, definition_error, fault_sources, rows, substantive,
)


def _entry(path: Path):
    """Only for direct children of an already checked directory."""
    info = path.lstat()
    require(not stat.S_ISLNK(info.st_mode) and not (getattr(info, "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)), f"symlink/junction input is unsupported: {path}")
    return info


def _read_file(path: Path, info) -> bytes:
    require(stat.S_ISREG(info.st_mode), f"expected regular file: {path}")
    require(info.st_nlink == 1, f"hard-linked input is unsupported: {path}")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        require(os.path.samestat(info, opened) and opened.st_nlink == 1, f"input replaced during read: {path}")
        return stream.read()


def read_snapshot(root: Path, layer: str = "spec") -> Snapshot:
    """Read only normative Markdown and declared API contracts, never plans or code."""
    root = safe_path(root)
    if not root.is_dir():
        raise ValueError(f"missing factory: {root}")
    snapshot = {}

    def visit(path: Path):
        # Walk a checked parent once. Resolving every ancestor for every individual
        # Markdown file makes large factories particularly slow on Windows.
        info = _entry(path)
        if stat.S_ISDIR(info.st_mode):
            for child in sorted(path.iterdir()):
                if child.name.casefold() not in {".git", ".work", ".research", "changes", "03-codemap"}:
                    visit(child)
        elif path.suffix == ".md":
            name = path.relative_to(root).as_posix()
            data = _read_file(path, info)
            snapshot[name] = data
            if name.startswith("02-specifications/04-apis/"):
                machine = declared_review_sidecar(data)
                if machine:
                    sidecar = path.with_name(machine)
                    try:
                        machine_info = _entry(sidecar)
                    except FileNotFoundError:
                        return  # check_target reports a missing operation contract at its use site
                    snapshot[sidecar.relative_to(root).as_posix()] = _read_file(sidecar, machine_info)

    for directory in ("01-requirements", "02-specifications"):
        if safe_path(root / directory).exists():
            visit(root / directory)
        if layer == "req":
            break
    return snapshot


def case_paths(snapshot: Snapshot):
    for name in sorted(snapshot):
        path = PurePosixPath(name)
        if name.startswith(TC_DIRS) and name.endswith(".md") and path.stem.startswith(("tc-acc-", "tc-int-")):
            yield name


def operations(document: dict):
    """Only real operation declarations count, never examples or external references."""
    if "openapi" in document:
        sections = ("paths", "webhooks")
        verbs = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
    elif str(document.get("asyncapi", "")).startswith("2."):
        sections = ("channels",)
        verbs = {"publish", "subscribe"}
    elif str(document.get("asyncapi", "")).startswith("3."):
        items = document.get("operations")
        if isinstance(items, dict):
            yield from (name for name, operation in items.items() if isinstance(operation, dict))
        return
    else:
        return
    for section in sections:
        items = document.get(section, {})
        if isinstance(items, dict):
            for item in items.values():
                if not isinstance(item, dict):
                    continue
                for verb, operation in item.items():
                    if verb in verbs and isinstance(operation, dict) and isinstance(operation.get("operationId"), str):
                        yield operation["operationId"]


def fault_rows(path: str, data: bytes):
    slug = PurePosixPath(path).stem
    seen = set()
    for row in rows(data.decode("utf-8-sig"), "Матрица отказов"):
        if len(row) != 8 or not re.fullmatch(r"FLT-[A-Z0-9-]+", row[0]) or row[0] in seen:
            raise ValueError(f"{slug}: duplicate or malformed fault row {row[0]}")
        seen.add(row[0])
        if row[6] == "feasible":
            yield slug + "/" + row[0], re.findall(rf"{ARROW}(tc-int-{SLUG}){END}", row[-1])
        elif not re.match(r"^infeasible\s*[—:-]\s*\S", row[6], re.I):
            raise ValueError(f"{slug}/{row[0]}: expected feasible or infeasible with a reason")
    if not seen:
        raise ValueError(f"{slug}: missing fault matrix")


class CaseIndex:
    def __init__(self, snapshot: Snapshot):
        self.data = snapshot
        self.paths = {}
        self.duplicates = set()
        for name in snapshot:
            if name.endswith(".md"):
                slug = PurePosixPath(name).stem
                if slug in self.paths:
                    self.duplicates.add(slug)
                self.paths[slug] = name
        self.cases = {}
        self._clauses = {}
        self._operations = {}
        self._metadata = {}
        self._types, _ = SCOPE.routing_types()

    def source(self, slug: str) -> str:
        if slug not in self.paths or slug in self.duplicates:
            raise ValueError(f"missing or ambiguous owner: {slug}")
        return self.paths[slug]

    def metadata(self, slug: str) -> dict:
        if slug not in self._metadata:
            data = self.data[self.source(slug)]
            meta = mapping(header_text(data.decode("utf-8-sig")))
            prefix = next((name for name in self._types if slug.startswith(name + "-")), "")
            kind = meta.get("type")
            if (not prefix or not isinstance(kind, str) or self._types.get(kind) != self._types[prefix]
                    or meta.get("slug") != slug):
                raise ValueError(f"{slug}: source type or slug does not match path")
            self._metadata[slug] = meta
        return self._metadata[slug]

    def norms(self, slug: str) -> dict:
        if slug not in self._clauses:
            self._clauses[slug] = clauses(slug, self.data[self.source(slug)], reject_duplicates=True)
        return self._clauses[slug]

    def check_clause(self, key: str) -> None:
        slug = key.split("#")[0]
        definition = self.norms(slug).get(key)
        if definition is None:
            raise ValueError(f"unresolved clause: {key}")
        if error := definition_error(key, definition):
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
                ids = list(operations(document))
                if len(ids) != len(set(ids)):
                    raise ValueError(f"{slug}: ambiguous operationId")
                self._operations[slug] = set(ids)
            if point not in self._operations[slug]:
                raise ValueError(f"unresolved API operation: {target}")
        elif (slug.startswith(("nfr-", "rules-")) or (slug.startswith("alg-") and point.startswith("rule-"))
              or (slug.startswith("scn-") and point.startswith("branch-"))
              or (slug.startswith("fn-") and re.match(r"AC-|A\d", point))):
            try:
                self.check_clause(slug + "#" + point)
            except ValueError as exc:
                raise ValueError(f"unresolved surface point: {target} ({exc})") from exc
        else:
            body = "\n".join(visible_body_lines(self.data[path].decode("utf-8-sig")))
            anchor = r"^ {0,3}#{2,6}[ \t]+(?:\x60|\*\*)?"
            if len(re.findall(rf"{anchor}{re.escape(point)}(?:\x60|\*\*)?(?=[ \t:—–]|\.(?:\s|$)|$)", body, re.M)) != 1:
                raise ValueError(f"unresolved surface point: {target}")

    def case(self, name: str) -> Case:
        if name in self.cases:
            return self.cases[name]
        case = self.cases[name] = parse_case(name, self.data[name])
        if case.slug in self.duplicates:
            case.errors.append("duplicate case slug")
        for slug in case.sources:
            try:
                meta = self.metadata(slug)
                if meta.get("status") == "deprecated":
                    case.errors.append(f"retired source: {slug}")
                if meta.get("factory", case.factory) != case.factory:
                    case.errors.append(f"foreign source: {slug}")
                rank = CRITICALITY
                if (slug.startswith("fn-") and meta.get("criticality") in rank and case.criticality in rank
                        and rank.index(meta["criticality"]) > rank.index(case.criticality)):
                    case.errors.append(f"criticality below {slug}")
            except ValueError as exc:
                case.errors.append(str(exc))
        for key in sorted(case.references):
            try:
                if key.startswith("tc-flt-"):
                    for target in fault_sources(self.data, key, case.slug):
                        owner = re.split("[#/]", target)[0]
                        meta = self.metadata(owner)
                        if meta.get("status") == "deprecated" or meta.get("factory", case.factory) != case.factory:
                            raise ValueError(f"{key}: retired or foreign fault outcome source: {target}")
                        if "#" in target:
                            self.check_clause(target)
                        elif "/" in target:
                            self.check_target(target)
                else:
                    self.check_clause(key)
            except ValueError as exc:
                case.errors.append(str(exc))
        for surface in case.surfaces:
            try:
                self.check_target(surface["target"])
            except ValueError as exc:
                case.errors.append(f"{surface['step']}: {exc}")
        case.errors = list(dict.fromkeys(case.errors))
        return case

    def trace(self) -> dict:
        """Start with the basis, including clauses for which no case has been written."""
        matrix = defaultdict(list)
        surface_index = defaultdict(list)
        issues = []
        for slug, path in sorted(self.paths.items()):
            if not slug.startswith(("fn-", "nfr-", "alg-", "rules-", "scn-", "tc-flt-")):
                continue
            try:
                if self.metadata(slug).get("status") == "deprecated":
                    continue
                if slug.startswith("tc-flt-"):
                    for key, slugs in fault_rows(path, self.data[path]):
                        matrix[key] = []
                        issues.extend(self.fault_errors(key, slugs))
                else:
                    for key, statement in self.norms(slug).items():
                        matrix[key] = []
                        if error := definition_error(key, statement):
                            issues.append(error)
            except ValueError as exc:
                issues.append(f"{path}: {exc}")
        for path in case_paths(self.data):
            case = self.case(path)
            if not case.active:
                continue
            for surface in case.surfaces:
                link = case.slug + "#" + surface["step"]
                surface_index[surface["target"]].append(dict(step=link, role=surface["role"], valid=not case.errors,
                                                             condition=surface["condition"]))
            if case.errors:
                continue
            for step, refs in case.steps.items():
                for key in refs:
                    if key in matrix:
                        matrix[key].append(case.slug + "#" + step)
        return dict(by_source=dict(matrix), without_step=[k for k in matrix if not matrix[k]],
                    without_acceptance=[k for k in matrix if k.startswith("fn-")
                                        and not any(link.startswith("tc-acc-") for link in matrix[k])],
                    by_surface=dict(sorted(surface_index.items())), issues=issues)

    def fault_errors(self, ref: str, slugs: list[str]) -> list[str]:
        if not slugs:
            return [f"{ref}: no linked case"]
        errors = []
        for slug in slugs:
            try:
                case = self.case(self.source(slug))
            except ValueError as exc:
                errors.append(f"{ref}: {exc}")
                continue
            if not case.active or ref not in case.references or case.errors:
                errors.append(f"{ref}: expected a valid step result in {slug}")
        return errors


def check_continuity(previous: CaseIndex, index: CaseIndex, route: str) -> list[str]:
    """Keep live evidence and stable addresses when a case changes or disappears."""
    dropped, acceptance, lost = set(), set(), set()
    errors = []
    for path in case_paths(previous.data):
        if previous.data[path] == index.data.get(path):
            continue
        old = previous.case(path)
        if not old.active:
            continue
        new = index.case(path) if path in index.data else None
        if not old.errors:
            retained = new.references if new and new.active and not new.errors else set()
            removed = old.references - retained
            dropped.update(removed)
            if old.acceptance:
                acceptance.update(removed)
        if new and new.active and new.errors:
            continue  # The changed case already has a blocking diagnostic.
        remaining = new.steps if new and new.active else {}
        lost.update(old.slug + "#" + step for step in old.steps.keys() - remaining.keys())

    if dropped:
        # The matrix only contains active source clauses. Old gaps and retired
        # requirements do not turn an unrelated change into a full migration.
        current = index.trace()
        missing_acceptance = acceptance.intersection(current["without_acceptance"])
        for key in sorted(missing_acceptance):
            errors.append(f"{key}: lost the last acceptance step")
        for key in sorted(dropped.intersection(current["without_step"]) - missing_acceptance):
            errors.append(f"{key}: lost the last test step")

    for row in rows(route, "Перенос шагов"):
        if row == ["Старый шаг", "Новый шаг", "Сверка потребителей"]:
            continue
        if len(row) != 3 or row[0] not in lost or not substantive(row[2]):
            errors.append(f"Перенос шагов: invalid, unexplained or stale mapping: {row}")
            continue
        source, target, _ = row
        lost.remove(source)
        if target == "removed":
            continue
        match = STEP.fullmatch(target)
        if match and match[1] in index.paths:
            replacement = index.case(index.paths[match[1]])
            if replacement.active and not replacement.errors and match[2] in replacement.steps:
                continue
        errors.append(f"{source}: invalid replacement step: {target}")
    errors.extend(f"{link}: missing consumer decision in route-run / Перенос шагов" for link in sorted(lost))
    return errors


def check_changes(before: Snapshot, after: Snapshot, route: str) -> list[str]:
    """Gate authored cases. Existing debt elsewhere does not prevent an unrelated review."""
    index = CaseIndex(after)
    previous = CaseIndex(before)
    errors = check_continuity(previous, index, route)
    for path in case_paths(after):
        case = index.case(path)
        if case.active:
            if before.get(path) != after[path]:
                errors.extend(f"{case.slug}: {error}" for error in case.errors)
            elif not case.legacy and case.errors:
                errors.extend(f"{case.slug}: {error}" for error in case.errors if error not in previous.case(path).errors)
    for path, data in after.items():
        if not path.startswith(TC_DIRS[1] + "tc-flt-") or not path.endswith(".md"):
            continue
        changed = before.get(path) != data
        try:
            if index.metadata(PurePosixPath(path).stem).get("status") == "deprecated":
                continue
            for ref, slugs in fault_rows(path, data):
                if changed or any(before.get(TC_DIRS[1] + slug + ".md") != after.get(TC_DIRS[1] + slug + ".md")
                                  for slug in slugs):
                    errors.extend(index.fault_errors(ref, slugs))
        except ValueError as exc:
            if changed:
                errors.append(str(exc))
    for row in rows(route, "Покрытие норм"):
        if len(row) < 2 or not row[1].startswith(("tc-acc-", "tc-int-")):
            continue
        slug, _, step = row[1].partition("#")
        if slug not in index.paths:
            continue  # check_coverage reports missing steps
        case = index.case(index.paths[slug])
        if not case.active:
            errors.append(f"{row[1]}: deprecated evidence")
        elif not case.legacy:
            errors.extend(f"{case.slug}: {error}" for error in case.errors)
            keys = [row[0]]
            if len(row) == 4 and row[3] not in ("", "-", "—"):
                keys.append(row[3])
            for key in keys:
                if key not in case.steps.get(step, []):
                    errors.append(f"{row[1]}: expected -> {key} on the step result")
    return list(dict.fromkeys(errors))
