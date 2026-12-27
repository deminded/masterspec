"""Git release branches, feature ownership, integration plans and archive rollover."""

from __future__ import annotations

import argparse
from collections import defaultdict
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import yaml


REGISTRY = "openspec/.mspx-release.json"
BRANCH_DIR = Path(__file__).resolve().parent
sys.dont_write_bytecode = True


def kernel():
    # Loaded lazily: workflow also calls context() from this module.
    if str(BRANCH_DIR) not in sys.path:
        sys.path.insert(0, str(BRANCH_DIR))
    import workflow
    return workflow


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def git(root, *args, allow_failure=False):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    if not allow_failure:
        require(result.returncode == 0, os.fsdecode(result.stderr).strip() or f"git {args[0]} failed")
    return result


def branch_name(root):
    return os.fsdecode(git(root, "symbolic-ref", "--short", "-q", "HEAD",
                           allow_failure=True).stdout).strip()


def validate_id(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,99}", value)
            and ".." not in value and not value.endswith((".", ".lock"))
            and not re.fullmatch(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", value),
            "Release ID must be a portable Git ref component, e.g. 4.1 or 2026-11")
    return value


def release_branches(release):
    return ("release/" + release, "release-" + release)


def release_refs(root):
    """Local branches and fetched remote branches, excluding tags and feature refs."""
    remotes = os.fsdecode(git(root, "remote").stdout).splitlines()
    namespaces = ["refs/heads/"] + [f"refs/remotes/{remote}/" for remote in remotes]
    patterns = [prefix + pattern for prefix in namespaces for pattern in ("release/*", "release-*")]
    refs = os.fsdecode(git(root, "for-each-ref", "--format=%(refname)", *patterns).stdout).splitlines()
    return {ref: match[1] for ref in refs
            if (match := re.search(r"/(release[/-][a-z0-9][a-z0-9._-]{0,99})$", ref))}


def registered_ref(root, refs):
    """Look up the exact project-relative registry, including in nested projects."""
    for ref in refs:
        # ls-tree resolves the literal path relative to -C. Do not decode, trim
        # or re-interpret a project directory as part of a ref:path expression.
        if git(root, "--literal-pathspecs", "ls-tree", "-z", ref, "--", REGISTRY).stdout:
            return ref
    return None


def require_pre_release(root):
    """Direct baseline writes must respect the same release history as start."""
    reason = "Migrate the baseline before release start; a registered release requires a planned change"
    require(not registry(root), reason)
    refs = release_refs(root)
    if git(root, "rev-parse", "--verify", "--quiet", "HEAD", allow_failure=True).returncode == 0:
        refs = ["HEAD", *refs]
    ref = registered_ref(root, refs)
    require(ref is None, f"{reason} ({ref})")


def first_release_branch(release, current, refs):
    options = release_branches(release)
    if current in options:
        return current
    names = set(refs.values())
    matching = names.intersection(options)
    if len(matching) == 1:
        return matching.pop()
    separators = {name[len("release")] for name in names}
    require(len(separators) <= 1,
            f"Both release branch conventions exist; specify --branch {options[0]} or {options[1]}")
    return "release" + next(iter(separators), "/") + release


def branch_mismatch(current, data):
    if current != data["branch"] and current in release_branches(data["release"]):
        return (f"Release branch mismatch: checked out {current}, but {REGISTRY} names {data['branch']}. "
                f"Verify the release history; if {current} is the integration branch, correct only the "
                "registry branch and preserve base_commit.")
    return ""


