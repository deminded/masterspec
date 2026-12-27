"""Git-side accounting for work that has not yet been reconciled with a specification.

An integration is the diff against the first parent (including conflict resolutions).
The only cursor that can advance is a committed full certificate. The report in
.work is a disposable view, never an input to a gate or to the next scan.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from fnmatch import fnmatchcase
import json
from pathlib import Path
import re
import sys

import case_yaml
import change_test_plan
import red_tests


CONFIG = ".mspx-drift.yaml"
SHA = re.compile(r"[a-f0-9]{40}(?:[a-f0-9]{24})?")
NAME = re.compile(r"[a-z][a-z0-9_-]*")
BEHAVIOR = ("scn-", "rules-", "tc-acc-", "tc-int-", "tc-flt-")
MODES = ("off", "warn", "block")


def kernel():
    # workflow.py imports this module both as a CLI and via importlib.
    import workflow
    return workflow


def require(condition, message):
    if not condition:
        raise ValueError(message)


def git(path, *args):
    return kernel().git_output(path, *args).decode("utf-8", "surrogateescape")


def settings(root):
    path = kernel().child(root, "openspec", CONFIG)
    if not path.exists():
        return {}
    cfg = case_yaml.mapping(path.read_text(encoding="utf-8-sig"), contract=True)
    require(cfg.get("ci", "off") in MODES, f"{CONFIG}: expected ci off, warn or block")
    roots = cfg.get("roots")
    require(isinstance(roots, dict) and roots, f"{CONFIG}: expected roots")
    locations = set()
    for repo, item in roots.items():
        require(NAME.fullmatch(repo) and isinstance(item, dict), f"Invalid drift root: {repo}")
        for key in ("path", "branch"):
            require(isinstance(item.get(key), str) and item[key].strip(), f"{repo}: missing {key}")
        location = (root / item["path"]).resolve()
        require(location not in locations, f"{repo}: duplicate checkout")
        locations.add(location)
        require(item.get("kind", "code") in ("code", "ddl"), f"{repo}: invalid kind")
        if item.get("start"):
            require(SHA.fullmatch(item.get("start", "")), f"{repo}: expected a full start SHA. Run drift baseline")
        areas = item.get("areas", {})
        require(isinstance(areas, dict) and all(NAME.fullmatch(k) for k in areas), f"{repo}: invalid areas")
        for patterns in (item.get("include"), *areas.values()):
            require(isinstance(patterns, list) and patterns and all(isinstance(s, str) and s.strip() for s in patterns),
                    f"{repo}: include and area selectors must be nonempty lists of globs")
        omit = item.get("exclude", [])
        require(isinstance(omit, list) and all(isinstance(s, str) and s.strip() for s in omit),
                f"{repo}: exclude must be a list of globs")
    return cfg


def resolve(path, ref):
    return git(path, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip()


def checkout(root, item):
    repo = (root / item["path"]).resolve()
    kernel().git_root(repo)
    branch = item["branch"]
    if branch == "@release":
        branch = (kernel().release.registry(root) or {}).get("branch")
        require(branch, "Missing current release for @release")
    ref = branch if branch.startswith(("refs/heads/", "refs/remotes/")) else "refs/heads/" + branch
    git(repo, "check-ref-format", ref)
    return repo, resolve(repo, ref)


def baseline(root, cfg):
    """Pin initial revisions once, without rewriting the owner's YAML."""
    path = kernel().child(root, "openspec", CONFIG)
    target = kernel().child(path.parent, ".mspx-baseline.json")
    current = red_tests.read_json(target) if target.exists() else {}
    edits = dict(current)
    for repo, item in cfg["roots"].items():
        if not item.get("start") and repo not in edits:
            _, edits[repo] = checkout(root, item)
    if current != edits:
        kernel().write_json(target, edits)
    return {repo: item.get("start") or edits[repo] for repo, item in cfg["roots"].items()}


