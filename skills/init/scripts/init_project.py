"""Install the packaged MasterSpec OpenSpec schema in a local planning project."""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import tempfile
from pathlib import Path

import yaml


SCHEMA = "masterspec-v4"
ASSETS = Path(__file__).resolve().parents[1] / "assets"
# Exact shipped masterspec-v4 revisions, with LF line endings.
PREVIOUS_SCHEMAS = {
    "1a8fcb632b8bc0a510649da4b0d7e90113a281362e5740e0fe7f39ca25d2df37",  # MasterSpec 4.3
    "56e4f820168d75f267256fb0dc296c15bc90388b15d31bf96c53485e8a4ae449",  # before feature-branch RED
    "d47feebf3d5c767f0bf6da41fd322f757da51d3df29b9ab7f7ee01870df40ac8",  # before test-plan
    "a0daa7e7cc6d191c62e9008506624146d5517bc25932e743cb87e4615bc2fc8f",  # before summary
    "c9ab31c72ec1648fc0407068f4c57ad137c932ac22ccf132b39f9b2f21b790cd",  # standalone summary preview
}
PREVIOUS_CONFIGS = {
    "ecd884847cd5586c91f75c519c004430b3376e2cd20d40bc6eeedec5355165ac",  # MasterSpec 4.3
    "43477a82520e4257b07695fdffc681d1095fe3cd137370a01e98c8b767bfad84",  # standalone summary preview
}


def checked(root: Path, path: Path) -> Path:
    """Reject symlinks/junctions, including dangling links, on a destination path."""
    rel = path.relative_to(root)
    current = root
    for part in rel.parts:
        current = current / part
        if current.is_symlink() or current.resolve() != current:
            raise ValueError(f"linked project path: {rel.as_posix()}")
    return path


def config_edit(raw: bytes) -> tuple[bytes, bool]:
    """Splice just the scalar, preserving comments, newline style, BOM and other fields."""
    source = raw.decode("utf-8")
    node = yaml.compose(source, Loader=yaml.SafeLoader)
    parsed = yaml.safe_load(source)
    if node is not None and not isinstance(node, yaml.MappingNode):
        raise ValueError("OpenSpec config must contain a YAML mapping")
    parsed = parsed or {}
    if "store" in parsed:
        raise ValueError("select the planning store directory itself; this config is a store pointer")
    fields = {}
    for key, value in node.value if node else []:
        if not isinstance(key, yaml.ScalarNode) or key.value in fields:
            raise ValueError("OpenSpec config must have unique scalar keys")
        fields[key.value] = value

    if parsed.get("schema") == SCHEMA:
        return raw, False
    schema_node = fields.get("schema")
    has_schema = "schema" in parsed
    if schema_node is not None:
        if not isinstance(schema_node, yaml.ScalarNode):
            raise ValueError("review non-scalar 'schema' value in the project config")
        start = schema_node.start_mark.index
        end = schema_node.end_mark.index
        changed = source[:start] + SCHEMA + source[end:]
    elif node and node.flow_style:
        pos = node.start_mark.index + 1
        entry = f"schema: {SCHEMA}" + (", " if fields else "")
        changed = source[:pos] + entry + source[pos:]
    else:
        # Insert before the first field and preserve document delimiters, BOM and comments.
        anchor = node.start_mark.index if node else len(source)
        newline = "\r\n" if "\r\n" in source else "\n"
        prefix = source[:anchor]
        if prefix and not prefix.endswith(("\n", "\r", "\ufeff")):
            prefix += newline
        indent = " " * node.start_mark.column if node else ""
        changed = prefix + f"schema: {SCHEMA}" + newline + indent + source[anchor:]

    if yaml.safe_load(changed) != {**parsed, "schema": SCHEMA}:
        raise ValueError("review YAML aliases or document markers before changing the default schema")
    return changed.encode("utf-8"), has_schema


def unpinned_changes(project: Path, changes: Path) -> dict[str, str]:
    """Find active changes the native CLI might reinterpret via the project default."""
    result = {}
    if changes.is_dir():
        for change in sorted(changes.iterdir()):
            if change.name == "archive" or change.name.startswith(".") or not change.is_dir():
                continue
            try:
                meta = checked(project, change / ".openspec.yaml")
                if not meta.is_file():
                    result[change.name] = "No .openspec.yaml; native OpenSpec uses the project default"
                    continue
                fields = yaml.safe_load(meta.read_bytes())
                schema = fields.get("schema") if isinstance(fields, dict) else None
                if not isinstance(schema, str) or not schema.strip():
                    result[change.name] = ".openspec.yaml does not select a schema; native status may reject it"
            except (OSError, ValueError, yaml.YAMLError):
                result[change.name] = "Cannot read a local schema from .openspec.yaml"
    return result


