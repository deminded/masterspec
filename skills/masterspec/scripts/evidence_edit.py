"""Pilot: read and edit md-v1 through a feature draft. No approval or publication."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from difflib import unified_diff
import json
import os
from pathlib import Path
import re
import stat
import sys
from tempfile import TemporaryDirectory

import workflow
from case_index import CaseIndex, check_changes
from case_migration import MigrationError, render_block, replace_file, stage
from change_projection import (
    SCOPE, change_inputs, checked_review_plan, diff_entries, regular, require, safe_path, spec_slice,
)
from evidence_commands import API, OWNER, Problem, decode, initial_slot, initialize, parse_request, rewrite
from evidence_review import review, revision
from norm_coverage import TC_DIRS, clause_changes


def hashes(files):
    return {name: workflow.digest(body) for name, body in files.items()}


def difference(path, prior, proposed):
    return "\n".join(unified_diff(prior.decode().splitlines(), proposed.decode().splitlines(),
                                  fromfile=path, tofile=path, lineterm=""))


def replace_one(path, expected, candidate):
    """Use the case migrator's same-directory staging and last byte/mode check."""
    mode = stat.S_IMODE(regular(path).stat().st_mode)
    if os.name == "nt" and not mode & stat.S_IWRITE:
        raise PermissionError(f"Read-only destination: {path}")
    temporary = {}
    try:
        prepared = stage(path, candidate, mode, temporary, "draft")
        replace_file(path, expected, prepared)
    finally:
        for temp in temporary:
            temp.unlink(missing_ok=True)


@dataclass
class Draft:
    flow: workflow.Workflow
    files: dict
    baseline: dict
    current: dict
    context: str

    def token(self, files):
        return revision([API, self.context, hashes(files)])


def load_draft(root: Path, name: str) -> Draft:
    flow = workflow.Workflow(root, name)
    flow.load(preparing_plan=True)
    if (flow.schema != workflow.SCHEMA or flow.branch["role"] != "feature"
            or any(k in flow.state for k in ("review_ticket", "review", "approve", "sync_ticket", "sync"))
            or workflow.child(flow.change, "import-map.json").exists()):
        raise Problem("not_draft", "change", "Use a native feature draft before review", "inspect")
    flow.inputs()
    if flow.lifecycle != "Черновик" or not flow.has_proposal:
        raise Problem("not_draft", "change", "An existing proposal and Черновик are required", "inspect")
    lines = SCOPE.markdown_lines(flow.change_text)
    if any(SCOPE.declarations(lines, n) for n in ("2.1", "2.2", "2.3")):
        files, _, baseline, current = checked_review_plan(
            flow.change, flow.specs, expected_change=flow.change_text, full_snapshot=True)
    else:
        # A first MODIFIED row can start in a blank, scoped change skeleton.
        # The proposed draft must still pass the complete installed projection.
        files = change_inputs(flow.change)
        require(set(files) == {"change.md"} and not list(diff_entries(flow.change_text))
                and files["change.md"].decode("utf-8-sig") == flow.change_text, "Expected an empty draft")
        baseline = current = spec_slice(flow.specs, review=True)
    supporting = [flow.meta, flow.state_file, flow.change / "proposal.md", flow.change / "test-plan.md",
                  *flow.change.glob("route-run-*.md")]
    context = revision([str(flow.root), name, flow.branch, flow.state,
                        {p.name: workflow.file_hash(regular(p)) for p in supporting if p.exists()}, hashes(baseline)])
    return Draft(flow, files, baseline, current, context)


def declare(lines, visible, path, slug, kind, newline):
    """Insert one MODIFIED row. Leave existing table cells and descriptions untouched."""
    a, b = SCOPE.section_bounds(visible, "2", 2)
    left, right = SCOPE.section_bounds(visible[a:b], "2.1", 3)
    indexes = range(a + left, a + right)
    rows = [i for i in indexes if visible[i].strip().startswith("|")]
    empty = [i for i in indexes if visible[i].strip() == "Нет изменений."]
    description = "Уточнить срок" if kind == "nfr" else "Уточнить проверку"
    width = visible[rows[0]].count("|") - 1 if rows else 5
    numbers = [int(m[1]) for i in rows if (m := re.match(r"^\s*\|\s*(\d+)\s*\|", visible[i]))]
    row = f"| {max(numbers, default=0) + 1} | {kind} | {slug} | `{path}` | {description} |"
    if width == 6:
        row += " |"
    for i in empty:
        require(lines[i].strip() == "Нет изменений.", "Keep comments separate from the empty MODIFIED marker")
        lines[i] = ""
    if rows:
        i = rows[-1]
        if re.fullmatch(r"[\s|]+", lines[i]):
            lines[i] = row + newline
        else:
            lines[i + 1:i + 1] = [row + newline]
    else:
        lines[a + left:a + left] = [newline, "| # | Тип | Slug | Путь | Описание |" + newline,
                                    "|---|---|---|---|---|" + newline, row + newline, newline]