def load(root):
    cfg = settings(root)
    if cfg:
        path = kernel().child(root, "openspec", ".mspx-baseline.json")
        fixed = red_tests.read_json(path) if path.exists() else {}
        for repo, item in cfg["roots"].items():
            if not item.get("start"):
                item["start"] = fixed.get(repo, "")
            require(SHA.fullmatch(item["start"]), f"{repo}: missing start SHA. Run drift baseline")
    return cfg


def cache_file(root):
    return kernel().child(root, ".work", "drift.json")


def cached(root):
    """No Git, source tree traversal or dependency on available code checkouts."""
    if not kernel().child(root, "openspec", CONFIG).exists():
        return {"status": "not-configured"}
    path = cache_file(root)
    if not path.exists():
        return {"status": "not-scanned"}
    try:
        report = red_tests.read_json(path)
        report["status"] = "cached"
        return report
    except (ValueError, OSError):
        return {"status": "invalid-cache"}


def latest(root):
    """Find per-repository checkpoints in committed packages, including the archive."""
    points = {}
    paths = git(root, "ls-tree", "-r", "--name-only", "-z", "HEAD", "--", "openspec/changes")
    for path in paths.split("\0"):
        if not re.fullmatch(r"openspec/changes/(?:archive/)?[^/]+/\.mspx-state\.json", path):
            continue
        cert = json.loads(git(root, "cat-file", "blob", f"HEAD:./{path}")).get("certify") or {}
        if cert.get("verdict") != "pass" or not cert.get("drift"):
            continue
        at = kernel().trail_time(cert["at"])
        for repo, point in cert["drift"]["roots"].items():
            require(any(row["commit"] == point["head"] and row["root"] == point["path"]
                        for row in cert["code_revisions"]), f"Invalid drift checkpoint: {repo} in {path}")
            if repo not in points or points[repo][0] < at:
                points[repo] = at, point
    return {key: value for key, (_, value) in points.items()}


def commits(repo, start, end):
    """The chosen cursor must itself belong to the integration history."""
    start, end = resolve(repo, start), resolve(repo, end)
    if start == end:
        return []
    revisions = git(repo, "rev-list", "--first-parent", "--reverse", f"{start}..{end}").splitlines()
    require(revisions and resolve(repo, revisions[0] + "^1") == start,
            f"Missing first-parent baseline {start} for {end}. Fetch full history or reconcile the branch")
    return revisions


def changed(repo, old, new):
    # Disabling rename detection checks both the old and new names against the filters.
    raw = git(repo, "diff", "--no-renames", "--name-only", "-z", old, new, "--")
    return raw.split("\0")[:-1]


def matches(path, patterns):
    return any(fnmatchcase(path, glob) for glob in patterns)


def working_files(root, repo, item, files):
    ignored = () if not root.is_relative_to(repo) else tuple(
        (root.relative_to(repo) / name).as_posix() + "/" for name in ("openspec", ".work"))
    return [p for p in files if not p.startswith(ignored) and matches(p, item["include"])
            and not matches(p, item.get("exclude", []))]


def areas(item, files):
    touched = set()
    for file in files:
        found = {name for name, patterns in item.get("areas", {}).items() if matches(file, patterns)}
        touched.update(found or {"?"})
    return sorted(touched)


def meaningful(text):
    return isinstance(text, str) and text.strip().lower() not in ("", "-", "—", "n/a", "none", "todo", "tbd")


def declaration(message):
    """A malformed or ambiguous declaration never settles a commit."""
    rows = re.findall(r"^Spec-Impact:[ \t]*(.*)$", message, re.I | re.M)
    if len(rows) != 1:
        return {}
    match = re.fullmatch(r"(none|deferred)(?:\s*[:—–-]\s*|\s+)(.+)", rows[0].strip(), re.I)
    if not match:
        return {}
    kind, reason = match[1].lower(), match[2].strip()
    if kind == "none":
        return {"decision": kind, "reason": reason} if meaningful(reason) else {}
    parsed = re.fullmatch(r"(.+?)\s*[,;]\s*(?:due=)?(\d{4}-\d\d-\d\d)", reason)
    if not parsed or not meaningful(parsed[1]):
        return {}
    try:
        date.fromisoformat(parsed[2])
    except ValueError:
        return {}
    return {"decision": kind, "reason": parsed[1], "due": parsed[2]}


