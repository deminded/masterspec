"""Preview case migrations. Direct writes only on the source tree before release start."""
from __future__ import annotations

from dataclasses import dataclass
from difflib import unified_diff
from hashlib import sha256
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tempfile

from case_index import CaseIndex, case_paths, read_snapshot
from case_model import KINDS, ROLES, TARGET, TAXONOMY, case_actions, fields, mapping, sections
from change_projection import apply_block, diff_blocks, header_text, regular, require, section_range
from evidence_profile import profile
from file_exchange import RecoveryRequired, exchange
from norm_coverage import EVIDENCE, SLUG, STEP_ID, actions, step_fields


def step_ids(text: str) -> dict[int, str]:
    """Never renumber an existing marker. Hash only unmarked actions, not their ordinal."""
    items = case_actions(text)
    require(items, "missing numbered actions in Шаги выполнения")
    ids = {}
    used = set()
    for item in items:
        step_fields(item.block)
        if not item.anchors:
            continue
        require(len(item.anchors) == 1 and re.fullmatch(STEP_ID, item.anchors[0])
                and item.anchors[0] not in used, f"invalid or duplicate marker on line {item.line + 1}")
        ids[item.line] = item.anchors[0]
        used.add(item.anchors[0])
    for item in items:
        if item.line not in ids:
            body = re.sub(r"^\s*\d+\.\s*", "", item.source).strip()
            base = "s-" + sha256(body.encode()).hexdigest()[:10]
            marker = base
            serial = 1
            while marker in used:
                serial += 1
                marker = f"{base}-{serial}"
            used.add(marker)
            ids[item.line] = marker
    return dict(sorted(ids.items()))


def marked_body(text: str, ids: dict, evidence: dict) -> str:
    """Return a replace-section payload for the actual step section only."""
    require(not profile(text), "md-v1: edit the named observation directly")
    lines = text.splitlines()
    start, end, _ = section_range(text, "## Шаги выполнения")
    require(isinstance(evidence, dict) and evidence.keys() <= set(ids.values()), "unknown evidence step")
    for action in actions(text):
        marker = ids[action.line]
        if not action.anchors:
            lines[action.line] += f" <!-- step:{marker} -->"
        keys = evidence.get(marker, [])
        require(isinstance(keys, list) and all(isinstance(k, str) and EVIDENCE.fullmatch("-> " + k)
                                                for k in keys) and len(keys) == len(set(keys)),
                f"{marker}: expected unique clause or FLT keys")
        additions = [key for key in keys if key not in EVIDENCE.findall(step_fields(action.block)[2])]
        if additions:
            visible = action.source.splitlines()
            offset = max(i for i, line in enumerate(visible) if line.strip())
            last = action.line + offset
            require(visible[offset] == lines[last], f"{marker}: add evidence next to markup manually")
            lines[last] += "".join(f" -> {key}" for key in additions)
    return "\n".join(lines[start:end]).strip("\n")


def classification_lines(acceptance: bool, labels: dict):
    require(isinstance(labels, dict) and labels.keys() <= set(fields(acceptance)),
            "unknown classification fields")
    for name in fields(acceptance):
        value = "OPEN"
        if name in labels:
            supplied = labels[name]
            if name in ("objectives", "techniques"):
                require(isinstance(supplied, list) and all(isinstance(s, str) for s in supplied)
                        and set(supplied) <= TAXONOMY[name] and len(set(supplied)) == len(supplied)
                        and (supplied or name == "techniques"), f"invalid {name}")
                value = "[" + ", ".join(supplied) + "]"
            else:
                require(isinstance(supplied, str) and supplied in TAXONOMY[name], f"invalid {name}")
                value = supplied
        yield f"- {name}: OPEN", f"- {name}: {value}"


