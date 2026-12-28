#!/usr/bin/env python3
"""Check the write scope of an evolve/spec-only change.

This is a structural gate, not a YAML validator or semantic layer review. It
checks declared targets, diff targets and the new/ inventory. Code instructions
hidden in otherwise allowed prose still require the review in layer-discipline.md.
Legacy/general changes are outside this command's contract.
Existing factory and staging directories need only the standard library. A
Git-omitted factory also requires the installed project's YAML configuration.
"""

from __future__ import annotations

import argparse
import re
import stat
import subprocess
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath


LAYERS = {"01-requirements", "02-specifications", "04-decisions"}
SERVICE_NAMES = {"test-plan.md", "design.md", "tasks.md", "summary.md", "03-codemap"}
CODE_TYPES = {"repo-map", "component-map", "cmap", "scenario-trace", "trace", "data-map", "dmap"}
SIDECAR_TYPES = {"api", "data-schema", "data", "scenario", "scn", "algorithm", "alg",
                 "component-diagram", "cd"}
FIELDS = {"type", "slug", "sidecar", "sidecar_format", "block", "scope"}
ROUTING_REGISTRY = Path(__file__).resolve().parents[1] / "references" / "artifact-routing.md"
PROJECT_SCHEMA = "masterspec-v4"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def safe_path(path: Path) -> Path:
    """Reject links/junctions before resolving, including a linked root itself."""
    path = path.absolute()
    for part in (path, *path.parents):
        require(not part.is_symlink() and not getattr(part, "is_junction", lambda: False)(),
                f"symlink/junction input is unsupported: {part}")
        if part.exists():
            require(not (getattr(part.lstat(), "st_file_attributes", 0) &
                         getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)),
                    f"symlink/junction input is unsupported: {part}")
    return path.resolve()


def require_project_schema(root: Path) -> None:
    """Read the installed project's YAML only when its configuration is required."""
    config = safe_path(root / "openspec/config.yaml")
    if not config.exists():
        config = safe_path(root / "openspec/config.yml")
    require(config.is_file(), "Run /mspx-init first")
    try:
        import yaml
    except ImportError as exc:
        raise ValueError("Use the MasterSpec Python environment with PyYAML to check project configuration") from exc
    try:
        data = yaml.safe_load(config.read_bytes())
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid project configuration in {config}: {exc}") from exc
    require(isinstance(data, dict) and data.get("schema") == PROJECT_SCHEMA, "Run /mspx-init first")
    require(safe_path(root / "openspec/schemas" / PROJECT_SCHEMA / "schema.yaml").is_file(),
            "Missing project schema; run /mspx-init")


def project_directory(root: Path, name: str) -> Path:
    """Git omits empty specs/changes directories in a fresh working tree."""
    require(name in {"specs", "changes"}, f"Unknown OpenSpec directory: {name}")
    path = safe_path(root / "openspec" / name)
    if not path.is_dir():
        require(not path.exists(), f"Expected a directory: {path}")
        require_project_schema(root)
        tracked = subprocess.run(["git", "-C", str(root), "ls-files", "--with-tree=HEAD", "--", f"openspec/{name}"],
                                 capture_output=True)
        require(tracked.returncode == 0, tracked.stderr.decode(errors="replace").strip() or "git failed")
        require(not tracked.stdout, f"Restore missing tracked files under openspec/{name}")
    return path


def literal(value: str) -> str:
    value = value.strip()
    if value.startswith("`") and value.endswith("`"):
        value = value[1:-1]
    require(bool(value) and "`" not in value, f"invalid literal: {value!r}")
    return value