def validate_decision(data):
    kind = data.get("decision")
    require(kind in ("none", "deferred", "defect", "intended"), "Invalid decision")
    require(data.keys() <= {"repo", "sha", "decision", "areas", "reason", "due", "issue", "change", "release"},
            "Invalid decision fields")
    if kind in ("none", "deferred"):
        require(meaningful(data.get("reason")), "Spec-Impact needs a reason")
    if kind == "deferred":
        due = data.get("due", "")
        require(re.fullmatch(r"\d{4}-\d\d-\d\d", due), "Deferred work needs a deadline YYYY-MM-DD")
        date.fromisoformat(due)
    if kind == "defect":
        require(re.fullmatch(r"(?:[A-Za-z][\w-]*-[0-9]+|#[0-9]+|https?://\S+)", data.get("issue", "")),
                "Record a defect ID or URL")
    if kind == "intended":
        require(meaningful(data.get("release")) and meaningful(data.get("change")), "Name the intended change")
    if "areas" in data:
        require(isinstance(data["areas"], list) and data["areas"] and all(NAME.fullmatch(a) for a in data["areas"]),
                "Invalid area classification")


def decision_path(root, name, sha):
    require(NAME.fullmatch(name) and SHA.fullmatch(sha), "Expected root name and full SHA")
    return kernel().child(root, "openspec", "drift", name, sha + ".json")


def decide(root, cfg, args):
    item = cfg["roots"][args.repo]
    path = decision_path(root, args.repo, args.sha)
    repo, head = checkout(root, item)
    require(args.sha in commits(repo, item["start"], head), f"{args.sha}: outside integration history")
    files = changed(repo, args.sha + "^1", args.sha)
    pending = latest(root).get(args.repo, {}).get("open", [])
    require(working_files(root, repo, item, files) or args.sha in pending, "No working code at that revision")
    data = {"repo": args.repo, "sha": args.sha, "decision": args.decision}
    for key in ("reason", "due", "issue", "change", "areas"):
        if value := getattr(args, key):
            data[key] = value
    if args.change:
        data["release"] = kernel().Workflow(root, args.change).read_meta().get("mspx_release")
    validate_decision(data)
    if args.areas:
        require(set(args.areas) <= set(item.get("areas", {})), "Unknown area")
    path.parent.mkdir(parents=True, exist_ok=True)
    kernel().write_json(path, data)
    return dict(data, commit=path.relative_to(root).as_posix())


def recover(root, cfg, args):
    item = cfg["roots"][args.repo]
    repo, head = checkout(root, item)
    bounds = args.range.split("..")
    require(len(bounds) == 2 and all(bounds), "Expected --range FROM..TO")
    start, end = (resolve(repo, ref) for ref in bounds)
    commits(repo, end, head)
    path = kernel().child(root, ".work", "recover", f"{args.repo}-{start}-{end}.json")
    draft = []
    for sha in commits(repo, start, end):
        files = working_files(root, repo, item, changed(repo, sha + "^1", sha))
        if files:
            draft.append(dict(sha=sha, subject=git(repo, "log", "-1", "--format=%s", sha).strip(), files=files,
                              areas=areas(item, files), observed="", expected="", proposed_change="", cases=[],
                              decision=None, issue=None))
    path.parent.mkdir(parents=True, exist_ok=True)
    # A second recovery must never overwrite a person's classification.
    if not path.exists():
        with path.open("x", encoding="utf-8") as file:
            json.dump(dict(repo=args.repo, start=start, end=end, changes=draft), file, ensure_ascii=False, indent=2)
    return dict(draft=path.relative_to(root).as_posix(), count=len(draft), settles_debt=False)