def registry(root):
    path = kernel().child(root, "openspec", ".mspx-release.json")
    if not path.is_file():
        return None
    value = json.loads(path.read_bytes())
    require(isinstance(value, dict) and value.get("version") == 1, "Invalid release registry version")
    validate_id(value.get("release"))
    require(value.get("branch") in release_branches(value["release"]), "Invalid release branch in registry")
    require(re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", value.get("base_commit", "")),
            "Invalid base commit in release registry")
    previous = value.get("previous_release")
    if previous is not None:
        require(validate_id(previous) != value["release"], "A release cannot be its own predecessor")
    inherited = value.get("inherited")
    require(isinstance(inherited, list) and all(isinstance(n, str) for n in inherited) and
            len(set(inherited)) == len(inherited) and (previous or not inherited), "Invalid rollover list")
    return value


def require_current(data):
    require(not data or data.get("extension") == 5,
            "Finish the current release with its original MasterSpec version. "
            "Use MasterSpec 5 to start the next release.")


def changes(root):
    work = kernel()
    directory = work.project_directory(root, "changes")
    found = {}
    if not directory.exists():
        return found
    for path in sorted(directory.iterdir()):
        if path.name == "archive" or path.name.startswith(".") or not path.is_dir():
            continue
        work.plain(path)
        meta = yaml.safe_load(work.optional(work.child(path, ".openspec.yaml"))) or {}
        if isinstance(meta, dict) and meta.get("schema") == work.SCHEMA:
            found[path.name] = meta
    return found


def wrong_owners(items, data):
    return sorted(name for name, meta in items.items()
                  if meta.get("mspx_release") != data["release"] or
                  meta.get("mspx_feature_branch") != f"feature/{data['release']}/{name}")


def dirty(root, *paths):
    raw = git(root, "status", "--porcelain=v1", "--no-renames", "-z", "--untracked-files=all",
              "--", *paths).stdout
    if not raw:
        return []
    # Porcelain paths are repository-relative even when the project lives in a subdirectory.
    changes = git(root, "rev-parse", "--show-prefix").stdout.rstrip(b"\r\n") + b"openspec/changes/"
    edited = []
    for row in raw.rstrip(b"\0").split(b"\0"):
        path = row[3:]
        if path.rsplit(b"/", 1)[-1] in {b".mspx.lock", b".mspx-sync.lock"}:
            continue
        if row.startswith(b"?? ") and path.startswith(changes):
            package_path = path[len(changes):].removeprefix(b"archive/")
            if package_path.partition(b"/")[2].startswith(b".work/"):
                continue
        edited.append(os.fsdecode(path))
    return edited


def require_clean(root, *paths):
    edited = dirty(root, *paths)
    require(not edited, f"Commit or resolve changes before continuing: {', '.join(edited)}")


def require_tracked(root, *paths):
    result = git(root, "ls-files", "--error-unmatch", "--", *paths, allow_failure=True)
    require(result.returncode == 0, "Commit release metadata and package evidence: " + ", ".join(map(str, paths)))


def check_rollover(root, data):
    """Prove that every inherited package was archived before any new feature starts."""
    required = set(data["inherited"])
    if not required:
        return
    work = kernel()
    archive = work.child(root, "openspec", "changes", "archive")
    archiver = archive_module()
    found = set()
    suffixes = required | {name + "--" + data["previous_release"] for name in required}
    for path in archive.iterdir() if archive.is_dir() else ():
        if (not path.is_dir() or path.name[11:] not in suffixes or
                not re.match(r"\d{4}-\d{2}-\d{2}-", path.name)):
            continue
        receipt = work.child(work.plain(path), ".mspx-archive.json")
        if not receipt.is_file():
            continue
        info = json.loads(receipt.read_bytes())
        if (info.get("previous_release"), info.get("release"), info.get("base_commit")) != (
                data["previous_release"], data["release"], data.get("archive_base", data["base_commit"])):
            continue
        name = info["name"]
        require(name in required and name not in found, "Unexpected or duplicate inherited archive")
        archiver.read_receipt(path, name)
        require(info["archive"] == path.name and info["after"] == work.file_hash(work.child(path, "change.md")),
                f"Archive rollover incomplete for {name}; repeat /mspx-release start")
        found.add(name)
    require(found == required,
            f"Complete archive rollover before opening features: {sorted(required - found)}")