def surface_lines(ids: dict, bindings: dict):
    require(isinstance(bindings, dict) and bindings.keys() <= set(ids.values()), "unknown surface step")
    for step in ids.values():
        empty = f"| {step} | OPEN | OPEN | OPEN |"
        if step not in bindings:
            yield empty, empty
            continue
        row = bindings[step]
        require(isinstance(row, dict) and set(row) == {"role", "target", "condition"}
                and all(single_line(v) and "|" not in v for v in row.values())
                and row["role"] in ROLES and TARGET.fullmatch("-> " + row["target"]),
                f"invalid surface binding for {step}")
        yield empty, f"| {step} | {row['role']} | -> {row['target']} | {row['condition']} |"


def single_line(value):
    return (isinstance(value, str) and value.strip() and len(value.splitlines()) == 1
            and value == value.strip() and "<!--" not in value)


def prepare(case, original: bytes, choice: dict) -> tuple[bytes, dict]:
    """Produce both a draft and native deltas. The latter never change the header."""
    text = original.decode("utf-8-sig")
    meta = mapping(header_text(text), line_offset=1)
    kind = "tc-acc" if case.acceptance else "tc-int"
    require(re.fullmatch(kind + "-" + SLUG, case.slug)
            and case.path == ("01-requirements" if case.acceptance else "02-specifications")
            + "/08-test-cases/" + case.slug + ".md", "noncanonical case path")
    require(meta.get("slug") == case.slug and meta.get("type") in (kind, KINDS[kind])
            and case.factory and case.status in ("actual", "draft"), "check type, slug, factory and status")
    allowed = {"revision", "classification", "evidence", "surfaces", "limits", "observation"}
    require(isinstance(choice, dict) and choice.keys() <= allowed
            and (not choice or choice.get("revision") == case.revision), "invalid or stale case decisions")
    groups = sections(text)
    ids = step_ids(text)
    if profile(text, case.slug):
        require(not choice, "md-v1: edit the named observation directly")
        return original, dict(steps=list(ids.values()), blocks=[], original_tags=meta.get("tags", []))
    blocks = []
    anchor = "## Шаги выполнения"

    def body(section):
        start, end, _ = section_range(text, section)
        return "\n".join(text.splitlines()[start:end]).strip("\n")

    def replace(section, payload):
        before = body(section)
        if payload != before:
            blocks.append(dict(operation="replace-section", section=section, before=before, after=payload))

    def fill(title, lines, header=()):
        """Only literal OPEN lines generated by this migration may be filled on a later pass."""
        nonlocal anchor
        heading = "## " + title
        pairs = list(lines)
        if title not in groups:
            payload = "\n".join([heading, *header, *(value for _, value in pairs)])
            blocks.append(dict(operation="add-section", section=anchor, after=payload))
        elif any(old != new for old, new in pairs):
            content = body(heading).splitlines()
            for old, new in pairs:
                if old == new or new in content:
                    continue
                require(content.count(old) == 1, f"{title}: cannot overwrite authored value instead of {old}")
                content[content.index(old)] = new
            replace(heading, "\n".join(content))
        anchor = heading

    replace(anchor, marked_body(text, ids, choice.get("evidence", {})))
    fill("Классификация", classification_lines(case.acceptance, choice.get("classification", {})))
    if case.acceptance:
        require(not {"surfaces", "limits"} & choice.keys(), "acceptance cannot have surfaces or limits")
        if "observation" in choice:
            require(single_line(choice["observation"]), "expected a reviewed observation boundary")
            replace("## Репрезентативность и граница наблюдения", choice["observation"])
    else:
        require("observation" not in choice, "observation replaces the old acceptance boundary only")
        fill("Поверхности", surface_lines(ids, choice.get("surfaces", {})),
             ["| Шаг | Роль | Поверхность | Условие |", "|---|---|---|---|"])
        if "limits" in choice:
            limits = choice["limits"]
            names = {"scope": "Область", "stop": "Остановка", "restore": "Восстановление"}
            require("Ограничения воздействия" not in groups and isinstance(limits, dict) and limits.keys() == names.keys()
                    and all(single_line(s) for s in limits.values()), "expected new impact limits: scope, stop, restore")
            fill("Ограничения воздействия", [("", f"- {label}: {limits[k]}") for k, label in names.items()])

    candidate = original
    for block in blocks:
        block["path"] = case.path
        candidate = apply_block(candidate, block)
    if blocks:
        # Read the bytes we will publish with the same grammar. A heading,
        # code fence or table must not swallow a marker or a promised link.
        proposed = candidate.decode("utf-8-sig")
        require(list(step_ids(proposed).values()) == list(ids.values()), "step IDs changed during migration")
        confirmed = {item.anchors[0]: set(EVIDENCE.findall(step_fields(item.block)[2]))
                     for item in case_actions(proposed)}
        for item in case_actions(text):
            marker = ids[item.line]
            old = set(EVIDENCE.findall(step_fields(item.block)[2]))
            expected = old.union(choice.get("evidence", {}).get(marker, []))
            require(confirmed.get(marker) == expected, f"{marker}: migration changed evidence, review the result")
    if blocks and case.status == "actual":
        candidate = downgrade(candidate)
    tags = meta.get("tags", [])
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        tags = repr(tags)
    return candidate, dict(steps=list(ids.values()), blocks=blocks, original_tags=tags)