def linked(before, after, checks):
    """Match actual changes to the structured basis or case cells, never to prose."""
    changed_slugs = {Path(p).stem for p in before.keys() | after.keys()
                     if p.endswith(".md") and Path(p).name.startswith(BEHAVIOR) and before.get(p) != after.get(p)}
    references = {re.split("[#/]", ref)[0] for check in checks.values() for ref in (*check.basis, *check.steps)}
    return sorted(changed_slugs & references)


def packages(root):
    """Only accepted, published revisions settle a declared package or recovery."""
    work = kernel()
    result = {}
    registry = work.release.registry(root)
    if not registry:
        return result
    for name, meta in work.release.changes(root).items():
        if meta.get("mspx_release") != registry["release"]:
            continue
        key = f"{registry['release']}/{name}"
        flow = work.Workflow(root, name)
        selected = meta.get("mspx_areas", ["*"])
        require(isinstance(selected, list) and selected and all(a == "*" or NAME.fullmatch(a) for a in selected),
                f"{key}: invalid mspx_areas")
        bindings = meta.get("mspx_commits", {})
        require(isinstance(bindings, dict) and all(
            isinstance(values, list) and values and all(isinstance(v, str) and SHA.fullmatch(v) for v in values)
            for values in bindings.values()), f"{key}: mspx_commits expects lists of full SHAs")
        package = result[key] = dict(meta=meta, areas=selected, accepted=False)
        state = json.loads(work.optional(flow.state_file) or b"{}")
        receipt = state.get("sync")
        if not receipt or receipt.get("verdict") != "pass" or receipt.get("checks", {}).get("approval") != "pass":
            continue
        if not state.get("approve", {}).get("basis") or not flow.committed_receipt(name, receipt):
            continue
        flow.load()
        flow.inputs()
        receipts, complete, issue = flow.release_progress()
        if not complete or issue or not flow.branch["plan_ready"] or not flow.sync_intact():
            continue
        checks = flow.check_published_plan(receipts)
        before, after = flow.publication_delta(receipts)
        matched = linked(before, after, checks)
        if matched:
            package.update(accepted=True, links=matched)
    return result


def association(root, repo, name, sha, diff, message, members):
    """Carry the integration SHA, including a squash whose original commits disappeared."""
    names = {key for key, package in members.items()
             if sha in package["meta"].get("mspx_commits", {}).get(name, [])}
    names.update(re.findall(r"^Spec-Package:[ \t]*([a-z0-9._-]+/[a-z][a-z0-9-]*)[ \t]*$", message, re.M))
    if root.is_relative_to(repo):
        prefix = (root.relative_to(repo) / "openspec/changes").as_posix()
        for filename in diff:
            match = re.fullmatch(re.escape(prefix) + r"/([a-z][a-z0-9-]*)/\.openspec\.yaml", filename)
            if match and f"{prefix}/{match[1]}/change.md" in diff and f"{prefix}/{match[1]}/test-plan.md" in diff:
                # A subsequent change of metadata alone cannot claim another integration.
                added = git(repo, "diff", "--diff-filter=A", "--no-renames", "--name-only",
                            sha + "^1", sha, "--", filename)
                if added:
                    meta = case_yaml.mapping(git(repo, "cat-file", "blob", f"{sha}:{filename}"))
                    key = f"{meta.get('mspx_release')}/{match[1]}"
                    if meta.get("mspx_feature_branch") == "feature/" + key:
                        names.add(key)
    require(len(names) <= 1, f"{name} {sha}: ambiguous package link {sorted(names)}")
    return next(iter(names), None)