def signatures(root, items, previous=None):
    work = kernel()
    result = {}
    for name in items:
        change = work.child(root, "openspec", "changes", name)
        raw = work.optional(work.child(change, "change.md")).decode("utf-8-sig")
        # Workflow updates status in the heading and, for imported changes, the frontmatter.
        frontmatter = re.match(r"^(---\r?\n)(.*?)(\r?\n---(?:\r?\n|$))", raw, re.S)
        if frontmatter:
            raw = (raw[:frontmatter.start(2)] + re.sub(r"(?m)^status:.*$", "", frontmatter[2])
                   + raw[frontmatter.end(2):])
        canonical = re.sub(r"(?m)^>[ \t]*\*\*Статус\*\*:[^\n]*$", "", raw, count=1)
        inputs = {p: work.digest(work.optional(work.child(change, p)))
                  for p in (".openspec.yaml", "proposal.md", "design.md", "import-map.json",
                            "source-inventory.json", "import-review.md")}
        journal = json.loads(work.optional(work.child(change, ".mspx-state.json")) or b"{}")
        if journal.get("review_format") == work.PLAN_FORMAT:
            inputs["test-plan.md"] = work.digest(work.optional(work.child(change, "test-plan.md")))
        staged = [(p.relative_to(change).as_posix(), work.file_hash(p)) for p in work.files(work.child(change, "new"))]
        task_plan, _ = work.tasks_info(work.child(change, "tasks.md"))
        if previous and name in previous:
            task_plan = work.published_task_hash(root, change, journal, task_plan,
                lambda value: work.key(canonical, inputs, staged, value) == previous[name])
        result[name] = work.key(canonical, inputs, staged, task_plan)
    return result


def baseline_intact(root, data):
    return git(root, "diff", "--quiet", data["base_commit"], "HEAD", "--", "openspec/specs",
               allow_failure=True).returncode == 0


def context(root, name, meta, *, inspect_plan=True):
    root = Path(root).resolve(strict=True)
    current = branch_name(root)
    data = registry(root)
    owner = meta.get("mspx_release")
    ctx = {"branch": current, "release": None, "owner": owner, "feature_branch": None,
           "role": "other", "order": [], "plan_ready": False, "reason": "Start a release with /mspx-release",
           "base_commit": None, "previous_release": None}
    if not data:
        return ctx
    release = data["release"]
    feature = f"feature/{release}/{name}"
    ctx.update(release=release, feature_branch=feature, base_commit=data["base_commit"],
               previous_release=data.get("previous_release"))
    if current == data["branch"] and owner and owner == data.get("previous_release") and name in data["inherited"]:
        ctx.update(role="rollover", order=data["inherited"], reason="Archive inherited package in successor")
    elif current == feature and (not meta or (owner == release and meta.get("mspx_feature_branch") == feature)):
        if not meta:
            require_clean(root, REGISTRY)
            require_tracked(root, REGISTRY)
            require(not wrong_owners(changes(root), data), "Complete archive rollover before starting features")
            check_rollover(root, data)
        ctx.update(role="feature", reason="Prepare the change and open a PR into " + data["branch"])
    elif current == data["branch"] and owner == release and meta.get("mspx_feature_branch") == feature:
        plan = data.get("plan")
        ctx.update(role="release", reason="Prepare the release sync plan")
        if plan and inspect_plan:
            members = changes(root)
            ctx["order"] = plan["order"]
            if set(plan["order"]) != set(members) or wrong_owners(members, data):
                ctx["reason"] = "The set of integrated packages changed; update the release plan"
            elif dirty(root, REGISTRY) or git(root, "ls-files", "--error-unmatch", "--", REGISTRY,
                                              allow_failure=True).returncode:
                ctx["reason"] = "Commit the release plan before sync"
            elif plan.get("inputs") != signatures(root, members, plan.get("inputs")):
                ctx["reason"] = "An integrated package changed; review it and update the release plan"
            else:
                first = kernel().child(root, "openspec", "changes", plan["order"][0], ".mspx-state.json")
                published = "sync" in json.loads(kernel().optional(first) or b"{}")
                if published or baseline_intact(root, data):
                    ctx.update(plan_ready=True, reason="")
                else:
                    ctx["reason"] = "Restore the normative release baseline before the first sync"
    else:
        ctx["reason"] = (branch_mismatch(current, data) or
                         f"Use {feature} to plan this feature or {data['branch']} to integrate it")
    return ctx


