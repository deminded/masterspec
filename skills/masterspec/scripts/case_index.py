"""Resolve step evidence and surface owners against a single specification snapshot."""
from __future__ import annotations

from collections import defaultdict
import os
from pathlib import Path, PurePosixPath
import re
import stat

from case_model import CRITICALITY, Case, parse_case
from case_yaml import operations as operations
from change_projection import declared_review_sidecar, require, safe_path
from evidence_markdown import Document
from evidence_profile import profile, source_location
from norm_coverage import (
    ARROW, END, EVIDENCE, SLUG, STEP, TC_DIRS, Snapshot, SourceIndex, clause_changes, definition_error, resolvable_evidence,
    rows, substantive,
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


class CaseIndex(SourceIndex):
    def __init__(self, snapshot: Snapshot, *, baseline=False):
        super().__init__(snapshot, baseline=baseline)
        self.cases = {}

    def prior_case(self, name: str) -> Case:
        """Recover previously legal observations without changing the strict inventory."""
        case = self.case(name)
        if case.errors and not case.observed_steps and b"evidence" in self.data[name]:
            prior = parse_case(name, self.data[name], old_spacing=True)
            if prior.observed_steps:
                return prior
        return case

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
                    self.check_fault(key, case.slug, case.factory)
                else:
                    self.check_clause(key, case.factory)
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
        observations = {}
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
            for step, detail in case.observed_steps.items():
                for item in detail.observations:
                    observations[f"{case.slug}#{step}/{item.id}"] = dict(
                        expect=item.expect, refs=list(item.refs), depends_on=list(item.depends_on), line=item.line)
            for step, refs in case.steps.items():
                for key in refs:
                    if key in matrix:
                        matrix[key].append(case.slug + "#" + step)
        return dict(by_source=dict(matrix), without_step=[k for k in matrix if not matrix[k]],
                    without_acceptance=[k for k in matrix if k.startswith("fn-")
                                        and not any(link.startswith("tc-acc-") for link in matrix[k])],
                    by_observation=dict(sorted(observations.items())),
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


def previous_evidence(index: CaseIndex, path: str, *, baseline=True) -> dict:
    """Keep obligations from a damaged sibling or an older, unsectioned result.

    An unassigned reference is a potential loss, never positive coverage.
    Do not invent a stable address for it or for an ambiguous old marker.
    """
    if path not in index.data:
        return {}
    case = index.prior_case(path) if baseline else index.case(path)
    if not case.active:
        return {}
    if not case.errors or case.observed_steps:
        return {"steps": case.steps, "unassigned": []}
    text = index.data[path].decode("utf-8-sig")
    uncertain = set()
    with source_location(path):
        profile(text, case.slug)
        prior = resolvable_evidence(text, unassigned=uncertain)
    if case.legacy:
        doc = Document(text)
        result = False
        for i, line in enumerate(doc.case_lines()):
            if i in doc.sections or "**Действие:**" in line:
                result = False
            if "**Ожидаемый результат:**" in line:
                _, _, line = line.partition("**Ожидаемый результат:**")
                result = True
            if result:
                uncertain.update(EVIDENCE.findall(line))
    uncertain.difference_update(*prior.values())
    return {"steps": prior, "unassigned": sorted(uncertain)}


def case_ledger(previous: CaseIndex, index: CaseIndex) -> dict:
    """Snapshot both sides so a future parser cannot silently lose the same link twice."""
    return {path: dict(before=previous_evidence(previous, path), after=previous_evidence(index, path, baseline=False))
            for path in sorted(set(case_paths(previous.data)) | set(case_paths(index.data)))
            if previous.data.get(path) != index.data.get(path)}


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
        if new and new.active and new.errors:
            continue  # The changed case already has a blocking diagnostic.
        # A broken sibling must not erase the old step's coverage. Resolve
        # individual actions again when the case parser could only read part of it.
        snapshot = previous_evidence(previous, path)
        prior = snapshot["steps"]
        remaining = new.steps if new and new.active else {}
        retained = new.references if new and new.active else set()
        removed = ({key for refs in prior.values() for key in refs} | set(snapshot["unassigned"])) - retained
        dropped.update(removed)
        if old.acceptance:
            acceptance.update(removed)
        lost.update(old.slug + "#" + step for step in prior.keys() - remaining.keys())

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
                errors.extend(f"{path}: {error}" for error in case.errors)
            elif not case.legacy and case.errors:
                errors.extend(f"{path}: {error}" for error in case.errors if error not in previous.case(path).errors)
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
    changes = None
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
            evidence = case.steps.get(step, [])
            keys = [row[0]]
            if evidence and row[0] not in evidence:
                # The old address belongs to the route and plan. A live
                # successor step must cite a surviving outcome, not a dead key.
                if changes is None:
                    changes = clause_changes(before, after)
                if changes.get(row[0]) == "removed":
                    keys = []
            if len(row) == 4 and row[3] not in ("", "-", "—"):
                keys.append(row[3])
            for key in keys:
                if key not in evidence:
                    errors.append(f"{row[1]}: expected -> {key} on the step result")
    return list(dict.fromkeys(errors))