def relative_path(value: str) -> PurePosixPath:
    """Reject escape paths and Windows aliases even when running on POSIX."""
    value = literal(value)
    windows = PureWindowsPath(value)
    require(not windows.drive and not windows.root, f"absolute/drive path: {value}")
    parts = value.replace("\\", "/").split("/")
    for index, part in enumerate(parts, start=1):
        if part in {"", ".", ".."}:
            reason = repr(part)
            if not part:
                reason = "empty (trailing separator)" if index == len(parts) else "empty (repeated separator)"
            raise ValueError(f"non-canonical path: {value!r}, segment {index} is {reason}; "
                             "use a relative path with one name per segment")
        require(not any(ord(c) < 32 or c in '<>:"|?*' for c in part), f"unsafe path: {value!r}, segment {part!r}")
        require(part == part.rstrip(" ."), f"Windows path alias: {value!r}, segment {part!r}")
        require(not re.fullmatch(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?", part),
                f"Windows reserved path: {value!r}, segment {part!r}")
    return PurePosixPath(*parts)


def target_path(value: str) -> PurePosixPath:
    path = relative_path(value)
    require(path.as_posix() == "00-glossary.md" or
            (len(path.parts) > 1 and path.parts[0] in LAYERS),
            f"target outside spec-only scope: {value}")
    require(not any(part.lower() in SERVICE_NAMES for part in path.parts),
            f"implementation target is forbidden: {value}")
    return path


def bounded_file(root: Path, path: PurePosixPath, *, target: bool = False) -> Path:
    candidate = root.joinpath(*path.parts)
    resolved = candidate.resolve()
    require(resolved.is_relative_to(root.resolve()), f"resolved path escapes root: {candidate}")
    if target:
        target_path(resolved.relative_to(root.resolve()).as_posix())
    return candidate


INLINE_MARKER = re.compile(r"\\[\\`<]|`+|<!--")


def _strip_comments(line: str, in_comment: bool) -> tuple[str, bool]:
    """Keep inline code verbatim. Only a block comment may span paragraphs."""
    if not in_comment and "<!--" not in line:
        return line, False
    parts = []
    start = cursor = 0
    while True:
        if in_comment:
            end = line.find("-->", cursor)
            if end < 0:
                require(cursor == 0 or re.fullmatch(r" {0,3}<!--", line[:cursor]),
                        "ambiguous multiline HTML comment: put <!-- on a separate line")
                return "".join(parts), True
            start = cursor = end + 3
            in_comment = False
        token = INLINE_MARKER.search(line, cursor)
        if not token:
            return "".join(parts) + line[start:], False
        cursor = token.end()
        if token[0] == "<!--":
            parts.append(line[start:token.start()])
            in_comment = True
        elif token[0][0] == "`":
            # A code span ends on a run of exactly the opening length.
            close = re.compile(r"(?<!`)" + token[0] + r"(?!`)").search(line, cursor)
            if close:
                cursor = close.end()


def visible_lines(text: str) -> tuple[list[str], list[str]]:
    """Keep line numbers/content while hiding headings inside examples/comments."""
    original = text.splitlines()
    visible = []
    fence = None
    comment = False
    for line in original:
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            visible.append("")
        elif not comment and marker and (marker[1][0] == "~" or "`" not in marker[2]):
            fence = marker[1]
            visible.append("")
        else:
            line, comment = _strip_comments(line, comment)
            visible.append(line)
    require(not comment, "unterminated HTML comment")
    require(fence is None, "unterminated code fence")
    return original, visible


def markdown_lines(text: str) -> list[str]:
    return visible_lines(text)[1]


def section(lines: list[str], number: str, level: int) -> list[str]:
    pattern = re.compile(rf"^{'#' * level}\s+{re.escape(number)}(?:\.|\s|$)")
    starts = [i for i, line in enumerate(lines) if pattern.match(line)]
    require(len(starts) == 1, f"expected exactly one section {number}")
    start = starts[0] + 1
    end = next((i for i in range(start, len(lines))
                if re.match(rf"^#{{1,{level}}}\s", lines[i])), len(lines))
    return lines[start:end]


def declarations(lines: list[str], number: str,
                 errors: list[str] | None = None) -> list[tuple[str, str, PurePosixPath]]:
    rows = []
    header_seen = separator_seen = False
    for line in section(section(lines, "2", 2), number, 3):
        stripped = line.strip()
        if not stripped or stripped in {"Нет изменений.", "---"}:
            continue
        require(stripped.startswith("|") and stripped.endswith("|"),
                f"section {number}: expected canonical declaration table, got {stripped!r}")
        # Escaped pipes can occur in the description, never in target fields.
        cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", stripped)[1:-1]]
        if not header_seen:
            require(len(cells) in {5, 6} and cells[:3] == ["#", "Тип", "Slug"]
                    and cells[3].startswith("Путь"), f"section {number}: malformed table header")
            width = len(cells)
            header_seen = True
            continue
        require(len(cells) == width, f"section {number}: malformed table row")
        if not separator_seen:
            require(all(re.fullmatch(r":?-+:?", cell) for cell in cells),
                    f"section {number}: missing table separator")
            separator_seen = True
            continue
        if not any(cells):  # Empty row supplied by tpl-change.md.
            continue
        try:
            require(all(cells[:4]), f"section {number}: incomplete declaration")
            kind, slug = literal(cells[1]), literal(cells[2])
            require(re.fullmatch(r"[a-z][a-z0-9-]*", kind) is not None and
                    (number == "2.3" or kind not in CODE_TYPES),
                    f"section {number}: invalid/spec-external type {kind!r}; "
                    f"choose a specification type from {ROUTING_REGISTRY}")
            require(re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug) is not None,
                    f"section {number}: invalid slug {slug!r}")
            rows.append((kind, slug, target_path(cells[3])))
        except ValueError as exc:
            if errors is None:
                raise
            errors.append(f"section {number}, row {cells[0]}: {exc}")
    require(not header_seen or separator_seen, f"section {number}: unfinished table")
    return rows