def archive_module():
    path = BRANCH_DIR.parents[1] / "archive/scripts/archive_change.py"
    spec = spec_from_file_location("mspx_release_archiver", path)
    archiver = module_from_spec(spec)
    spec.loader.exec_module(archiver)
    return archiver


def start(root, release, source=None, branch=None):
    validate_id(release)
    options = release_branches(release)
    require(branch is None or branch in options, f"--branch must be {options[0]} or {options[1]}")
    work = kernel()
    changes_dir = work.project_directory(root, "changes")
    current = branch_name(root)
    require(current, "Switch to the source branch before starting a release")
    data = registry(root)
    compatibility = work.compatibility.preflight(work, root)
    git_dir = Path(os.fsdecode(git(root, "rev-parse", "--absolute-git-dir").stdout).strip())
    intent = work.child(git_dir, "mspx-start-pending.json")
    if intent.exists():
        pending = json.loads(intent.read_bytes())
        dest = pending["data"]["branch"]
        require(pending["root"] == str(root) and pending["data"]["release"] == release and
                dest in options and (branch is None or branch == dest),
                "Finish the pending release start before starting another")
        sha = git(root, "rev-parse", "HEAD").stdout.decode().strip()
        require(current in (pending["source"], dest) and sha == pending["data"]["base_commit"],
                "Restore the branch and revision of the interrupted release start")
        if current != dest:
            git(root, "switch", "-c", dest)
        data = pending["data"]
        work.write_json(work.child(root, "openspec", ".mspx-release.json"), data)
        intent.unlink()
        current = dest
    if data and data["release"] == release:
        require_current(data)
        dest = data["branch"]
        require(current == dest and (branch is None or branch == dest),
                branch_mismatch(current, data) or f"Resume this release on its registered branch {dest}")
        previous = data["inherited"]
    else:
        if source is not None:
            require(source == current, "--from must name the checked-out source branch")
        require_clean(root, "openspec")
        head = git(root, "rev-parse", "--verify", "HEAD").stdout.decode().strip()
        members = changes(root)
        refs = release_refs(root)
        previous = []
        if data:
            require(current == data["branch"], branch_mismatch(current, data) or
                    "Start the successor from the preserved previous release branch")
            dest = branch or data["branch"].removesuffix(data["release"]) + release
            require_tracked(root, REGISTRY)
            check_rollover(root, data)
            require(not wrong_owners(members, data), "Previous branch contains foreign or unowned v4 packages")
            plan = data.get("plan") or {}
            previous = plan.get("order", [])
            require(set(previous) == set(members), "Previous release contains packages outside its plan")
            for name in previous:
                package = work.Workflow(root, name)
                require(package.ready_for_rollover(),
                        f"Complete verification/certification of {name} before rollover; inspect /mspx-status {name}")
                folder = f"openspec/changes/{name}/"
                if b"OE-RUN-SHA256:" in work.optional(work.child(package.change, work.REPORT["verify"])):
                    require_tracked(root, folder + "oe-runs.json")
                if package.uses_test_plan:
                    require_tracked(root, folder + "test-plan.md")
                require_tracked(root, *(folder + doc for doc in (
                    ".mspx-state.json", ".openspec.yaml", "change.md", "apply-transaction.json",
                    "apply-report.md", "implementation-verification.md", "certification-report.md")))
        else:
            require(not members, "Resolve pre-release v4 packages before selecting an initial release")
            ref = registered_ref(root, refs)
            require(ref is None, f"An existing release is registered at {ref}. "
                    "Switch to it to start its successor")
            dest = branch or first_release_branch(release, current, refs)
        occupied = sorted(ref for ref, name in refs.items() if name in options)
        require(current == dest or not occupied, f"Release branch already exists: {', '.join(occupied)}. "
                "For a first release, check out the intended branch before starting it.")
        data = dict(version=1, extension=5, release=release, branch=dest, previous_release=data["release"] if data else None,
                    base_commit=head, inherited=previous, plan=None)
        work.write_json(intent, dict(root=str(root), source=current, data=data))
        if current != dest:
            try:
                git(root, "switch", "-c", dest)
            except ValueError:
                if branch_name(root) == current:
                    intent.unlink()
                raise
        work.write_json(work.child(root, "openspec", ".mspx-release.json"), data)
        intent.unlink()
    archived = []
    if previous:
        archiver = archive_module()
        for name in previous:
            meta = changes(root).get(name)
            # On a repeated start a new release may already have reused the old name.
            if meta and meta.get("mspx_release") == release:
                continue
            archived.append(archiver.archive_change(root, name)["archive"])
        check_rollover(root, data)
    changes_dir.mkdir(exist_ok=True)
    work.child(root, "openspec", "specs").mkdir(exist_ok=True)
    return dict(release=release, branch=dest, base_commit=data["base_commit"], archived=archived,
                compatibility=compatibility)


