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
    return {name: workflow.file_hash(workflow.child(directory, name))
            for name in (".openspec.yaml", ".mspx-state.json", "apply-report.md", "apply-transaction.json")}


def check_gate(flow):
    with workflow.exclusive(flow.change):
        status = flow.status()
        workflow.ensure(status.get("schema") == workflow.SCHEMA, "Incompatible change schema")
        flow.gate("archive")


def read_receipt(directory: Path, name: str) -> dict:
    receipt = json.loads(workflow.child(directory, RECEIPT).read_bytes())
    pattern = r"\d{4}-\d{2}-\d{2}-" + re.escape(name)
    workflow.ensure(isinstance(receipt, dict) and receipt.get("name") == name and
                    isinstance(receipt.get("archive"), str) and re.fullmatch(pattern, receipt["archive"]),
                    "Archive receipt name mismatch")
    workflow.ensure(receipt.get("evidence") == evidence(directory), "Archive evidence changed")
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
                dest = workflow.child(archive, receipt["archive"])
                before = workflow.file_hash(workflow.child(flow.change, "change.md"))
                workflow.ensure(before == receipt["before"], "Pending archive input changed")
            else:
                date = datetime.now(timezone.utc).date().isoformat()
                dest = workflow.child(archive, f"{date}-{name}")
                workflow.ensure(not dest.exists(), f"Archive destination exists: {dest}")
                before = workflow.child(flow.change, "change.md").read_bytes()
                receipt = dict(name=name, archive=dest.name, before=workflow.digest(before),
                               after=workflow.digest(archived_content(before)), evidence=evidence(flow.change))
                workflow.write_json(marker, receipt)
            workflow.ensure(not dest.exists(), f"Archive destination exists: {dest}")
            flow.change.rename(dest)
            finalize(dest, name)
            result = "archived"
        else:
            candidates = [workflow.plain(p) for p in archive.iterdir()
                          if re.fullmatch(r"\d{4}-\d{2}-\d{2}-" + re.escape(name), p.name)]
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