def frontmatter(path: Path, *, optional: bool = False, data: bytes | None = None) -> dict[str, str] | None:
    """Read only scope fields in the canonical flat-scalar YAML form.

    This deliberately rejects aliases, merges and complex/quoted keys instead of
    guessing their meaning without a YAML dependency. Other field values are not
    validated here; the normal artifact validators remain required.
    """
    raw = path.read_bytes() if data is None else data
    if optional:
        # REMOVED may name plain text or binary files, without a companion.
        # Decide "has frontmatter" exactly like the reader in merge-workflow.md:
        # decode as UTF-8 and look at the first str.splitlines() line. No byte
        # heuristics (NUL is valid UTF-8): any file the workflow reader can parse
        # must be seen as frontmatter here too, or a CR-only or NUL-padded file
        # would pass the gate as plain text and still yield a sidecar at removal.
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            require(not raw.removeprefix(b"\xef\xbb\xbf").startswith(b"---"),
                    f"{path}: frontmatter is not valid UTF-8")
            return None
        lines = text.splitlines()
        if not lines or lines[0] != "---":
            return None
    else:
        lines = raw.decode("utf-8-sig").splitlines()
    require(bool(lines) and lines[0] == "---", f"{path}: missing frontmatter")
    require("---" in lines[1:], f"{path}: unterminated frontmatter")
    result = {}
    seen_keys = set()
    in_provenance_list = False
    for line in lines[1:lines[1:].index("---") + 1]:
        if not line.strip() or line.lstrip().startswith("#") or line[0].isspace():
            continue
        # YAML permits a block sequence immediately below its key without indentation.
        # Source entries do not participate in scope or sidecar routing.
        if in_provenance_list and re.match(r"^-(?:[ \t]|$)", line):
            continue
        match = re.fullmatch(r"([a-z][a-z0-9_-]*):(?:\s+(.*))?", line)
        require(match is not None, f"{path}: unsupported frontmatter key declaration: {line!r}")
        key, value = match[1], (match[2] or "").strip()
        in_provenance_list = key == "provenance" and (not value or value.startswith("#"))
        if key in FIELDS or key == "provenance":
            require(key not in seen_keys, f"{path}: duplicate {key}")
            seen_keys.add(key)
        if key == "schema" and (not value or value.startswith("{")):
            require(key not in result, f"{path}: duplicate schema")
            result[key] = value
            continue
        if key not in FIELDS:
            continue
        scalar = re.fullmatch(r'''(?:"([^"\\]*)"|'([^']*)'|([^\s'"\[\]{}&*!|>#]+))(?:\s+#.*)?''', value)
        require(scalar is not None, f"{path}: {key} must be a plain or simply quoted scalar")
        result[key] = next(item for item in scalar.groups() if item is not None)
    if result.get("type") not in {"api", "data", "data-schema"}:
        result.pop("schema", None)
    return result


