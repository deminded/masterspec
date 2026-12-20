"""Lossless subset of the optional md-v1 migration. Never infer a deadline or split a result."""
from __future__ import annotations

from difflib import unified_diff
import os
from pathlib import Path, PurePosixPath
import re

import workflow
from case_index import CaseIndex, case_paths, previous_evidence, read_snapshot
from case_migration import downgrade, index_digest, publish
from case_model import case_actions, parse_case, sections
from change_projection import body_start, require
from evidence_commands import Problem, decode
from evidence_markdown import Document
from evidence_profile import ADDRESS, IDENTIFIER, profile, render_deadline, render_observation, render_step
from evidence_review import review
from norm_coverage import step_fields


def case_sections(doc, old):
    """Consume every physical line of a simple numbered list, including comments."""
    lines = doc.source.splitlines()
    start, end = doc.section_range("Шаги выполнения")
    require(lines[start - 1] == "## Шаги выполнения", "Expected a plain steps heading")
    blocks, expected = [], {}
    pos = start
    for item in case_actions(doc):
        line = item.line
        require(start <= pos <= line and line + 3 <= end and not any(lines[pos:line]),
                f"line {pos + 1}: review extra material in the steps section")
        require(len(item.anchors) == 1, f"line {line + 1}: resolve step IDs with /mspx-migrate cases first")
        name, = item.anchors
        action, data, result = step_fields(item.block)
        require(re.fullmatch(r"\d+\. " + re.escape(f"**Действие:** {action} <!-- step:{name} -->"), lines[line])
                and lines[line + 1].lstrip(" ") == f"**Тестовые данные:** {data}"
                and lines[line + 2].lstrip(" ") == f"**Ожидаемый результат:** {result}",
                f"line {line + 1}: keep formatted, multiline or annotated results under manual review")
        expect, *refs = result.split(" -> ")
        require(all(ADDRESS.fullmatch(ref) for ref in refs) and sorted(refs) == old.steps[name],
                f"line {line + 3}: review the placement of bases")
        # Keep the complete statement together. No language model is asked to
        # guess which of several assertions shares a basis with another one.
        address = f"{old.slug}#{name}"
        expected[address] = dict(action=action, data=data)
        expected[address + "/result"] = dict(expect=expect, refs=sorted(refs), depends_on=[])
        body = render_step(action, data, [render_observation("result", expect, refs, [])])
        blocks.append(f"## Шаг {name}\n\n{body}")
        pos = line + 3
    require(blocks and not any(lines[pos:end]), f"line {pos + 1}: review the remaining steps content")
    return start - 1, pos, blocks, expected


def norm_sections(doc, slug, norms):
    raw = doc.source.splitlines()
    positions, blocks, expected = [], [], {}
    for i in sorted(doc.list_items):
        match = re.fullmatch(rf"- (NFR-{IDENTIFIER})[.:] deadline_s: ([1-9][0-9]*)", raw[i])
        if not match:
            continue
        name, seconds = match.groups()
        positions.append(i)
        blocks.append(f"## НФТ {name}\n\n{render_deadline(int(seconds))}")
        expected[f"{slug}#{name}"] = dict(deadline_s=int(seconds))
    require(positions and len(positions) == len(expected)
            and norms == {key: f"deadline_s: {v['deadline_s']}" for key, v in expected.items()},
            "Only explicit '- NFR-ID: deadline_s: N' entries can migrate. Review prose, units and conditions")
    start, end = positions[0], positions[-1] + 1
    # A sibling H2 would silently detach a rule from the section that
    # qualified it. Check the physical body, not just the recognized nodes.
    # Never infer whether a free-form heading is a condition.
    allowed = {f"# {slug}", "# НФТ", "# NFR", "# Нефункциональные требования"}
    title = False
    items = set(positions)
    for i in range(body_start(raw), len(raw)):
        if not raw[i] or i in items:
            continue
        if not title and i < start and raw[i] in allowed:
            title = True
            continue
        raise ValueError(f"line {i + 1}: review deadline scope; expected a standalone list "
                         "with at most one neutral document title")
    return start, end, blocks, expected


