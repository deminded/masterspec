"""Actual gate, interrupted finalization, and collision behavior of /mspx-archive."""

from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

fixture_path = Path(__file__).with_name("test_workflow_v4.py")
fixture_spec = importlib.util.spec_from_file_location("archive_workflow_fixture", fixture_path)
fixtures = importlib.util.module_from_spec(fixture_spec)
fixture_spec.loader.exec_module(fixtures)

SCRIPT = Path(__file__).resolve().parents[3] / "mspx-archive/scripts/archive_change.py"
archiver = fixtures.module("archive_change_v4", SCRIPT)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.WorkflowTest()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.case.staged()
        root = self.case.root
        def git(*args):
            return subprocess.check_output(["git", "-C", str(root), *args], stderr=subprocess.STDOUT)
        git("init", "-q")
        git("add", "--", "openspec/specs")
        git("-c", "user.name=ArchiveFixture", "-c", "user.email=fixture@example.invalid",
            "commit", "--allow-empty", "-qm", "Baseline for archive test")
        self.baseline = git("rev-parse", "HEAD").decode().strip()
        self.case.approved()

    def publish(self, partial=False):
        c = self.case
        c.cli("gate", "sync")
        name = "01-requirements/02-functions/fn-send.md"
        fn = c.specs / name
        before = hashlib.sha256(fn.read_bytes()).hexdigest()
        c.write(fn, "# Sent\n")
        c.write(c.change / "apply-transaction.json", json.dumps({
            "baseline_sha": self.baseline, "targets": [{"path": name, "before_sha256": before,
            "after_sha256": hashlib.sha256(fn.read_bytes()).hexdigest()}]}))
        c.write(c.change / "apply-report.md", "certification: " + ("partial" if partial else "full"))
        c.set_status("Применено, не сертифицировано" if partial else "Реализовано")
        c.cli("record", "sync", "--verdict", "partial" if partial else "pass")

    def run_archive(self):
        return archiver.archive_change(self.case.root, "send")

    def test_rejected_before_or_after_partial_sync(self):
        with self.assertRaisesRegex(ValueError, "Cannot archive"):
            self.run_archive()
        self.publish(partial=True)
        with self.assertRaisesRegex(ValueError, "Cannot archive"):
            self.run_archive()
        self.assertTrue(self.case.change.is_dir())
        self.assertFalse((self.case.change / archiver.RECEIPT).exists())

    def test_destination_collision_does_not_overwrite_or_mark_source(self):
        self.publish()
        dest = self.case.changes / "archive" / (datetime.now(timezone.utc).date().isoformat() + "-send")
        self.case.write(dest / "note.md", "existing")
        with self.assertRaisesRegex(ValueError, "destination exists"):
            self.run_archive()
        self.assertTrue(self.case.change.is_dir())
        self.assertFalse((self.case.change / archiver.RECEIPT).exists())
        self.assertEqual((dest / "note.md").read_text(encoding="utf-8"), "existing")

    def test_interruption_after_rename_then_retry_and_repeat(self):
        self.publish()
        with patch.object(archiver, "finalize", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.run_archive()
        self.assertFalse(self.case.change.exists())
        result = self.run_archive()
        dest = Path(result["archive"])
        self.assertEqual(result["result"], "archived")
        self.assertIn("**Статус**: Архивировано", (dest / "change.md").read_text(encoding="utf-8"))
        self.assertTrue((dest / "apply-transaction.json").is_file())
        self.assertEqual(self.run_archive()["result"], "already-archived")
        (dest / "change.md").write_bytes(b"manual edits")
        with self.assertRaisesRegex(ValueError, "was edited"):
            self.run_archive()
        self.assertEqual((dest / "change.md").read_bytes(), b"manual edits")

    def test_status_patch_preserves_crlf_bom_frontmatter_comment_and_body(self):
        before = "\ufeff---\r\nstatus: Реализовано # final\r\n---\r\n> **Статус**: Реализовано\r\nUnrelated\r\n"
        expected = before.replace("Реализовано", "Архивировано")
        self.assertEqual(archiver.archived_content(before.encode()), expected.encode())
