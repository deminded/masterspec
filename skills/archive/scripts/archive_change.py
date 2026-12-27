"""Archive one certified v4 change and finish an interrupted rename on retry."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import tempfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "masterspec/scripts"))
import workflow

RECEIPT = ".mspx-archive.json"
ARCHIVED = "Архивировано"
LOCAL_RESEARCH = {".research", ".research-notes.md"}


def archived_content(content: bytes) -> bytes:
    text = content.decode("utf-8")
    pattern = r"(?m)^(>[ \t]*\*\*Статус\*\*:[ \t]*)Реализовано([ \t]*\r?)$"
    text, count = re.subn(pattern, lambda m: m[1] + ARCHIVED + m[2], text)
    workflow.ensure(count == 1, "Expected exactly one completed change status")
    header = re.match(r"^(?:\ufeff)?---\r?\n(.*?)\r?\n---(?:\r?\n|$)", text, re.S)
    if header:
        new = re.sub(r"(?m)^(status:[ \t]*)[^\r\n#]+?([ \t]*(?:#.*)?\r?)$",
                     lambda m: m[1] + ARCHIVED + m[2], header[1])
        text = text[:header.start(1)] + new + text[header.end(1):]
    return text.encode("utf-8")


def evidence(directory: Path) -> dict:
    records = {}
    for item in directory.iterdir():
        if (item.name in LOCAL_RESEARCH or item.name in {"change.md", RECEIPT, ".mspx.lock", ".work"}
                or item.name.startswith(".mspx-archive-")):
            continue
        for path in workflow.files(item):
            records[path.relative_to(directory).as_posix()] = workflow.file_hash(path)
    return records


def check_gate(flow):
    with workflow.exclusive(flow.change):
        status = flow.status()
        workflow.ensure(status.get("schema") == workflow.SCHEMA, "Incompatible change schema")
        flow.gate("archive")


def read_receipt(directory: Path, name: str) -> dict:
    receipt = json.loads(workflow.child(directory, RECEIPT).read_bytes())
    previous = receipt.get("previous_release", "") if isinstance(receipt, dict) else ""
    pattern = r"\d{4}-\d{2}-\d{2}-" + re.escape(name) + r"(?:" + re.escape("--" + previous) + r")?"
    workflow.ensure(isinstance(receipt, dict) and receipt.get("name") == name and
                    isinstance(receipt.get("archive"), str) and re.fullmatch(pattern, receipt["archive"]),
                    "Archive receipt name mismatch")
    recorded = receipt.get("evidence")
    workflow.ensure(isinstance(recorded, dict), "Archive evidence changed")
    # Earlier v4 receipts also hashed the package's local research workspace.
    recorded = {path: sha for path, sha in recorded.items() if path.partition("/")[0] not in LOCAL_RESEARCH}
    workflow.ensure(recorded == evidence(directory), "Archive evidence changed")
    return receipt


def finalize(directory: Path, name: str) -> bool:
    receipt = read_receipt(directory, name)
    workflow.ensure(receipt["archive"] == directory.name, "Archive destination mismatch")
    path = workflow.child(directory, "change.md")
    current = path.read_bytes()
    if workflow.digest(current) == receipt["after"]:
        return False
    workflow.ensure(workflow.digest(current) == receipt["before"], "Archived change was edited; inspect it")
    result = archived_content(current)
    workflow.ensure(workflow.digest(result) == receipt["after"], "Archived status would change other content")
    with tempfile.NamedTemporaryFile(dir=directory, prefix=".mspx-archive-", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(result)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return True


def archive_change(project: Path, name: str) -> dict:
    flow = workflow.Workflow(project, name)
    registry = workflow.release.registry(flow.root)
    workflow.ensure(registry and registry["branch"] == workflow.release.branch_name(flow.root)
                    and registry.get("previous_release") and name in registry["inherited"],
                    "Cannot archive: only inherited packages on their successor release branch can be archived")
    origin = {key: registry[key] for key in ("previous_release", "release", "base_commit")}
    origin["base_commit"] = registry.get("archive_base", origin["base_commit"])
    archive = workflow.child(flow.change.parent, "archive")
    if not archive.is_dir():
        workflow.ensure(flow.change.is_dir(), f"Unknown change: {name}")
        check_gate(flow)
        archive.mkdir(exist_ok=True)
    # Serialize competing archives at the destination. The lock stays outside
    # the directory being renamed so Windows can move it as one operation.
    with workflow.exclusive(archive):
        if flow.change.exists():
            check_gate(flow)
            marker = workflow.child(flow.change, RECEIPT)
            if marker.exists():
                receipt = read_receipt(flow.change, name)
                workflow.ensure(all(receipt.get(k) == v for k, v in origin.items()), "Archive release mismatch")
                dest = workflow.child(archive, receipt["archive"])
                before = workflow.file_hash(workflow.child(flow.change, "change.md"))
                workflow.ensure(before == receipt["before"], "Pending archive input changed")
            else:
                date = datetime.now(timezone.utc).date().isoformat()
                dest = workflow.child(archive, f"{date}-{name}")
                if dest.exists() and workflow.child(dest, RECEIPT).is_file():
                    old = read_receipt(dest, name)
                    if old.get("previous_release") != origin["previous_release"]:
                        dest = workflow.child(archive, f"{date}-{name}--{origin['previous_release']}")
                elif dest.is_dir() and [p.name for p in dest.iterdir()] == [".mspx.lock"]:
                    # Switching back to a predecessor may leave the untracked lock
                    # from a different successor. Preserve it and use the normal suffix.
                    dest = workflow.child(archive, f"{date}-{name}--{origin['previous_release']}")
                workflow.ensure(not dest.exists(), f"Archive destination exists: {dest}")
                before = workflow.child(flow.change, "change.md").read_bytes()
                receipt = dict(name=name, archive=dest.name, before=workflow.digest(before),
                               after=workflow.digest(archived_content(before)), evidence=evidence(flow.change), **origin)
                workflow.write_json(marker, receipt)
            workflow.ensure(not dest.exists(), f"Archive destination exists: {dest}")
            flow.change.rename(dest)
            finalize(dest, name)
            result = "archived"
        else:
            pattern = (r"\d{4}-\d{2}-\d{2}-" + re.escape(name)
                       + r"(?:" + re.escape("--" + origin["previous_release"]) + r")?")
            candidates = []
            for path in archive.iterdir():
                if re.fullmatch(pattern, path.name) and workflow.child(workflow.plain(path), RECEIPT).is_file():
                    receipt = json.loads(workflow.child(path, RECEIPT).read_bytes())
                    if all(receipt.get(k) == v for k, v in origin.items()):
                        candidates.append(path)
            workflow.ensure(len(candidates) == 1, f"Missing or ambiguous archive for {name}: {candidates}")
            dest = candidates[0]
            result = "archived" if finalize(dest, name) else "already-archived"
    return dict(result=result, archive=str(dest), status=ARCHIVED)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("name")
    args = parser.parse_args()
    try:
        print(json.dumps(archive_change(args.project, args.name)))
    except (OSError, ValueError, KeyError, TypeError, workflow.yaml.YAMLError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