def sidecar(metadata: dict[str, str], slug: str, *, removing: bool = False) -> str | None:
    require("schema" not in metadata,
            f"{slug}: legacy schema declaration; run /mspx-release preflight and preview migrate-sidecar")
    if "sidecar" not in metadata:
        require(removing or "sidecar_format" not in metadata, f"{slug}: sidecar_format without sidecar")
        return None
    if not removing:
        require(metadata.get("type") in SIDECAR_TYPES, f"{slug}: type cannot own a machine sidecar")
        require(bool(metadata.get("sidecar_format")), f"{slug}: missing sidecar_format")
    path = relative_path(metadata["sidecar"])
    require(len(path.parts) == 1 and path.name.startswith(slug + ".") and path.suffix != ".md",
            f"{slug}: sidecar must be a local basename sharing the companion slug")
    return path.name


def routing_types() -> tuple[dict[str, str], dict[str, list[str]]]:
    """Use the existing routing registry rather than a second artifact-type list."""
    aliases = {}
    routes: dict[str, list[str]] = {}
    for line in ROUTING_REGISTRY.read_text(encoding="utf-8-sig").splitlines():
        cells = line.strip().strip("|").split("|")
        if not line.startswith("|") or len(cells) != 4:
            continue
        names = re.findall(r"`([a-z][a-z0-9-]*)`", cells[0])
        for name in names:
            if name not in CODE_TYPES and name != "masterspec-index":
                aliases[name] = names[0]
                routes.setdefault(name, []).append(cells[2].strip().strip("`"))
    require(bool(aliases), "cannot read artifact type aliases from routing registry")
    return aliases, routes


def diff_field(line: str) -> tuple[str, str]:
    """Read a §4 field, allowing bold labels on either side of the colon."""
    label, colon, value = line.strip().removeprefix("- ").partition(":")
    if not colon:
        return "", ""
    if label.startswith("**"):
        if label.endswith("**"):       # **Файл**: value
            label = label[2:-2]
        elif value.startswith("**"):   # **Файл:** value
            label, value = label[2:], value[2:]
    return label, value.strip()


def modified_targets(lines: list[str]) -> set[PurePosixPath]:
    diff_targets = []
    block_files = None
    for line in section(lines, "4", 2):
        if re.match(r"^#{3,4}\s+4\.\d+(?:\.|\s|$)", line):
            require(block_files is None or block_files == 1,
                    "every section 4 diff block must declare one Файл target")
            block_files = 0
        field, value = diff_field(line)
        if field == "Файл":
            require(block_files is not None, "Файл target outside a section 4 diff block")
            block_files += 1
            diff_targets.append(target_path(value))
    require(block_files is None or block_files == 1,
            "every section 4 diff block must declare one Файл target")
    return set(diff_targets)