def inspect_commit(root, repo, name, item, sha, members, *, carried=False):
    diff = changed(repo, sha + "^1", sha)
    files = working_files(root, repo, item, diff)
    if not files and not carried:
        return None
    message = git(repo, "log", "-1", "--format=%B", sha)
    # A new exclude pattern must never erase outstanding debt.
    record = dict(repo=name, sha=sha, areas=areas(item, files) or ["?"], decision="unclaimed", open=True)
    choice = decision_path(root, name, sha)
    decision = declaration(message)
    if choice.exists():
        relative = choice.relative_to(root).as_posix()
        if git(root, "ls-tree", "-z", "HEAD", "--", relative) and not git(root, "diff", "--name-only", "HEAD", "--", relative):
            decision = red_tests.read_json(choice)
            require((decision.get("repo"), decision.get("sha")) == (name, sha), f"Invalid decision: {relative}")
            validate_decision(decision)
            require(set(decision.get("areas", [])) <= item.get("areas", {}).keys(), f"Unknown area: {relative}")
        else:
            record["warning"] = f"Commit {relative} before it can settle debt"
    record.update(decision)
    kind = record["decision"]
    if kind == "deferred":
        record["overdue"] = date.fromisoformat(record["due"]) < date.today()
    elif kind in ("none", "defect"):
        record["open"] = False
    else:
        key = (f"{record['release']}/{record['change']}" if kind == "intended" else
               association(root, repo, name, sha, diff, message, members))
        if key:
            package = members.get(key, {})
            record.update(package=key, decision="intended", open=not package.get("accepted", False))
            if not record["open"]:
                record["links"] = package["links"]
    return record


def scan(root, cfg, members):
    previous = latest(root)
    report = dict(status="scanned", at=datetime.now(timezone.utc).isoformat(),
                  roots={}, debt=[], unassigned=[], closed=[], unchecked=[])
    for name, item in cfg["roots"].items():
        checkpoint = previous.get(name, {})
        start = checkpoint.get("head", item["start"])
        try:
            repo, head = checkout(root, item)
            pending = checkpoint.get("open", [])
            revisions = pending + commits(repo, start, head)
            rows = [inspect_commit(root, repo, name, item, sha, members, carried=sha in pending) for sha in revisions]
            report["roots"][name] = dict(start=start, head=head)
        except (ValueError, OSError) as exc:
            report["unchecked"].append(dict(repo=name, start=start, error=str(exc), pending=checkpoint.get("open", [])))
            continue
        for row in rows:
            if row:
                group = "closed" if not row["open"] else "unassigned" if "?" in row["areas"] else "debt"
                report[group].append(row)
    path = cache_file(root)
    path.parent.mkdir(exist_ok=True)
    kernel().write_json(path, report)
    return report


def check(flow, revisions=None):
    """Inspect all members as one release. Scope restricts blocking, never discovery."""
    root = flow.root
    cfg = load(root)
    if not cfg:
        return None
    members = packages(root)
    report = scan(root, cfg, members)
    fields = {a for package in members.values() for a in package["areas"]} or {"*"}
    available = {a for item in cfg["roots"].values() for a in item.get("areas", {})}
    errors = []
    if kernel().release.dirty(root, "openspec/" + CONFIG, "openspec/.mspx-baseline.json", "openspec/drift"):
        errors.append("Commit drift settings, baseline and decisions before certification")
    if unknown := fields - available - {"*"}:
        errors.append(f"Unconfigured mspx_areas: {sorted(unknown)}")
    for row in report["debt"] + report["unassigned"]:
        if ("*" in fields or "?" in row["areas"] or fields.intersection(row["areas"])
                or row.get("package") in members):
            errors.append(f"{row['repo']} {row['sha']}: {row['decision']}, areas {row['areas']}")
    by_path = {(root / code).resolve(): code for code in flow.code_roots}
    verified = {row["root"]: row["commit"] for row in revisions or []}
    meta = flow.read_meta()
    pins = meta.get("mspx_ddl", {})
    require(isinstance(pins, dict), "Expected mspx_ddl mapping")
    selected = set()
    owner = f"{meta.get('mspx_release')}/{flow.name}"
    for repo, item in cfg["roots"].items():
        path = (root / item["path"]).resolve()
        source = by_path.get(path)
        if source is None:
            if any(row.get("package") == owner and row["repo"] == repo for row in report["closed"]):
                errors.append(f"{repo}: add the implementation checkout with --code-root")
            continue
        selected.add(repo)
        if repo not in report["roots"]:
            continue
        head = report["roots"][repo]["head"]
        actual = verified.get(source) if revisions is not None else resolve(path, "HEAD")
        if actual != head:
            errors.append(f"{repo}: verified checkout {actual} differs from integration tip {head}")
        if item.get("kind") == "ddl" and pins.get(repo) != actual:
            errors.append(f"{repo}: package mspx_ddl {pins.get(repo)} differs from verified DDL {actual}")
    for repo in pins:
        if repo not in selected or cfg["roots"][repo].get("kind") != "ddl":
            errors.append(f"{repo}: add the DDL checkout with --code-root")
    for row in report["unchecked"]:
        item = cfg["roots"][row["repo"]]
        if (row["repo"] in selected or "*" in fields or not item.get("areas")
                or fields.intersection(item["areas"])):
            errors.append(f"{row['repo']}: unchecked: {row['error']}")
    require(not errors, "drift:\n" + "\n".join(errors))
    return report


