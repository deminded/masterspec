"""Observation-level review data. No inference of business meaning or test execution."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import PurePosixPath
import re

from case_index import CaseIndex, case_ledger
from change_projection import declared_review_sidecar, require
from evidence_profile import Step, profile, source_location
from norm_coverage import (
    AC_POINTER, STEP, TC_DIRS, ac_opening, clause_changes, fault_sources, resolvable_evidence, rows,
)


def revision(value) -> str:
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def describe(slug: str, step: Step, resolve, *, context=None) -> dict:
    """Identify an observation by name, never by position or by all refs of its step."""
    records = {}
    local = {o.id: o for o in step.observations}
    versions = {}
    for name in step.order():
        obs = local[name]
        address = f"{slug}#{step.id}/{name}"
        try:
            sources = {ref: resolve(ref) for ref in obs.refs}
        except ValueError as exc:
            raise ValueError(f"{address} line {obs.line}: {exc}") from exc
        record = dict(context=context, action=step.action, data=step.data, expect=obs.expect, refs=list(obs.refs),
                      sources=sources, depends_on={key: versions[key] for key in obs.depends_on})
        # Position is diagnostic only. The fingerprint includes the entire
        # transitive dependency chain but excludes unrelated observations.
        versions[name] = revision(["md-v1", address, record])
        records[address] = dict(record, line=obs.line, revision=versions[name])
    return records


def compare(before: dict, after: dict) -> dict:
    """Compare bindings before aggregating anything by step or source."""
    pairs, required, errors = {}, {}, []
    dropped, added = {}, {}
    for address in sorted(before.keys() | after.keys()):
        old, new = before.get(address), after.get(address)
        if not old or not new:
            changes = ["added" if new else "removed"]
        else:
            changes = [field for field in ("context", "action", "data", "expect", "refs", "sources", "depends_on")
                       if old[field] != new[field]]
            if "refs" in changes:
                step = address.rpartition("/")[0]
                for ref in set(old["refs"]) - set(new["refs"]):
                    dropped.setdefault((step, ref), []).append(address)
                for ref in set(new["refs"]) - set(old["refs"]):
                    added.setdefault((step, ref), []).append(address)
        pairs[address] = dict(before=old, after=new, changes=changes)
        if changes:
            required[address] = new["revision"] if new else revision(["removed", old["revision"]])
    for step, ref in sorted(dropped.keys() & added.keys()):
        errors.append(f"{step}: {ref} moved between existing observations "
                      f"{dropped[step, ref]} -> {added[step, ref]}. Restore the binding or split the new observation.")
    return dict(observations=pairs, review_required=required, errors=errors)


def _source(index, ref, case, factory):
    if not ref.startswith("tc-flt-"):
        index.metadata(ref.partition("#")[0])
        index.check_clause(ref, factory)
        value = index.norms(ref.partition("#")[0])[ref]
        if (ref.startswith("nfr-") and index.metadata(ref.partition("#")[0]).get("evidence") == "md-v1"
                and re.fullmatch(r"deadline_s: [1-9][0-9]*", value)):
            return {"deadline_s": int(value.partition(": ")[2])}
        return value
    index.check_fault(ref, case, factory)
    catalog, fault = ref.split("/")
    body = index.data[index.source(catalog)].decode("utf-8-sig")
    row, = [r for r in rows(body, "Матрица отказов") if r[0] == fault]
    sources = {}
    for target in fault_sources(index.data, ref, case):
        owner = re.split("[#/]", target)[0]
        if "#" in target:
            sources[target] = index.norms(owner)[target]
        else:
            path = index.source(owner)
            content = index.data[path]
            sources[target] = sha256(content).hexdigest()
            if companion := declared_review_sidecar(content):
                machine = PurePosixPath(path).with_name(companion).as_posix()
                require(machine in index.data, f"missing source contract: {machine}")
                sources[machine] = sha256(index.data[machine]).hexdigest()
    return dict(row=row, sources=sources)


def _profile(index, slug):
    path = index.source(slug)
    with source_location(path):
        return profile(index.data[path].decode("utf-8-sig"), slug)


def _view(index, slug, selected=None, *, diagnostics=None):
    if slug not in index.paths:
        return {}
    path = index.source(slug)
    if not _profile(index, slug):
        return {}
    meta = index.metadata(slug)
    if meta.get("status") == "deprecated":
        return {}
    case = index.prior_case(path) if diagnostics is None else index.case(path)
    require(case.observed_steps, f"{path}: missing md-v1 steps. " + "\n".join(case.errors))
    if diagnostics is not None:
        diagnostics.extend(f"{path}: {error}" for error in case.errors)
    records = {}
    surfaces = {row["step"]: row for row in case.surfaces}
    preceding = []
    for step in case.observed_steps.values():
        surface = surfaces.get(step.id)
        if selected is None or step.id in selected:
            context = dict(preconditions=case.preconditions, surface=surface)
            if preceding:
                context["preceding"] = preceding.copy()
            records.update(describe(slug, step, lambda ref: _source(index, ref, slug, meta.get("factory")),
                                    context=context))
        # A plan can select just the product step. Its inputs still depend on
        # the ordered actions and established state in the preceding steps.
        # Do not let the order of items in a result list affect this context.
        prior = dict(step=step.id, action=step.action, data=step.data, surface=surface)
        if not step.references:
            prior["setup"] = {o.id: dict(expect=o.expect, depends_on=list(o.depends_on))
                              for o in step.observations}
        preceding.append(prior)
    return records


def _acceptance(index, key):
    """A pointer with free prose gets an explicit human verdict, even if structurally valid."""
    slug = key.partition("#")[0]
    value = index.norms(slug).get(key)
    if value and AC_POINTER.match(ac_opening(value)):
        index.check_clause(key)
        return dict(expect=value, revision=revision(["acceptance", key, value]))


def select(checks, route):
    selected, clauses = {}, set()
    for name, check in checks.items():
        for ref in check.basis:
            if STEP.fullmatch(ref):
                selected.setdefault(ref, []).append(name)
            elif ref.startswith("fn-") and "#" in ref:
                clauses.add(ref)
    for row in rows(route, "Покрытие норм"):
        if len(row) >= 2 and STEP.fullmatch(row[1]):
            selected.setdefault(row[1], [])
    return selected, clauses


def _current(index, scope, keys, diagnostics):
    records, accepted = {}, {}
    for slug, names in sorted(scope.items()):
        observations = _view(index, slug, names, diagnostics=diagnostics)
        records.update(observations)
        if not observations and slug in index.paths and index.case(index.source(slug)).active:
            data = index.data[index.source(slug)].decode("utf-8-sig")
            for step, refs in resolvable_evidence(data).items():
                if names is None or step in names:
                    keys.update(ref for ref in refs if ref.startswith("fn-"))
    for value in records.values():
        keys.update(ref for ref in value["refs"] if ref.startswith("fn-"))
    for ref in sorted(keys):
        if ref.partition("#")[0] in index.paths and (item := _acceptance(index, ref)):
            accepted[ref] = item
    return records, accepted


def review(before, after, checks, route):
    """Limit the comparison to changed cases, selected steps and affected consumers."""
    selected, ac = select(checks, route)
    old, new = CaseIndex(before, baseline=True), CaseIndex(after)
    changed = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    owners = {PurePosixPath(path).name.split(".", 1)[0] for path in changed}
    # A legacy sentence can have exactly the same spelling as a typed
    # deadline. Keeping that sentence alone would silently remove the bound.
    for slug in sorted(owners & old.paths.keys() & new.paths.keys()):
        if (slug.startswith("nfr-") and _profile(old, slug)
                and new.metadata(slug).get("status") != "deprecated"):
            require(_profile(new, slug), f"{slug}: cannot drop md-v1 from an active deadline")
    # A changed outcome owner can reach a case through a fault row alone.
    # Include the catalog for discovery. Resolution below still uses only
    # the exact linked rows, so neighbouring outcomes retain their versions.
    for path, body in after.items():
        if path.startswith(TC_DIRS[1] + "tc-flt-") and path.endswith(".md"):
            if owners.intersection(re.findall(r"(?:->|→)\s*`?([a-z0-9-]+)", body.decode("utf-8-sig", "replace"))):
                owners.add(PurePosixPath(path).stem)
    keys = clause_changes(before, after)
    ac.update(k for k, kind in keys.items() if k.startswith("fn-") and kind != "removed")
    scope = {}
    for link in selected:
        slug, _, step = link.partition("#")
        scope.setdefault(slug, set()).add(step)
    # A norm-only edit may change a conclusion without modifying the case.
    for path in sorted(before.keys() | after.keys()):
        slug = PurePosixPath(path).stem
        if not (path.startswith(TC_DIRS) and path.endswith(".md") and slug.startswith(("tc-acc-", "tc-int-"))):
            continue
        body = after.get(path, b"")
        # Do not expand an unrelated legacy case into a migration task.
        if path in changed or (b"evidence" in body and owners.intersection(
                re.findall(r"-> ([a-z0-9-]+)", body.decode("utf-8-sig", "replace")))):
            scope[slug] = None
    original = {}
    for slug, names in scope.items():
        prior = _view(old, slug, names)
        if prior and slug in new.paths and new.metadata(slug).get("status") != "deprecated":
            require(_profile(new, slug), f"{slug}: cannot drop md-v1 from an active case")
        original.update(prior)
    diagnostics = []
    current, pointers = _current(new, scope, ac, diagnostics)
    result = compare(original, current)
    result["errors"].extend(diagnostics)
    result["case_ledger"] = case_ledger(old, new)
    for key, value in pointers.items():
        result["review_required"][key] = value["revision"]
    result["acceptance_review"] = pointers
    result["revisions"] = {key: value["revision"] for key, value in {**current, **pointers}.items()}
    result["full_cases"] = sorted({key.partition("#")[0] for key in current
                                   if scope[key.partition("#")[0]] is None})
    result["facts"] = facts(current, selected)
    if checks:
        result["errors"].extend(_missing_checks(current, result["review_required"], selected, checks))
    return result


def _missing_checks(records, required, selected, checks):
    """A changed source can invalidate a result even when the case is byte-identical."""
    for address in sorted(required):
        if address not in records or not records[address]["refs"]:
            continue  # removed results, setup and acceptance pointers have no fact of their own
        link = address.rpartition("/")[0]
        if not any(checks[name].level != "наблюдение" for name in selected.get(link, ())):
            yield f"test-plan.md: missing check for changed observation {address}. Use {link}"


def facts(records, selected):
    result = {}
    for address, item in records.items():
        checks = selected.get(address.rpartition("/")[0])
        if item["refs"] and checks:
            limits = {ref: value["deadline_s"] for ref, value in item["sources"].items()
                      if isinstance(value, dict) and "deadline_s" in value}
            result[address] = dict(checks=sorted(checks), deadlines=limits)
    return result


def published(live, checks, route, expected, full_cases=(), *, required=()):
    """Re-resolve the exact owners in the release tree, including dependencies outside the delta."""
    selected, ac = select(checks, route)
    scope = {}
    for address in [*selected, *expected]:
        if address.startswith("fn-"):
            ac.add(address)
        else:
            slug, _, step = address.partition("#")
            scope.setdefault(slug, set()).add(step.partition("/")[0])
    scope.update(dict.fromkeys(full_cases))
    errors = []
    records, pointers = _current(CaseIndex(live), scope, ac, errors)
    errors.extend(_missing_checks(records, required, selected, checks))
    require(not errors, "\n".join(errors))
    actual = {key: value["revision"] for key, value in {**records, **pointers}.items()}
    stale = sorted(k for k in actual.keys() | expected.keys() if actual.get(k) != expected.get(k))
    require(not stale, f"Observation review changed or missing for {stale}. Reconcile with the approved specification.")
    return facts(records, selected)