def downgrade(candidate: bytes) -> bytes:
    """Change only a simple top-level status, never an example or nested YAML."""
    src = candidate.decode("utf-8")
    header = re.match(r"\A\ufeff?---\r?\n(.*?)^---(?:\r?\n|\Z)", src, re.M | re.S)
    require(header, "expected a delimited YAML header")
    updated, count = re.subn(r"""(?m)^(status:[ \t]*)(["']?)actual\2(?=[ \t]*(?:#.*)?\r?$)""",
                             r"\g<1>\g<2>draft\g<2>", header[1])
    require(count == 1, "cannot safely downgrade status to draft")
    return (src[:header.start(1)] + updated + src[header.end(1):]).encode()


def render_block(i, block):
    lines = [f"### 4.{i}. {PurePosixPath(block['path']).stem}",
             f"**Файл**: {block['path']}", f"**Раздел**: {block['section']}",
             f"**Тип правки**: {block['operation']}"]
    for field, label in (("before", "ДО:"), ("after", "ПОСЛЕ:")):
        if field in block:
            body = block[field]
            fence = "~~~"
            while fence in body:
                fence += "~"
            lines += [label, fence, body, fence]
    return "\n".join(lines)


def change_section(report: dict) -> str:
    """Render a pasteable §4 for an existing release. Verify round trip with the native parser."""
    require(not report["blocked"], "resolve blocked cases before exporting a change")
    blocks = [block for entry in report["files"] for block in entry.get("blocks", [])]
    require(blocks, "no migration blocks to export")
    lines = ["## 4. MODIFIED", ""]
    for i, block in enumerate(blocks, start=1):
        lines.extend((render_block(i, block), ""))
    document = "\n".join(lines)
    require(diff_blocks(document) == [{"before": "", **block} for block in blocks],
            "cannot represent these sections as an unambiguous change")
    return document


@dataclass(frozen=True)
class Prepared:
    path: Path
    data: bytes
    mode: int
    temporary: Temporary


Temporary = dict[Path, tuple[Path, str, bytes | None]]


class MigrationError(ValueError):
    """Keep the original failure and recovery information together for the CLI."""

    def __init__(self, cause, published, rollback_errors, backups, cleanup_errors):
        message = f"migration interrupted: {cause}"
        if rollback_errors:
            message += "; rollback failed: " + "; ".join(
                f"{path}: {error} (backup: {backups[path]})" for path, error in rollback_errors.items())
        super().__init__(message)
        status = "partial" if rollback_errors else "rolled-back" if published else "not-applied"
        self.report = dict(error=message, status=status, published=published, unrestored=list(rollback_errors),
                           rollback_errors=rollback_errors, backups=backups, cleanup_errors=cleanup_errors)