def convert(index, path, slug, meta):
    data = index.data[path]
    doc = Document(data.decode("utf-8-sig"))
    is_norm = slug.startswith("nfr-")
    if is_norm:
        start, end, blocks, expected = norm_sections(doc, slug, index.norms(slug))
    else:
        old = index.case(path)
        require(not old.errors, "Resolve the source case first: " + " / ".join(old.errors))
        start, end, blocks, expected = case_sections(doc, old)
    text = data.decode()
    lines = text.splitlines(keepends=True)
    header = body_start(text.splitlines())
    require(0 < header <= start and meta.get("status") in ("draft", "actual"), "Expected a draft or actual owner")
    nl = "\r\n" if "\r\n" in text else "\n"
    terminal = nl if lines[end - 1].endswith("\n") else ""
    lines[start:end] = [("\n\n".join(blocks)).replace("\n", nl) + terminal]
    lines.insert(header - 1, "evidence: md-v1" + nl)
    candidate = "".join(lines).encode()
    if meta["status"] == "actual":
        candidate = downgrade(candidate)
    parsed = decode(slug, candidate)
    require(list(parsed.values.items()) == list(expected.items()), "Typed fields or their order changed")
    check = CaseIndex({path: candidate})
    require(check.metadata(slug) == dict(meta, evidence="md-v1", status="draft"), "Header changed")
    if is_norm:
        require(index.norms(slug) == check.norms(slug), "NFR identity or value changed")
    else:
        new = parse_case(path, candidate)
        require(not new.errors, " / ".join(new.errors))
        # The legacy model has no preconditions field populated. Compare all
        # surrounding sections, including preconditions and postconditions.
        before, after = sections(doc), sections(candidate.decode("utf-8-sig"))
        del before["Шаги выполнения"]
        for name in new.observed_steps:
            after.pop("Шаг " + name)
        require(before == after, "Conversion changed surrounding sections")
        for key in ("slug", "title", "owner", "criticality", "labels", "surfaces", "steps"):
            require(getattr(old, key) == getattr(new, key), f"Conversion would change {key}")
    return candidate, list(expected)


def inventory(source, selected=()):
    index = CaseIndex(source)
    paths = sorted([*case_paths(source), *(p for p in source if p.startswith("01-requirements/03-nfr/")
                                         and p.endswith(".md") and PurePosixPath(p).stem.startswith("nfr-"))])
    chosen = set(selected)
    require(chosen <= {PurePosixPath(p).stem for p in paths}, "Unknown selection for evidence migration")
    entries, replacements = [], {}
    for path in paths:
        slug = PurePosixPath(path).stem
        if chosen and slug not in chosen:
            continue
        row = dict(slug=slug, path=path, revision=workflow.digest(source[path]))
        entries.append(row)
        try:
            meta = index.metadata(slug)
            row["status"] = meta.get("status")
            if meta.get("status") == "deprecated":
                row["action"] = "deprecated"
                continue
            if slug.startswith("nfr-"):
                row["norms"] = index.norms(slug)
            else:
                row["evidence"] = previous_evidence(index, path)
            if profile(source[path].decode("utf-8-sig"), slug):
                row["records"] = list(decode(slug, source[path]).values)
                if not slug.startswith("nfr-"):
                    issues = index.case(path).errors
                    require(not issues, " / ".join(issues))
                row["action"] = "current"
                continue
            candidate, records = convert(index, path, slug, meta)
            row.update(action="draft", records=records, diff="\n".join(unified_diff(
                source[path].decode().splitlines(), candidate.decode().splitlines(),
                fromfile=path, tofile=path, lineterm="")))
            replacements[path] = candidate
        except ValueError as exc:
            row.update(action="review", reason=str(exc))
    return entries, replacements


def migrate(root: Path, selected=(), approval=None):
    specs = workflow.project_directory(root, "specs")
    index_hash = index_digest(workflow, specs)
    source = read_snapshot(specs)
    entries, replacements = inventory(source, selected)
    unresolved = [row["slug"] for row in entries if row["action"] == "review"]
    affected = {}
    if replacements:
        assessment = review(source, {**source, **replacements}, {}, "")
        require(not assessment["errors"], "\n".join(assessment["errors"]))
        require(all(item["before"] == item["after"] for item in assessment["case_ledger"].values()),
                "Migration would change existing evidence")
        affected = assessment["review_required"]
    token = workflow.key("evidence-migration/v1", os.path.normcase(str(specs)), sorted(set(selected)), index_hash,
                         {p: workflow.digest(body) for p, body in source.items()},
                         {p: workflow.digest(body) for p, body in replacements.items()})
    status = "review" if unresolved else "planned" if replacements else "unchanged"
    reindex = any(row.get("status") == "actual" and row["action"] == "draft" for row in entries)
    report = dict(status=status, files=entries, changed=len(replacements), manual=unresolved, fingerprint=token,
                  review_required=affected, reindex_required=reindex)
    if approval is None:
        if replacements:
            try:
                workflow.release.require_pre_release(root)
            except (ValueError, OSError) as exc:
                # Inspection is also useful on snapshots without a Git checkout.
                report["preview_only"] = str(exc)
        return report
    if not selected or unresolved:
        raise Problem("manual_review", "slug", "Select only inspected, unambiguous documents with --slug", "inventory")
    if token != approval:
        raise Problem("stale_revision", "fingerprint", "Migration preview changed", "inventory")
    if not replacements:
        return report
    git_dir = Path(os.fsdecode(workflow.release.git(root, "rev-parse", "--absolute-git-dir").stdout).strip())
    with workflow.exclusive(git_dir, "mspx-release.lock"):
        return publish(workflow, root, specs, source, index_hash, replacements, report)