def amend(data, block, slug, kind):
    """Update one AFTER payload or add one §4 operation, plus its §2.1 declaration if needed."""
    text = data.decode()
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    visible = SCOPE.markdown_lines(text)
    entries = list(diff_entries(text, review=True))
    path = block["path"]
    targets = [(b, span) for b, span in entries if b["path"] == path]
    if block["operation"] == "replace-section":
        for other, span in reversed(targets):
            if not span:
                continue
            heading = block["section"]
            added = other["operation"] == "add-section"
            if added:
                if other["after"].lstrip("\n").partition("\n")[0] != heading:
                    continue
            elif other["section"].strip(" `") != heading:
                continue
            require(added or other["operation"] == "replace-section",
                    f"{heading} already has a different kind of edit. Review the existing delta")
            start, end = span
            payload = (heading + "\n\n" if added else "") + block["after"]
            lines[start:end] = [line + newline for line in payload.splitlines()]
            return "".join(lines).encode()

    start, end = SCOPE.section_bounds(visible, "4", 2)
    numbers = []
    for i in range(start, end):
        if m := re.match(r"^#{3,4}\s+4\.(\d+)(?:\.|\s|$)", visible[i]):
            numbers.append(int(m[1]))
        elif visible[i].strip() == "Нет изменений.":
            require(lines[i].strip() == "Нет изменений.", "Keep comments separate from the empty §4 marker")
            lines[i] = ""
    while end > start and lines[end - 1].strip() in ("", "---"):
        end -= 1
    entry = render_block(max(numbers, default=0) + 1, block)
    lines[end:end] = [newline, entry.replace("\n", newline), newline]
    if not targets:
        declare(lines, visible, path, slug, kind, newline)
    return "".join(lines).encode()


def check_projection(draft, proposed, expected):
    # Re-read the actual change format including all the neighbouring diff
    # blocks. A correct in-memory edit alone is not enough to publish a draft.
    with TemporaryDirectory(prefix="mspx-evidence-") as temp:
        staging = Path(temp)
        for name, body in proposed.items():
            dest = staging / name
            dest.parent.mkdir(exist_ok=True)
            dest.write_bytes(body)
        files, _, baseline, current = checked_review_plan(staging, draft.flow.specs, full_snapshot=True)
        if files != proposed or baseline != draft.baseline or current != expected:
            raise Problem("roundtrip", "change", "The projected draft differs from the proposed edit", "read")


def inspect(draft, slug):
    if not re.fullmatch(OWNER, slug):
        raise Problem("unknown_target", "slug", "Expected nfr-*, tc-int-* or tc-acc-*", "read")
    index = CaseIndex(draft.current)
    if slug not in index.paths or slug in index.duplicates:
        raise Problem("unknown_target", "slug", f"Unknown or ambiguous owner {slug}", "read")
    path = index.source(slug)
    folder = "01-requirements/03-nfr/" if slug.startswith("nfr-") else TC_DIRS[int(slug.startswith("tc-int-"))]
    require(path.startswith(folder), f"{path}: unexpected folder for {slug}")
    meta = index.metadata(slug)
    index.active_source(slug)
    if path not in draft.baseline and "evidence" not in meta and meta.get("status") == "draft":
        if slug.startswith("nfr-") and index.norms(slug):
            raise Problem("would_drop", "target", "An NFR already exists in this document", "inventory")
        records = initial_slot(slug, draft.current[path])
    else:
        records = decode(slug, draft.current[path])
    return path, meta["type"], records


def read(root, name, slug):
    draft = load_draft(root, name)
    path, kind, records = inspect(draft, slug)
    return dict(status="read", slug=slug, path=path, type=kind, base_revision=draft.token(draft.files),
                records=records.values, lines=records.lines, can_initialize=records.slot is not None)


def assessment(before, after):
    try:
        errors = check_changes(before, after, "")
        result = review(before, after, {}, "")
        errors.extend(result["errors"])
        if errors:
            raise ValueError("\n".join(dict.fromkeys(errors)))
    except ValueError as exc:
        raise Problem("invalid_evidence", "target", str(exc), "review_change") from exc
    return result