def cleanup_files(specs: Path, temporary: Temporary, retained: dict[str, str]) -> list[dict]:
    """Try every disposable file. A failed cleanup must never replace a publication outcome."""
    errors = []
    for temp, (dest, kind, expected) in temporary.items():
        try:
            if expected is not None:
                require(regular(temp).read_bytes() == expected, "saved file changed; inspect before deleting")
            temp.unlink(missing_ok=True)
        except (OSError, ValueError) as exc:
            path = dest.relative_to(specs).as_posix()
            errors.append(dict(path=path, kind=kind, file=str(temp), error=str(exc)))
            if kind == "backup":
                retained.setdefault(path, str(temp))
    return errors


def stage(path: Path, data: bytes, mode: int, temporary: Temporary, kind: str, directory=None) -> Prepared:
    """Finish writing both versions before the first destination can change."""
    with tempfile.NamedTemporaryFile(dir=directory or path.parent, prefix=".mspx-cases-", delete=False) as f:
        temp = Path(f.name)
        temporary[temp] = path, "incomplete", None
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    temp.chmod(mode)
    temporary[temp] = path, kind, data
    return Prepared(temp, data, mode, temporary)


def check_version(path, data, mode):
    require(regular(path).read_bytes() == data and stat.S_IMODE(path.stat().st_mode) == mode,
            f"{path}: changed during migration")


def replace_file(path: Path, expected: bytes, prepared: Prepared):
    """Verify the displaced version as well as the last pre-write snapshot."""
    check_version(prepared.path, prepared.data, prepared.mode)
    check_version(path, expected, prepared.mode)
    saved = exchange(prepared.path, path)
    _, kind, _ = prepared.temporary.pop(prepared.path)
    try:
        check_version(saved, expected, prepared.mode)
    except (OSError, ValueError) as conflict:
        # A save slipped between the last read and exchange. Restore exactly
        # that save. Keep both versions for the owner if another writer races us.
        try:
            check_version(path, prepared.data, prepared.mode)
            saved = exchange(saved, path)
            check_version(saved, prepared.data, prepared.mode)
        except RecoveryRequired:
            raise
        except (OSError, ValueError) as failure:
            raise RecoveryRequired(path, saved, failure) from conflict
        if kind == "backup":
            raise RecoveryRequired(path, saved, "concurrent save restored during rollback") from conflict
        prepared.temporary[saved] = path, kind, prepared.data
        raise ValueError(f"{path}: changed during migration; concurrent save restored") from conflict
    prepared.temporary[saved] = path, "displaced", expected


def index_digest(work, specs):
    path = work.child(specs, "00-masterspec-index.md")
    return work.digest(regular(path).read_bytes()) if path.exists() else None


