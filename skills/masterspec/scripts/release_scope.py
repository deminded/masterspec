"""Reconstruct the normative scope across published and pending release packages."""
from pathlib import Path
import os

from algorithm_basis import check_algorithms, fields
from change_projection import SCOPE, project_plan, spec_slice
from scenario_coverage import affected_scenarios, check_completeness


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
                if name != flow.name:
                    SCOPE.check(package, flow.specs)
                future = project_plan(package, flow.specs, live, review=not (package / "import-map.json").is_file())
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