def prepare(draft, path, kind, records, request, ticket):
    target = request["target"]
    slug = target.split("#")[0]
    base = draft.token(draft.files)
    if request["base_revision"] != base:
        # A ticket commits to the exact request AND its complete post-state.
        # A replay can acknowledge that state, never apply to a different one.
        if ticket and ticket == revision([API, request, base]):
            return dict(status="unchanged", target=target, base_revision=base, replay=True), None
        raise Problem("stale_revision", "base_revision", "Draft or specification changed", "read")
    prior = draft.current[path]
    initial = request["op"] == "initialize"
    if initial:
        edited, block = initialize(prior, records, request), None
    else:
        edited, block = rewrite(path, prior, records, request)
    if path in draft.baseline:
        require(not initial, "Initialization requires ADDED")
        dest = "change.md"
        data = amend(draft.files[dest], block, slug, kind) if block else draft.files[dest]
    else:
        dest = f"new/{slug}.md"
        require(draft.files.get(dest) == prior, "Expected one ADDED draft")
        data = edited
    proposed = {**draft.files, dest: data}
    after_revision = draft.token(proposed)
    fingerprint = revision([API, request, after_revision])
    if ticket is not None and ticket != fingerprint:
        raise Problem("wrong_preview", "fingerprint", "Inspect the preview for this exact operation", "preview")
    changed = prior != edited
    values = decode(slug, edited).values
    result = dict(status="preview" if changed else "unchanged", target=target, path=path, destination=dest,
                  base_revision=base, after_revision=after_revision, fingerprint=fingerprint,
                  before=records.values if initial else records.values.get(target),
                  after=values if initial else values[target],
                  diff=difference(dest, draft.files[dest], data))
    after = {**draft.current, path: edited}
    check_projection(draft, proposed, after)
    delta = assessment(draft.current, after)
    # Effects of the last command and open decisions for the entire change differ
    # after a second operation, especially when an agent reverts an earlier edit.
    combined = review(draft.baseline, after, {}, "")
    if combined["errors"]:
        raise Problem("invalid_evidence", "change", "\n".join(combined["errors"]), "review_change")
    clauses = clause_changes(draft.current, after)
    # Older numbered steps still contribute to the route even without their
    # own observation addresses. An empty consumer list is an open gap.
    matrix = CaseIndex(after).trace()["by_source"] if clauses else {}
    result.update(clauses=clauses, consumer_steps={key: matrix.get(key, []) for key in clauses},
                  impact={key: value["changes"] for key, value in delta["observations"].items() if value["changes"]},
                  review_required=combined["review_required"], next="route_and_test_plan")
    return result, data if changed else None


def edit(root, name, request, ticket=None):
    draft = load_draft(root, name)
    target = request["target"]
    path, kind, records = inspect(draft, target.split("#")[0])
    try:
        result, data = prepare(draft, path, kind, records, request, ticket)
    except Problem as exc:
        exc.detail.update(path=path, line=records.lines.get(target, records.lines.get(target.partition("/")[0])))
        raise
    if ticket is None or data is None:
        return result
    flow = draft.flow
    with workflow.exclusive(flow.change.parent, ".mspx-sync.lock"), workflow.exclusive(flow.change):
        latest = load_draft(root, name)
        if latest.token(latest.files) != result["base_revision"]:
            raise Problem("stale_revision", "base_revision", "Inputs changed during preview", "read")
        dest = result["destination"]
        replace_one(flow.change / dest, draft.files[dest], data)
    return dict(result, status="applied")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="MasterSpec project")
    verbs = parser.add_subparsers(dest="verb", required=True)
    show = verbs.add_parser("read", help="Inspect a projected document and its revision")
    show.add_argument("change")
    show.add_argument("slug")
    write = verbs.add_parser("edit", help="Preview one operation or apply its fingerprint")
    write.add_argument("change")
    write.add_argument("--request", required=True, help="UTF-8 JSON path or - for stdin")
    write.add_argument("--apply", metavar="FINGERPRINT")
    convert = verbs.add_parser("migrate", help="Inventory existing specs. Apply only to selected pre-release files")
    convert.add_argument("--slug", dest="selected", action="append", default=[])
    convert.add_argument("--apply", metavar="FINGERPRINT")
    args = parser.parse_args(argv)
    target = getattr(args, "slug", None)
    try:
        root = safe_path(args.root)
        if args.verb == "read":
            report = read(root, args.change, args.slug)
        elif args.verb == "migrate":
            from evidence_migration import migrate
            report = migrate(root, args.selected, args.apply)
        else:
            data = sys.stdin.buffer.read() if args.request == "-" else regular(Path(args.request)).read_bytes()
            request = parse_request(data)
            target = request["target"]
            report = edit(root, args.change, request, args.apply)
    except MigrationError as exc:
        print(json.dumps(dict(api=API, **exc.report)), file=sys.stderr)
        return 1
    except (ValueError, OSError, KeyError, TypeError, workflow.yaml.YAMLError) as exc:
        detail = exc.detail if isinstance(exc, Problem) else dict(
            code="invalid_input", field="change", message=str(exc), next="inspect")
        print(json.dumps(dict(api=API, status="blocked", target=detail.get("target", target), error=detail)),
              file=sys.stderr)
        return 1
    print(json.dumps(dict(api=API, **report), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