def certify(flow, revisions):
    report = check(flow, revisions)
    if not report:
        return None
    cfg = load(flow.root)
    # Only a root in code_revisions advances. Other roots stay on their own
    # last committed certificate, even if they were reachable at this scan.
    by_path = {(flow.root / row["root"]).resolve(): row["root"] for row in revisions}
    roots = {}
    for repo, result in report["roots"].items():
        path = (flow.root / cfg["roots"][repo]["path"]).resolve()
        if path in by_path:
            roots[repo] = dict(path=by_path[path], head=result["head"],
                               open=[row["sha"] for row in report["debt"] + report["unassigned"] if row["repo"] == repo])
    return dict(roots=roots, closed=[row for row in report["closed"] if row["repo"] in roots])


def ci_package(root, repo, args, base, head, diff):
    """The reviewed commit must contain this PR's package and its current GREEN."""
    work = kernel()
    require(args.change and args.pr, "Expected --change and --pr for this pull request")
    flow = work.Workflow(root, args.change)
    flow.load()
    require(flow.schema == work.SCHEMA and flow.route == "implementation", "Expected an implementation package")
    require(repo in {(root / path).resolve() for path in flow.code_roots}, "Package omits the checked repository")
    require(resolve(repo, "HEAD") == head, "Check out the PR head to validate GREEN")
    require(not work.release.dirty(root, "openspec/specs", "openspec/changes/" + flow.name,
                                   "openspec/.mspx-release.json"),
            "Commit the package and reviewed inputs before CI")
    if root.is_relative_to(repo):
        prefix = (root.relative_to(repo) / "openspec/changes" / flow.name).as_posix()
        for filename in (".openspec.yaml", "change.md", "test-plan.md", ".mspx-state.json"):
            require(f"{prefix}/{filename}" in diff, f"{flow.name}: package does not belong to this PR")
        require(git(repo, "diff", "--diff-filter=A", "--no-renames", "--name-only",
                    base, head, "--", prefix + "/.openspec.yaml"), "Package already existed before this PR")
    else:
        # A separate code checkout cannot supply the package in its own diff.
        # The planning checkout must explicitly pin the checked commit.
        require(head in flow.read_meta().get("mspx_commits", {}).get(args.repo, []),
                f"{args.repo}: package does not pin the checked PR head {head}")
    require(flow.state.get("feature-pr", {}).get("basis") == args.pr, f"{flow.name}: wrong PR identity")
    if not flow.branch["branch"]:
        # A clean detached CI checkout has no symbolic branch. Identity has
        # already been proven by the PR, its diff and its committed receipt.
        meta = flow.read_meta()
        require(flow.branch["release"] and flow.branch["release"] == meta.get("mspx_release") and
                flow.branch["feature_branch"] == meta.get("mspx_feature_branch"), "Foreign feature branch")
        flow.branch["role"] = "feature"
    require(flow.branch["role"] == "feature", "Run CI against the feature branch or detached PR head")
    flow.inputs()
    status = flow.snapshot()
    require(status["next"] == "wait-merge" and status["checks"].get("green_tests") == "pass",
            f"Missing or stale GREEN for {head}: next={status['next']}")
    flow.require_committed_red()
    _, _, before, after = work.checked_review_plan(flow.change, flow.specs, expected_change=flow.change_text,
                                                  full_snapshot=True)
    links = linked(before, after, change_test_plan.parse(flow.test_plan_text))
    require(links, "PR needs a changed scenario, rule or case referenced by test-plan.md")
    return dict(change=flow.name, pr=args.pr, links=links, green=flow.state["green-tests"]["run_id"])


