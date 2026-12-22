"""Build a reproducible GigaCode extension ZIP from the distributable files."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import zipfile

import yaml


ROOT = Path(__file__).resolve().parents[1]
DOCS = ("gigacode-extension.json", "GIGACODE.md", "README.md", "PLAYBOOK.md", "CHANGELOG.md", "masterspec.png")
INTERNAL_SKILLS = {"masterspec", "gen"}
IGNORED_DIRECTORIES = {".git", "__pycache__", ".pytest_cache", ".venv"}
VERBATIM = "skills/masterspec/scripts/schemas/"


def metadata(path):
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---\n") or "\n---\n" not in text[4:]:
        raise ValueError(f"Missing YAML front matter in {path}")
    fields = yaml.safe_load(text[4:].split("\n---\n", 1)[0])
    if not isinstance(fields, dict) or not fields.get("description"):
        raise ValueError(f"Missing description in {path}")
    return fields, text.split("\n---\n", 1)[1]


def inventory(root):
    manifest = json.loads((root / "gigacode-extension.json").read_text(encoding="utf-8"))
    namespace = manifest["name"]
    if namespace != "mspx":
        raise ValueError(f"Expected extension namespace mspx, got {namespace!r}")
    if (manifest["skills"], manifest["commands"], manifest["contextFileName"]) != ("skills", "commands", "GIGACODE.md"):
        raise ValueError("Manifest must reference the installed skills, commands and context")
    commands = {p.stem: p for p in (root / "commands").glob("*.md")}
    skills = {p.name for p in (root / "skills").iterdir() if p.is_dir()}
    if missing := INTERNAL_SKILLS - skills:
        raise ValueError(f"Missing internal skills: {sorted(missing)}")
    expected_commands = {f"{namespace}-{name}" for name in skills - INTERNAL_SKILLS}
    if set(commands) != expected_commands:
        raise ValueError(f"Unexpected command/skill difference: {sorted(set(commands) ^ expected_commands)}")
    for name in sorted(skills):
        if not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", name) or name.startswith(namespace + "-"):
            raise ValueError(f"Expected an unprefixed local skill name, got {name!r}")
        fields, _ = metadata(root / "skills" / name / "SKILL.md")
        if fields.get("name") != name:
            raise ValueError(f"Skill name differs from its directory: {name}")
        if name not in INTERNAL_SKILLS:
            command = f"{namespace}-{name}"
            _, body = metadata(commands[command])
            targets = set(re.findall(r"`([a-z][a-z0-9-]*:[a-z][a-z0-9-]*)`", body))
            if targets != {f"{namespace}:{name}"}:
                raise ValueError(f"Command /{command} must delegate to {namespace}:{name}")

    paths = [root / name for name in DOCS]
    for folder in ("skills", "commands"):
        for path in (root / folder).rglob("*"):
            if IGNORED_DIRECTORIES.intersection(path.relative_to(root).parts) or path.suffix in {".pyc", ".pyo"}:
                continue
            if path.is_symlink() or getattr(path.stat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError(f"Redirected path in extension: {path}")
            if path.is_file():
                paths.append(path)
    return manifest, sorted(paths, key=lambda p: p.relative_to(root).as_posix())


def payload(root, paths):
    """Describe the installed bytes and file modes independently of the ZIP compressor."""
    for path in paths:
        name = path.relative_to(root).as_posix()
        data = path.read_bytes()
        if not name.startswith(VERBATIM) and path.suffix.lower() in {".md", ".txt", ".sh", ".py", ".yaml", ".yml", ".json"}:
            data = data.replace(b"\r\n", b"\n")
        mode = 0o755 if path.suffix == ".sh" else 0o644
        yield name, data, stat.S_IFREG | mode


def build(root, output=None):
    manifest, paths = inventory(root)
    output = output or root / "dist" / f"{manifest['name']}-{manifest['version']}.zip"
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".zip", delete=False) as tmp:
        temp_path = Path(tmp.name)
    try:
        with zipfile.ZipFile(temp_path, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            for name, data, mode in payload(root, paths):
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = mode << 16
                bundle.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        os.replace(temp_path, output)
    finally:
        temp_path.unlink(missing_ok=True)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    path = build(ROOT, args.output)
    print(f"{path}  SHA256={hashlib.sha256(path.read_bytes()).hexdigest()}")
