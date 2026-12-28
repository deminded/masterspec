"""Reconcile each applicable scenario facet with a real case step and a verification run."""
from __future__ import annotations

from decimal import Decimal
from functools import cache
import hashlib
import json
from pathlib import Path, PurePosixPath
import re

import yaml

from case_index import read_snapshot
from change_projection import body_start, visible_lines
from norm_coverage import check_step, substantive, VERDICT_TOKEN
from release_flow import git, kernel, require
import test_links


def _object(pairs):
    value = dict(pairs)
    require(len(pairs) == len(value), "duplicate JSON key in OE evidence")
    return value


def _text(row, key):
    value = row.get(key)
    require(isinstance(value, str) and value.strip() and value == value.strip(), f"missing or invalid {key}")
    return value


def _report(path):
    document = kernel().plain(path).read_bytes()
    original, visible = visible_lines(document.decode("utf-8-sig"))
    start = body_start(original)
    header = yaml.safe_load("\n".join(original[1:start - 1])) if start else None
    require(isinstance(header, dict), "missing verify header")
    checked = _text(header, "checked_input")
    require(re.fullmatch(r"[a-f0-9]{64}", checked), "invalid checked_input")
    kernel().bound_report_body(document, "verify", checked)
    rows, hashes = [], []
    for line in visible[start:]:
        if line.startswith("OE-EVIDENCE:"):
            record = json.loads(line.partition(":")[2], object_pairs_hook=_object)
            require(isinstance(record, dict), "OE-EVIDENCE must be a JSON object")
            rows.append(record)
        if line.startswith("OE-RUN-SHA256:"):
            hashes.append(line.partition(":")[2].strip())
    return checked, rows, hashes


def _runs(path, checked, hashes, code_roots):
    data = kernel().plain(path.with_name("oe-runs.json")).read_bytes().replace(b"\r\n", b"\n")
    require(hashes == [hashlib.sha256(data).hexdigest()], "missing or stale OE-RUN-SHA256 for oe-runs.json")
    report = json.loads(data, object_pairs_hook=_object)
    require(isinstance(report, dict) and report.get("checked_input") == checked,
            "oe-runs.json belongs to another verify input")
    revisions = report.get("revisions")
    require(isinstance(revisions, dict) and set(revisions) == set(code_roots), "wrong code roots in oe-runs.json")
    require(isinstance(report.get("runs"), list) and report["runs"], "missing runs in oe-runs.json")
    runs = {}
    for run in report["runs"]:
        require(isinstance(run, dict), "invalid OE run")
        key = _text(run, "id")
        require(key not in runs, f"duplicate OE run ID: {key}")
        require(type(run.get("exit_code")) is int and run["exit_code"] == 0, f"{key}: run failed")
        require(substantive(_text(run, "command")), f"{key}: missing command")
        require(isinstance(run.get("tests"), dict) and run["tests"], f"{key}: missing test results")
        runs[key] = run
    return revisions, runs


def _code_checks(project, roots):
    """Only allow report-only commits on top of the measured monorepo revision."""
    workflow = kernel()

    @cache
    def revision(name, commit):
        require(name in roots and isinstance(commit, str) and re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", commit),
                f"unknown code root or invalid revision: {name} {commit}")
        root = (project / name).resolve(strict=True)
        workflow.git_root(root)
        head = git(root, "rev-parse", "--verify", "HEAD").stdout.decode().strip()
        paths = workflow.code_pathspec(root, project)
        if commit != head:
            require(project.is_relative_to(root)
                    and git(root, "merge-base", "--is-ancestor", commit, head, allow_failure=True).returncode == 0
                    and git(root, "diff", "--no-ext-diff", "--quiet", "--ignore-submodules=none",
                            commit, head, "--", *paths, allow_failure=True).returncode == 0,
                    f"{name}: stale code revision {commit}, HEAD is {head}")
        require(not git(root, "status", "--porcelain", "-z", "--untracked-files=all", "--ignore-submodules=none",
                        "--", *paths).stdout, f"{name}: commit the measured source and tests")
        return root

    @cache
    def location(name, commit, address):
        root = revision(name, commit)
        match = re.fullmatch(r"([^:\\]+):([1-9][0-9]*)", address)
        require(match, f"expected file:line in code or configuration, got {address}")
        file, line = match.groups()
        rel = PurePosixPath(file)
        require(not rel.is_absolute() and rel.as_posix() == file and ".." not in rel.parts
                and rel.suffix.lower() not in {".md", ".rst", ".adoc"}
                and not any((root / file).is_relative_to(project / folder) for folder in ("openspec", ".work")),
                f"location outside the code root: {address}")
        entry = git(root, "--literal-pathspecs", "ls-tree", "-z", commit, "--", file).stdout
        require(entry.startswith(b"100") and entry.count(b"\0") == 1, f"missing code location: {address}")
        blob = git(root, "cat-file", "blob", entry.split(b"\t", 1)[0].split()[2].decode()).stdout
        lines = blob.splitlines()
        require(b"\0" not in blob and int(line) <= len(lines) and lines[int(line) - 1].strip()
                and b"mspx:tc" not in lines[int(line) - 1],
                f"missing code line: {address}")

    return revision, location