def install(project: Path, adopt_schema: bool = False, dry_run: bool = False) -> dict:
    project = project.resolve(strict=True)
    if not project.is_dir():
        raise ValueError("expected a project directory")
    home = project / "openspec"
    folders = [home, home / "specs", home / "changes", home / "schemas"]
    for folder in folders:
        checked(project, folder)
        if folder.exists() and not folder.is_dir():
            raise ValueError(f"expected a directory: {folder}")
    yaml_path = checked(project, home / "config.yaml")
    yml_path = checked(project, home / "config.yml")
    cfg = yaml_path if yaml_path.exists() or not yml_path.exists() else yml_path
    target = home / "schemas" / SCHEMA
    source = ASSETS / SCHEMA
    if not (source / "schema.yaml").is_file():
        raise ValueError("missing masterspec-v4 schema in installed extension")
    conflicts = []
    additions = {}
    upgrades = {}
    for origin in sorted(source.rglob("*")):
        if origin.is_dir():
            continue
        dst = checked(project, target / origin.relative_to(source))
        for directory in dst.parents:
            if directory == project:
                break
            if directory.exists() and not directory.is_dir():
                raise ValueError(f"expected a directory: {directory}")
        content = origin.read_bytes()
        if not dst.exists():
            additions[dst] = content
        elif not dst.is_file():
            conflicts.append(f"local schema differs: {dst.relative_to(project).as_posix()}")
        else:
            local = dst.read_bytes()
            if local.splitlines() == content.splitlines():
                continue
            if (dst == target / "schema.yaml" and
                    hashlib.sha256(local.replace(b"\r\n", b"\n")).hexdigest() in PREVIOUS_SCHEMAS):
                newline = b"\r\n" if b"\r\n" in local else b"\n"
                upgrades[dst] = (local, content.replace(b"\r\n", b"\n").replace(b"\n", newline))
            else:
                conflicts.append(f"local schema differs: {dst.relative_to(project).as_posix()}")
    previous = cfg.read_bytes() if cfg.exists() else None
    content, needs_consent = config_edit(previous) if previous is not None else (
        (ASSETS / "config.yaml").read_bytes(), False)
    schema_change = previous != content
    # Refresh the model instructions only when the project retained our exact default.
    if previous and hashlib.sha256(previous.replace(b"\r\n", b"\n")).hexdigest() in PREVIOUS_CONFIGS:
        newline = b"\r\n" if b"\r\n" in previous else b"\n"
        content = (ASSETS / "config.yaml").read_bytes().replace(b"\r\n", b"\n").replace(b"\n", newline)
    config_change = previous != content
    unpinned = unpinned_changes(project, home / "changes")
    if needs_consent and not adopt_schema:
        conflicts.append("project already selects another schema; review diff and use --adopt-schema")
    elif unpinned and schema_change and not adopt_schema:
        conflicts.append("the new default may affect unpinned active changes; review names and use --adopt-schema")
    # Include only changed lines, so unrelated project settings do not end up in logs.
    diff = list(difflib.unified_diff(
        (previous or b"").decode("utf-8").splitlines(), content.decode("utf-8").splitlines(),
        fromfile=cfg.name, tofile=cfg.name, n=0, lineterm=""
    )) if config_change else []

    changed_dirs = [folder for folder in folders if not folder.is_dir()]
    result = {
        "schema": SCHEMA, "config": cfg.relative_to(project).as_posix(),
        "directories": [d.relative_to(project).as_posix() for d in changed_dirs],
        "add": [p.relative_to(project).as_posix() for p in additions],
        "upgrade": [p.relative_to(project).as_posix() for p in upgrades],
        "config_diff": diff, "conflicts": conflicts, "unpinned_changes": unpinned,
        "status": "unchanged",
    }
    if conflicts:
        result["status"] = "conflict"
        return result
    if not additions and not upgrades and not config_change and not changed_dirs:
        return result
    if dry_run:
        result["status"] = "planned"
        return result

    # Install the complete schema before selecting it. An interrupted run can fill missing assets.
    for folder in changed_dirs:
        folder.mkdir(parents=True, exist_ok=True)
    for dst, data in additions.items():
        dst.parent.mkdir(parents=True, exist_ok=True)
        install_file(dst, data, None)
    for dst, (before, data) in upgrades.items():
        install_file(dst, data, before)
    if config_change:
        install_file(cfg, content, previous)
    result["status"] = "installed"
    return result


def install_file(dst: Path, content: bytes, before: bytes | None) -> None:
    """Publish only fully written files; refuse to replace a concurrent local edit."""
    fd, name = tempfile.mkstemp(dir=dst.parent, prefix=".mspx-init-")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(content)
        if before is None:
            try:
                os.link(name, dst)
            except FileExistsError:
                if dst.is_symlink() or dst.read_bytes() != content:
                    raise ValueError(f"file appeared during init: {dst}")
        elif dst.is_symlink() or dst.read_bytes() != before:
            raise ValueError(f"file changed during init: {dst}")
        else:
            os.chmod(name, dst.stat().st_mode)
            os.replace(name, dst)
    finally:
        Path(name).unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--adopt-schema", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        result = install(args.project, args.adopt_schema, args.dry_run)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        result = {"status": "conflict", "conflicts": [str(exc)]}
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 2 if result["status"] == "conflict" else 0


if __name__ == "__main__":
    raise SystemExit(main())
