"""Reconstruct the normative scope across published and pending release packages."""
from pathlib import Path
import os
from tempfile import TemporaryDirectory

from algorithm_basis import check_algorithms, fields
from change_projection import SCOPE, project_plan, spec_slice
from norm_coverage import substantive
from scenario_coverage import affected_scenarios, check_completeness


def _project_package(package, specs, snapshot, *, projected):
    def apply(root):
        SCOPE.check(package, root)
        return project_plan(package, root, snapshot, review=not (package / "import-map.json").is_file())

    if not projected:
        return apply(specs)
    # Scope and projection both inspect owner/sidecar pairs. Give both the
    # accumulated release tree without changing the project's working files.
    with TemporaryDirectory(prefix="mspx-plan-") as directory:
        root = Path(directory)
        for name, data in snapshot.items():
            if name != "00-masterspec-index.md":
                SCOPE.target_path(name)
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as file:
                file.write(data)
        return apply(root)


def assessment(flow, before=None, after=None):
    """Retain edges that disappeared, including edits overwritten by later packages."""
    from workflow import git_output, sync_baseline
    if before is None:
        before = spec_slice(flow.specs, review=True)
    live = before.copy()
    initial = before.copy()
    affected = set()
    changed = set()
    package_affected = set()
    package_paths = set()

    def include(name, old, new, paths):
        scenarios = affected_scenarios(old, new)
        affected.update(scenarios)
        changed.update(paths)
        if name == flow.name:
            package_affected.update(scenarios)
            package_paths.update(paths)

    receipts = flow.release_progress()[0] if flow.branch.get("order") else {}
    if receipts:
        prefix = os.fsdecode(git_output(flow.root, "rev-parse", "--show-prefix")).rstrip("\r\n")
        for name, receipt in reversed(list(receipts.items())):
            earlier = initial.copy()
            for path, fingerprint in receipt["before"].items():
                if path == "00-masterspec-index.md":
                    continue
                SCOPE.target_path(path)
                if fingerprint is None:
                    earlier.pop(path, None)
                else:
                    earlier[path] = sync_baseline(flow.root, receipt, path, prefix)
            include(name, earlier, initial, {p for p in receipt["before"]
                                             if p != "00-masterspec-index.md" and earlier.get(p) != initial.get(p)})
            initial = earlier
    if after is not None:
        # A feature initially knows only its own delta. Re-evaluate the entire
        # integration order at the sync gate, and again against the final tree.
        order = flow.branch.get("order") or [flow.name]
        for name in order:
            if name in receipts:
                continue
            if name == flow.name and live == before:
                future = after
            else:
                package = flow.change.parent / name
                future = _project_package(package, flow.specs, live, projected=live != before)
            include(name, live, future, {p for p in live.keys() | future.keys() if live.get(p) != future.get(p)})
            live = future
    affected.update(affected_scenarios(initial, live, changed))
    # A shared API or rule can gain/lose a consumer in another package. Replay
    # only this package's changed paths against both release endpoints. Never
    # require the verifier to prove another repository's unrelated scenarios.
    if len(flow.branch.get("order") or []) > 1:
        package_affected.update(affected_scenarios(initial, live, package_paths, include_diff=False))
    else:
        package_affected.update(affected)
    errors, debt = check_completeness(live, affected, changed=changed)
    alg_errors, alg_debt = check_algorithms(live, initial)
    errors.extend(alg_errors)
    debt.extend(alg_debt)
    for path in changed:
        if path in live and path.endswith(".md") and Path(path).name.startswith("api-"):
            old = fields(initial.get(path, b"")).get("legacy_code_enum", [])
            new = fields(live[path]).get("legacy_code_enum", [])
            if not isinstance(new, list) or set(new) - set(old):
                errors.append(f"{path}: legacy_code_enum may only be granted by migration")
    return dict(affected=sorted(affected), evidence_scenarios=sorted(package_affected),
                debt=sorted(set(debt)), errors=sorted(set(errors)))


def reconcile(flow, scope=None):
    """Check discrepancies recorded by recover independently of Git drift."""
    from case_yaml import mapping
    from workflow import child, ensure, optional, release
    path = child(flow.specs, "recover", "_reconciliation.yaml")
    name = "openspec/specs/recover/_reconciliation.yaml"
    release.require_clean(flow.root, name)
    if not path.exists():
        return []
    release.require_tracked(flow.root, name)
    manifest = mapping(optional(path).decode("utf-8-sig"))
    owners = set((scope if scope is not None else assessment(flow))["affected"])
    for receipt in flow.release_progress()[0].values():
        owners.update(Path(p).name.split(".", 1)[0] for p in receipt["targets"])
    owners.update(Path(p).stem for p in flow.plan_sources)
    errors, unrelated = [], []
    for kind in ("spec-drift", "declared-not-implemented", "implemented-not-declared", "ambiguous_matches"):
        entries = manifest.get(kind, [])
        ensure(isinstance(entries, list), f"{name}: expected a list for {kind}")
        for i, entry in enumerate(entries, 1):
            address = f"{name} {kind}[{i}]"
            ensure(isinstance(entry, dict), f"{address}: expected a discrepancy record")
            owner = entry.get("owner") or entry.get("slug")
            ensure(owner is None or isinstance(owner, str), f"{address}: expected a single owner slug")
            slug = (owner or "").strip().partition("#")[0].split("/")[-1].removesuffix(".md")
            resolution = entry.get("resolution")
            if (slug and entry.get("status") in ("closed", "resolved")
                    and isinstance(resolution, str) and substantive(resolution)):
                continue
            message = f"{address}: {owner or 'unassigned'} needs a recorded resolution"
            (errors if not slug or slug in owners else unrelated).append(message)
    ensure(not errors, "\n".join(errors))
    return unrelated