def _automated(row, step, markers, revisions, runs):
    key = _text(row, "run_id")
    test = _text(row, "test")
    require(key in runs, f"unknown run ID {key}")
    run = runs[key]
    require(run.get("environment") == row["environment"] and revisions[row["root"]] == row["revision"],
            f"{key}: environment or revision differs from oe-runs.json")
    event = run["tests"].get(test)
    require(isinstance(event, dict) and event.get("result") == "PASS", f"{key}: {test} not run or not PASS")
    locations = event.get("markers")
    require(isinstance(locations, list) and all(isinstance(item, str) for item in locations)
            and set(locations).intersection(markers.get(step, [])),
            f"{test}: no committed mspx:tc marker for {step} in this test's run")


def _observation_matches(expected, observed):
    # Compare decimal measurements without rounding or implicit unit conversions.
    operator = re.match(r"^(<=|>=|≤|≥|<|>)\s*", expected)
    if not operator:
        return expected == observed
    measurement = re.compile(r"([-+]?\d+(?:[.,]\d+)?)\s*([^\d\s].*)?")
    limit = measurement.fullmatch(expected[operator.end():].strip())
    value = measurement.fullmatch(observed.strip())
    if not (limit and value and limit[2] == value[2]):
        return False
    actual, bound = (Decimal(m[1].replace(",", ".")) for m in (value, limit))
    return {"<": actual < bound, ">": actual > bound, "≤": actual <= bound, "≥": actual >= bound,
            "<=": actual <= bound, ">=": actual >= bound}[operator[1]]


def _manual(row):
    manual = row["manual"]
    require(isinstance(manual, dict) and "test" not in row and "run_id" not in row,
            "provide either a test run or a manual observation")
    for name in ("reviewer", "input", "expected", "observed"):
        value = _text(manual, name)
        require(substantive(VERDICT_TOKEN.sub("", value), outcome=True), f"missing manual {name}")
    require(_observation_matches(manual["expected"], manual["observed"]), "manual result differs from expectation")


def validate_evidence(root: Path, required: dict[str, set[tuple[str, str]]], project: Path | None,
                      code_roots: list[str] | None, verify_report: Path | None, *,
                      snapshot=None, steps=None) -> list[str]:
    """No applicable facets means no run is required. Never infer a pass from a scenario-level link."""
    missing = {(scenario, f"{fn}/{oe}") for scenario, refs in required.items() for fn, oe in refs}
    if not missing:
        return []
    from scenario_coverage import steps_by_scenario

    errors = []
    try:
        require(project and code_roots and verify_report, "code OE requires --project, --code-root and --verify-report")
        project = project.resolve(strict=True)
        checked, rows, hashes = _report(verify_report)
        revision, location = _code_checks(project, code_roots)
        revisions, runs, markers = {}, {}, {}
        if any("manual" not in row for row in rows):
            revisions, runs = _runs(verify_report, checked, hashes, code_roots)
            for name in revisions:
                revision(name, _text(revisions, name))
            markers = test_links.inventory(project, code_roots)
        if snapshot is None:
            snapshot = read_snapshot(root)
        if steps is None:
            steps = steps_by_scenario(snapshot)
        for row in rows:
            scenario, facet, step = (_text(row, name) for name in ("scenario", "facet", "step"))
            try:
                require(step in steps.get(scenario, {}).get(facet, set()) and not check_step(snapshot, step),
                        f"{step} does not explicitly check this facet in its expected result")
                require(row.get("result") == "PASS" and substantive(_text(row, "environment")),
                        "expected PASS and a test environment")
                location(_text(row, "root"), _text(row, "revision"), _text(row, "location"))
                if "manual" in row:
                    _manual(row)
                else:
                    _automated(row, step, markers, revisions, runs)
                missing.discard((scenario, facet))
            except (OSError, ValueError) as exc:
                errors.append(f"{scenario} {facet}: {exc}")
    except (OSError, ValueError, yaml.YAMLError) as exc:
        errors.append(f"OE evidence: {exc}")
    errors.extend(f"{scenario}: missing implementation evidence for {facet}" for scenario, facet in sorted(missing))
    return errors