def feature(root, name):
    work = kernel()
    flow = work.Workflow(root, name)
    data = registry(root)
    require(data, "Start a release first")
    require_current(data)
    if data.get("previous_release"):
        from factory_upgrade import require_migrated
        require_migrated(root)
    dest = f"feature/{data['release']}/{name}"
    current = branch_name(root)
    if current != dest:
        require(current == data["branch"], "Create the feature from its release branch")
        require_clean(root, "openspec")
        require_tracked(root, REGISTRY)
        check_rollover(root, data)
        require(not wrong_owners(changes(root), data), "Complete archive rollover before starting features")
        require(not flow.change.exists(), f"An active change already has the name {name}")
        git(root, "switch", "-c", dest)
    return {"branch": dest, "pr_base": data["branch"], "change": name, "next": "/mspx-new " + name}


def package_targets(root, name):
    work = kernel()
    flow = work.Workflow(root, name)
    flow.change_text = work.child(flow.change, "change.md").read_text(encoding="utf-8-sig")
    declared = set(flow.operations())
    require(declared, f"No declared targets for {name}")
    # possible_targets also includes shared bookkeeping files. Only explicit
    # business targets and their sidecars require an integration decision.
    return declared | (flow.possible_targets(declared) - {"00-masterspec-index.md"})