def ci(root, cfg, args):
    mode = args.mode or cfg.get("ci", "off")
    result = dict(mode=mode, repo=args.repo, errors=[])
    if mode == "off":
        return result
    try:
        require(args.repo in cfg.get("roots", {}), "Unknown CI repository")
        item = cfg["roots"][args.repo]
        repo = (root / item["path"]).resolve()
        kernel().git_root(repo)
        head = resolve(repo, args.head)
        base = git(repo, "merge-base", resolve(repo, args.base), head).strip()
        diff = changed(repo, base, head)
        files = working_files(root, repo, item, diff)
        result.update(base=base, head=head, files=files)
        if files:
            message = git(repo, "log", "-1", "--format=%B", head)
            if impact := declaration(message):
                result.update(impact)
            else:
                require(not re.search("^Spec-Impact:", message, re.I | re.M),
                        "Invalid Spec-Impact: supply a reason and a deadline for deferred work")
                result.update(ci_package(root, repo, args, base, head, diff))
    except (ValueError, KeyError, TypeError, OSError) as exc:
        result["errors"].append(str(exc))
    return result


def add_parser(verbs):
    parser = verbs.add_parser("drift", help="Inspect merged product commits and reconciliation debt")
    commands = parser.add_subparsers(dest="action")
    commands.add_parser("baseline", help="Record missing starting commits once")
    recover_parser = commands.add_parser("recover", help="Draft a review for a first-parent range")
    recover_parser.add_argument("--repo", required=True)
    recover_parser.add_argument("--range", metavar="FROM..TO", required=True)
    decision = commands.add_parser("decide", help="Record a human decision, then commit the returned file")
    decision.add_argument("--repo", required=True)
    decision.add_argument("--sha", required=True)
    decision.add_argument("--decision", choices=("intended", "defect", "none", "deferred"), required=True)
    for name in ("reason", "due", "issue", "change"):
        decision.add_argument("--" + name)
    decision.add_argument("--area", dest="areas", action="append")
    check_pr = commands.add_parser("ci", help="Check a pull request before merging")
    check_pr.add_argument("--repo", required=True)
    check_pr.add_argument("--base", required=True)
    check_pr.add_argument("--head", default="HEAD")
    check_pr.add_argument("--mode", choices=MODES)
    check_pr.add_argument("--change")
    check_pr.add_argument("--pr")


def run(args):
    root = args.root.resolve(strict=True)
    if args.action == "ci":
        result = ci(root, {} if args.mode == "off" else settings(root), args)
        if result["mode"] == "block" and result["errors"]:
            print(json.dumps(result, ensure_ascii=True, indent=2), file=sys.stderr)
            return 1
    elif args.action == "baseline":
        cfg = settings(root)
        require(cfg, f"Prepare openspec/{CONFIG} first")
        result = baseline(root, cfg)
    else:
        cfg = load(root)
        if args.action:
            require(args.repo in cfg.get("roots", {}), "Unknown drift repository")
            result = (recover if args.action == "recover" else decide)(root, cfg, args)
        elif cfg:
            result = scan(root, cfg, packages(root))
        else:
            result = cached(root)
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0