def migrate_cases(work, root: Path, selected=(), decisions=None, approval=None) -> dict:
    specs = work.project_directory(root, "specs")
    index_hash = index_digest(work, specs)
    source = read_snapshot(specs)
    index = CaseIndex(source)
    chosen = set(selected)
    names = [name for name in case_paths(source) if not chosen or PurePosixPath(name).stem in chosen]
    slugs = {PurePosixPath(name).stem for name in names}
    require(chosen <= slugs and not slugs & index.duplicates, "unknown or ambiguous case selection")
    choices = mapping(regular(decisions).read_text(encoding="utf-8-sig")) if decisions else {}
    require(choices.keys() <= slugs, "decisions must be keyed by selected case slugs")
    files, replacements, blockers = [], {}, []
    for path in names:
        case = index.case(path)
        entry = dict(path=path, slug=case.slug, revision=case.revision)
        files.append(entry)
        if not case.active:
            require(case.slug not in choices, "cannot migrate deprecated case")
            entry["action"] = "deprecated"
            continue
        try:
            candidate, details = prepare(case, source[path], choices.get(case.slug, {}))
        except ValueError as exc:
            entry.update(action="blocked", issues=[str(exc)])
            blockers.append(path)
            continue
        if candidate == source[path]:
            entry.update(action="review" if case.errors else "current", issues=case.errors, **details)
            continue
        diff = unified_diff(source[path].decode("utf-8").splitlines(), candidate.decode("utf-8").splitlines(),
                            fromfile=path, tofile=path, lineterm="")
        entry.update(action="draft", diff="\n".join(diff), **details)
        replacements[path] = candidate

    proposed = CaseIndex({**source, **replacements})
    for entry in files:
        if entry["action"] == "draft":
            entry["issues"] = proposed.case(entry["path"]).errors
    snapshot_key = {name: work.digest(data) for name, data in source.items()}
    ticket = work.key("cases-v2", os.path.normcase(str(specs)), index_hash, sorted(chosen), snapshot_key,
                      {name: work.digest(data) for name, data in replacements.items()})
    status = "blocked" if blockers else "planned" if replacements else "unchanged"
    report = dict(status=status, files=files, fingerprint=ticket, blocked=blockers, changed=len(replacements),
                  reindex_required=any(index.case(name).status == "actual" for name in replacements),
                  needs_review=[f["slug"] for f in files if f["action"] in ("review", "draft", "blocked")])
    if approval is None:
        return report
    require(approval == ticket, "migration preview changed; inspect the new fingerprint")
    require(not blockers, "resolve blocked cases or select an unambiguous subset with --case")
    if not replacements:
        return report
    return publish(work, root, specs, source, index_hash, replacements, report)


def publish(work, root, specs, source, index_hash, replacements, report):
    """Publish an approved migration under the caller's release lock, with rollback."""
    work.release.require_pre_release(root)

    def before():
        work.release.require_pre_release(root)
        require(read_snapshot(specs) == source and index_digest(work, specs) == index_hash,
                "specifications changed during migration")

    def after():
        require(read_snapshot(specs) == {**source, **replacements} and index_digest(work, specs) == index_hash,
                "specifications changed during migration")

    return dict(report, status="migrated", **publish_files(specs, source, replacements, before, after))


def publish_files(root, source, replacements, before, after, *, staging=None):
    """Run both snapshot guards under the caller's locks and roll back on a failed postcondition."""
    temporary, updates, backups, written = {}, {}, {}, []
    retained = {}
    try:
        for path, data in replacements.items():
            dest = regular(root / path)
            mode = stat.S_IMODE(dest.stat().st_mode)
            # Windows cannot replace a read-only destination or unlink a
            # read-only temporary copy. Leave the user's file attributes alone.
            if os.name == "nt" and not mode & stat.S_IWRITE:
                raise PermissionError(f"{dest}: read-only migration target")
            updates[path] = stage(dest, data, mode, temporary, "draft", staging)
            backups[path] = stage(dest, source[path], mode, temporary, "backup", staging)
        before()
        for path, update in updates.items():
            replace_file(root / path, source[path], update)
            written.append(path)
        after()
    except BaseException as exc:
        failed = {}
        if isinstance(exc, RecoveryRequired):
            name = exc.destination.relative_to(root).as_posix()
            failed[name] = str(exc)
            retained[name] = str(exc.saved)
        for path in reversed(written):
            try:
                replace_file(root / path, replacements[path], backups[path])
            except (OSError, ValueError) as error:
                # Preserve the original for manual recovery if the directory
                # became unwritable or the user edited an already published file.
                retained[path] = str(error.saved if isinstance(error, RecoveryRequired) else backups[path].path)
                failed[path] = str(error)
                if not isinstance(error, RecoveryRequired):
                    temporary.pop(backups[path].path, None)
        warnings = cleanup_files(root, temporary, retained)
        if failed or warnings:
            raise MigrationError(exc, written, failed, retained, warnings) from exc
        raise
    warnings = cleanup_files(root, temporary, retained)
    return dict(published=written, backups=retained, cleanup_errors=warnings)