def check(change_dir: Path, factory: Path | None = None, *, snapshot: dict[Path, bytes] | None = None) -> None:
    def read(path: Path) -> bytes:
        if snapshot is None:
            return path.read_bytes()
        require(path in snapshot, f"missing review input: {path}")
        return snapshot[path]

    change_dir = change_dir.resolve()
    openspec = change_dir.parent.parent
    if factory is None:
        require(change_dir.parent.name == "changes" and openspec.name == "openspec",
                "expected openspec/changes/<name>; pass --factory for a staging directory")
        factory = openspec / "specs"
    if not factory.is_dir():
        require(change_dir.parent.name == "changes" and openspec.name == "openspec" and
                safe_path(factory) == openspec / "specs", f"missing specification directory: {factory}")
        factory = project_directory(openspec.parent, "specs")
    factory = factory.resolve()
    change_file = bounded_file(change_dir, PurePosixPath("change.md"))
    lines = markdown_lines(read(change_file).decode("utf-8-sig"))
    scope = [line for line in lines if re.match(r"^>\s*\*\*Область\*\*:", line)]
    require(len(scope) == 1 and re.fullmatch(r">\s*\*\*Область\*\*:\s*spec-only\s*", scope[0]) is not None,
            "expected one '> **Область**: spec-only' marker; general changes use their own workflow")
    errors = []
    groups = {}
    for name, number in (("MODIFIED", "2.1"), ("ADDED", "2.2"), ("REMOVED", "2.3")):
        try:
            groups[name] = declarations(lines, number, errors)
        except ValueError as exc:
            errors.append(str(exc))
    aliases, routes = routing_types()
    targets = [path for rows in groups.values() for _, _, path in rows]
    if not errors and not targets:
        errors.append("no declared changes")
    if len({path.as_posix().casefold() for path in targets}) != len(targets):
        errors.append("duplicate/conflicting target declarations")
    try:
        diffs = modified_targets(lines)
        if not errors and diffs != {path for _, _, path in groups["MODIFIED"] if path.suffix == ".md"}:
            errors.append("section 4 targets must match MODIFIED Markdown declarations")
    except ValueError as exc:
        errors.append(str(exc))

    expected_new: set[str] = set()
    new_dir = bounded_file(change_dir, PurePosixPath("new"))

    def reserve_new(name: str) -> Path:
        require(name.casefold() not in {item.casefold() for item in expected_new},
                f"colliding new/ filename: {name}")
        expected_new.add(name)
        return bounded_file(new_dir, PurePosixPath(name))

    def check_row(operation: str, kind: str, slug: str, path: PurePosixPath) -> None:
        target = bounded_file(factory, path, target=True)
        require(operation == "REMOVED" or kind in aliases,
                f"unknown or non-specification artifact type: {kind}; "
                f"choose a specification type from {ROUTING_REGISTRY}")
        if operation == "REMOVED":
            source = target
            require(source.is_file(), f"missing REMOVED artifact: {source}")
            if path.suffix == ".md" or kind not in aliases:
                metadata = frontmatter(source, optional=True, data=read(source))
                if metadata is not None:
                    require(metadata.get("slug") == slug,
                            f"{source}: companion slug does not match spec-only declaration")
                    if kind in aliases:
                        require(aliases.get(metadata.get("type")) == aliases[kind],
                                f"{source}: companion type does not match spec-only declaration")
                    machine = sidecar(metadata, slug, removing=True)
                    if machine:
                        require(path.suffix == ".md",
                                f"{source}: sidecar pair removal is supported only for .md companions")
                        bounded_file(factory, target_path(str(path.parent / machine)), target=True)
                return
            # A registered machine sidecar still has to match its companion.
        if operation == "ADDED":
            require(not target.exists(), f"ADDED target already exists: {path}")
        if path.suffix == ".md":
            require(path.name == slug + ".md" or path.as_posix() == "00-glossary.md",
                    f"filename must match slug: {path}")
            source = reserve_new(path.name) if operation == "ADDED" else target
            require(source.is_file(), f"missing {operation} artifact: {source}")
            if path.as_posix() == "00-glossary.md":
                require(kind == "glossary", "00-glossary.md requires glossary type")
                return  # Singleton glossary has no mandatory frontmatter.
            metadata = frontmatter(source, data=read(source))
            require(metadata.get("slug") == slug and
                    aliases.get(metadata.get("type")) == aliases[kind],
                    f"{source}: companion slug/type does not match spec-only declaration")
            if "block" in metadata:
                require(len(relative_path(metadata["block"]).parts) == 1,
                        f"{source}: block must be a local directory name")
            if metadata.get("type") == "api":
                require(metadata.get("scope") in {"internal", "external"},
                        f"{source}: API scope must be internal or external")
            if operation == "ADDED" and aliases[kind] != "decision-record":
                # apply-change routes new artifacts by metadata. The declared
                # path must equal that destination, including scope/block.
                expected = []
                for route in routes[kind]:
                    if aliases[kind] == "api" and not route.endswith(metadata["scope"] + "/"):
                        continue
                    block = metadata.get("block", "")
                    route = route.replace("[<block>/]", block + "/" if block else "")
                    destination = route if route.endswith(".md") else route + path.name
                    expected.append(target_path(destination))
                require(path in expected, f"{source}: declared target does not match metadata routing")
            machine = sidecar(metadata, slug)
            if machine:
                machine_target = bounded_file(factory, target_path(str(path.parent / machine)), target=True)
                if operation == "ADDED":
                    require(not machine_target.exists(), f"ADDED sidecar already exists: {machine_target}")
                    reserve_new(machine)
        else:
            require(operation != "ADDED", "ADDED machine sidecar must be declared by its Markdown companion")
            companion = bounded_file(factory, path.parent / (slug + ".md"), target=True)
            metadata = frontmatter(companion, data=read(companion))
            require(metadata.get("slug") == slug and
                    aliases.get(metadata.get("type")) == aliases[kind] and
                    sidecar(metadata, slug, removing=operation == "REMOVED") == path.name,
                    f"{path}: target is not the companion's declared sidecar")
            require(target.is_file(), f"missing existing sidecar: {path}")
            if operation == "MODIFIED":
                reserve_new(path.name)

    for operation, rows in groups.items():
        for kind, slug, path in rows:
            try:
                check_row(operation, kind, slug, path)
            except (ValueError, OSError) as exc:
                errors.append(f"{path}: {exc}")
    if errors:
        # Rows that fail early may not have provided a complete new/ inventory.
        raise ValueError("\nBLOCKER: ".join(errors))

    listed_new: set[str] = set()
    for line in section(lines, "5", 2):
        if not line.strip() or line.strip() in {"Нет изменений.", "---"}:
            continue
        item = re.fullmatch(r"\s*-\s+(?:\([^\n)]+\)\s+)?(?:`([^`]+)`|(\S+))(?:\s+.*)?", line)
        require(item is not None, f"section 5: expected '- `new/<basename>` — purpose', got {line!r}")
        path = relative_path(item[1] or item[2])
        require(len(path.parts) == 2 and path.parts[0] == "new", f"section 5: invalid staging path {path}")
        require(path.name not in listed_new, f"section 5: duplicate staging file {path}")
        listed_new.add(path.name)
    require(listed_new == expected_new,
            f"section 5 must list every declared new/ file (including sidecar replacements); "
            f"missing={sorted(expected_new - listed_new)}, undeclared={sorted(listed_new - expected_new)}")

    actual_new: set[str] = set()
    if new_dir.exists():
        require(new_dir.is_dir(), "new/ must be a directory")
        for entry in new_dir.iterdir():
            relative_path(entry.name)
            bounded_file(new_dir, PurePosixPath(entry.name))
            require(entry.is_file() and not entry.is_symlink(), f"new/ only accepts regular files: {entry}")
            actual_new.add(entry.name)
    require(actual_new == expected_new,
            f"new/ inventory mismatch; missing={sorted(expected_new - actual_new)}, "
            f"undeclared={sorted(actual_new - expected_new)}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("change_dir", type=Path, help="MasterSpec change directory containing change.md")
    parser.add_argument("--factory", type=Path,
                        help="specification root (default: openspec/specs)")
    args = parser.parse_args()
    try:
        check(args.change_dir, args.factory)
    except (OSError, ValueError) as exc:
        print(f"BLOCKER: {exc}", file=sys.stderr)
        return 1
    print("PASS: spec-only path scope and new/ declarations; semantic layer review still required.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