def plan_release(root, order, dependencies, resolutions):
    work = kernel()
    data = registry(root)
    require(data, "Build the sync plan on the release branch")
    require_current(data)
    current = branch_name(root)
    require(current == data["branch"], branch_mismatch(current, data) or
            f"Build the sync plan on the release branch {data['branch']} (current: {current})")
    items = changes(root)
    require(not wrong_owners(items, data), "Archive inherited packages and reconcile foreign owners before planning")
    require(order and len(order) == len(set(order)) and set(order) == set(items),
            f"The order must list every integrated package exactly once: {sorted(items)}")
    require_clean(root, "openspec/specs", "openspec/changes")
    require_tracked(root, REGISTRY)
    check_rollover(root, data)
    applied = []
    last_published = None
    targets = defaultdict(list)
    previous = data.get("plan") or {}
    for name in order:
        flow = work.Workflow(root, name)
        flow.load()
        flow.inputs(strict=False)
        require(not flow.dependency_blockers, "Resolve incompatible inputs: " + "; ".join(flow.dependency_blockers))
        require("sync_ticket" not in flow.state, f"Finish or recover the open transaction in {name}")
        if "sync" in flow.state:
            selected = previous.get("targets", {}).get(name)
            require(selected is not None, f"Missing prior plan for published {name}")
            receipt = flow.state["sync"]
            require(isinstance(receipt, dict) and flow.sync_intact(), f"Published package or sync evidence changed: {name}")
            require(flow.committed_receipt(name, receipt), f"Commit the sync receipt for {name}")
            applied.append(name)
            last_published = flow
        else:
            checks = flow.checks()
            require(checks["test_plan"] in ("pass", "legacy") and
                    checks["approval"] == "pass" and checks["tasks"] == "pass" and
                    (flow.route != "implementation" or checks["design"] == "pass"),
                    f"Complete proposal, test-plan, review, approval and planning for {name} before integrating it")
            folder = f"openspec/changes/{name}/"
            documents = [".openspec.yaml", ".mspx-state.json", "change.md", "proposal.md", "verify-report.md", "tasks.md"]
            if flow.uses_test_plan:
                documents.append("test-plan.md")
            if flow.route == "implementation":
                documents.append("design.md")
                if "red-tests" in flow.state:
                    flow.require_committed_red()
            require_tracked(root, *(folder + doc for doc in documents),
                            *(p.relative_to(root).as_posix() for p in work.files(work.child(flow.change, "new"))))
            selected = package_targets(root, name)
        for path in sorted(selected):
            targets[path].append(name)
    require(order[:len(applied)] == applied == previous.get("order", [])[:len(applied)],
            "Published packages must remain at the beginning in their original order")
    if last_published:
        # Reconcile the entire receipt chain, including overlaps, without a live code checkout.
        _, _, issue = last_published.release_progress()
        require(not issue, issue)
    else:
        require(baseline_intact(root, data),
                "Feature PRs must preserve openspec/specs until sync; restore the release baseline")
    inputs = signatures(root, items, previous.get("inputs"))
    for name in applied:
        require(inputs[name] == previous["inputs"][name], f"Published package changed: {name}")
    edges = []
    for edge in dependencies:
        child, sep, parent = edge.partition(":")
        require(sep and child in items and parent in items and order.index(parent) < order.index(child),
                f"Dependency {edge} conflicts with the requested sync order")
        if [child, parent] not in edges:
            edges.append([child, parent])
    overlaps = {path: names for path, names in targets.items() if len(names) > 1}
    decisions = {}
    for item in resolutions:
        path, sep, decision = item.partition("=")
        require(sep and path in overlaps and decision.strip() and path not in decisions,
                f"Expected one resolution per overlapping target: {item}")
        decisions[path] = decision.strip()
    require(set(decisions) == set(overlaps),
            f"Record conflict decisions with --resolve PATH=DECISION: {overlaps}")
    record = dict(order=order, dependencies=sorted(edges), overlaps=overlaps, resolutions=decisions,
                  targets={name: sorted(path for path, names in targets.items() if name in names) for name in order},
                  inputs=inputs)
    if record != previous:
        data["plan"] = record
        work.write_json(work.child(root, "openspec", ".mspx-release.json"), data)
    return dict(branch=data["branch"], **record)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    start_cmd = commands.add_parser("start")
    start_cmd.add_argument("release")
    start_cmd.add_argument("--from", dest="source")
    start_cmd.add_argument("--branch", help="release/<id> or release-<id> for this release")
    commands.add_parser("feature").add_argument("name")
    p = commands.add_parser("plan")
    p.add_argument("--order", nargs="+", required=True)
    p.add_argument("--depends", action="append", default=[])
    p.add_argument("--resolve", action="append", default=[])
    commands.add_parser("status")
    commands.add_parser("stamp")
    for mode in ("drop-codemap", "alg-review"):
        upgrade = commands.add_parser(mode)
        upgrade.add_argument("--decisions", type=Path, help="reviewed JSON owner decisions")
        upgrade.add_argument("--apply", metavar="FINGERPRINT", help="commit only the approved migration in the new release")
    commands.add_parser("preflight")
    migrate_cmd = commands.add_parser("migrate-sidecar")
    migrate_cmd.add_argument("companion", help="path relative to openspec/specs")
    migrate_cmd.add_argument("--apply", metavar="FINGERPRINT", help="apply the exact inspected preview")
    cases = commands.add_parser("migrate-cases")
    cases.add_argument("--case", dest="cases", action="append", default=[], help="case slug, repeatable")
    cases.add_argument("--decisions", type=Path, help="reviewed case classifications and step mappings")
    cases.add_argument("--format", choices=("json", "change"), default="json",
                       help="change prints a §4 draft for the registered release, without direct writes")
    cases.add_argument("--apply", metavar="FINGERPRINT", help="apply the exact preview before release start")
    args = parser.parse_args(argv)
    try:
        root = kernel().scope.safe_path(args.root) if args.command == "migrate-cases" else args.root.resolve(strict=True)
        if args.command in ("drop-codemap", "alg-review", "stamp"):
            work = kernel()
            import factory_upgrade
            decisions = json.loads(args.decisions.read_bytes()) if getattr(args, "decisions", None) else {}
            require(isinstance(decisions, dict), "Expected a JSON object with migration decisions")
            if args.command != "stamp" and args.apply is None:
                result = factory_upgrade.migrate(root, args.command, decisions)
            else:
                git_dir = Path(os.fsdecode(git(root, "rev-parse", "--absolute-git-dir").stdout).strip())
                with work.exclusive(git_dir, "mspx-release.lock"):
                    result = (factory_upgrade.stamp(root) if args.command == "stamp" else
                              factory_upgrade.migrate(root, args.command, decisions, args.apply))
        elif args.command == "migrate-cases":
            work = kernel()
            from case_migration import MigrationError, change_section, migrate_cases
            require(not (args.apply is not None and args.format == "change"), "--format change is preview only")
            if args.apply is None:
                result = migrate_cases(work, root, args.cases, args.decisions)
                if args.format == "change":
                    print(change_section(result))
                    return 0
            else:
                git_dir = Path(os.fsdecode(git(root, "rev-parse", "--absolute-git-dir").stdout).strip())
                try:
                    with work.exclusive(git_dir, "mspx-release.lock"):
                        result = migrate_cases(work, root, args.cases, args.decisions, args.apply)
                except MigrationError as exc:
                    print(json.dumps(exc.report, ensure_ascii=True), file=sys.stderr)
                    return 1
        elif args.command == "preflight":
            result = kernel().compatibility.preflight(kernel(), root)
        elif args.command == "migrate-sidecar" and args.apply is None:
            result = kernel().compatibility.migrate_sidecar(kernel(), root, args.companion)
        elif args.command == "status":
            data = registry(root)
            result = dict(branch=branch_name(root), registry=data, active=changes(root))
        else:
            git_dir = Path(os.fsdecode(git(root, "rev-parse", "--absolute-git-dir").stdout).strip())
            with kernel().exclusive(git_dir, "mspx-release.lock"):
                if args.command == "migrate-sidecar":
                    result = kernel().compatibility.migrate_sidecar(kernel(), root, args.companion, args.apply)
                elif args.command == "start":
                    result = start(root, args.release, args.source, args.branch)
                elif args.command == "feature":
                    result = feature(root, args.name)
                else:
                    with kernel().exclusive(kernel().child(root, "openspec", "changes"), ".mspx-sync.lock"):
                        result = plan_release(root, args.order, args.depends, args.resolve)
        print(json.dumps(result, ensure_ascii=True, indent=2))
    except (ValueError, OSError, KeyError, TypeError, yaml.YAMLError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=True), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
