"""Actual gate, interrupted finalization, and collision behavior of /mspx-archive."""

from datetime import datetime, timezone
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
        self.case.planned()
        self.case.integrate()

    def publish(self, partial=False):
        self.case.publish()
        self.case.verified()
        self.case.certified(partial)
        self.case.commit("Certified outcome")

    def run_archive(self):
        return archiver.archive_change(self.case.root, "send")

    def start(self):
        with patch.object(fixtures.flow.release, "archive_module", return_value=archiver):
            return fixtures.flow.release.start(self.case.root, "two")

    def test_rejected_before_or_after_partial_certification(self):
        with self.assertRaisesRegex(ValueError, "Cannot archive"):
            self.run_archive()
        self.publish(partial=True)
        with self.assertRaisesRegex(ValueError, "Complete verification/certification"):
            self.start()
        self.assertEqual(self.case.git("branch", "--show-current"), "release/one")
        self.assertTrue(self.case.change.is_dir())
        self.assertFalse((self.case.change / archiver.RECEIPT).exists())

    def test_destination_collision_does_not_overwrite_or_mark_source(self):
        self.publish()
        dest = self.case.changes / "archive" / (datetime.now(timezone.utc).date().isoformat() + "-send")
        self.case.write(dest / "note.md", "existing")
        self.case.commit("Existing archive")
        with self.assertRaisesRegex(ValueError, "destination exists"):
            self.start()
        self.assertTrue(self.case.change.is_dir())
        self.assertFalse((self.case.change / archiver.RECEIPT).exists())
        self.assertEqual((dest / "note.md").read_text(encoding="utf-8"), "existing")

    def test_interruption_after_rename_then_retry_and_repeat(self):
        self.case.write(self.case.root / ".gitignore", ".work/\n")
        self.case.write(self.case.change / ".work" / "projection.md", "Local import scratch")
        self.publish()
        previous_head = self.case.git("rev-parse", "HEAD")
        with self.assertRaisesRegex(ValueError, "Cannot archive"):
            self.run_archive()
        with patch.object(archiver, "finalize", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.start()
        self.assertFalse(self.case.change.exists())
        self.case.commit("Save interrupted successor")
        self.case.git("switch", "-c", "feature/two/premature")
        with self.assertRaisesRegex(ValueError, "rollover incomplete"):
            fixtures.flow.release.context(self.case.root, "premature", {})
        self.case.git("switch", "release/two")
        result = self.start()
        dest = Path(result["archived"][0])
        self.assertIn("**Статус**: Архивировано", (dest / "change.md").read_text(encoding="utf-8"))
        self.assertTrue((dest / "apply-transaction.json").is_file())
        self.assertEqual(self.run_archive()["result"], "already-archived")
        self.assertEqual(self.case.git("rev-parse", "release/one"), previous_head)
        self.assertIn("Реализовано", self.case.git("show", "release/one:openspec/changes/send/change.md"))
        self.case.commit("Archived previous release")
        self.case.git("switch", "release/one")
        with self.assertRaisesRegex(ValueError, "Cannot archive"):
            self.run_archive()
        self.case.git("switch", "release/two")
        cert = dest / "certification-report.md"
        original = cert.read_bytes()
        cert.write_bytes(b"unrecorded certificate")
        with self.assertRaisesRegex(ValueError, "evidence changed"):
            self.start()
        cert.write_bytes(original)
        (dest / ".work" / "projection.md").unlink()
        self.assertEqual(self.run_archive()["result"], "already-archived")
        (dest / "change.md").write_bytes(b"manual edits")
        with self.assertRaisesRegex(ValueError, "was edited"):
            self.run_archive()
        self.assertEqual((dest / "change.md").read_bytes(), b"manual edits")

    def test_status_patch_preserves_crlf_bom_frontmatter_comment_and_body(self):
        before = "\ufeff---\r\nstatus: Реализовано # final\r\n---\r\n> **Статус**: Реализовано\r\nUnrelated\r\n"
        expected = before.replace("Реализовано", "Архивировано")
        self.assertEqual(archiver.archived_content(before.encode()), expected.encode())

    def test_research_scratch_is_optional_in_a_fresh_clone_of_successor(self):
        c = self.case
        playbook = (SCRIPT.parents[3] / "PLAYBOOK.md").read_text(encoding="utf-8")
        ignore = playbook.split("```gitignore\n", 1)[1].split("```", 1)[0]
        c.write(c.root / ".gitignore", ignore)
        scratch = [".research/code/slice.yaml", ".research-notes.md"]
        for path in scratch:
            c.write(c.change / path, "Local research checkpoint")
        self.publish()
        archive = Path(self.start()["archived"][0])
        receipt = json.loads((archive / archiver.RECEIPT).read_bytes())
        for path in scratch:
            self.assertNotIn(path, receipt["evidence"])
            self.assertTrue((archive / path).is_file())
            self.assertTrue(c.git("check-ignore", "--", (archive / path).relative_to(c.root).as_posix()))
        c.commit("Archive certified evidence")

        clone = c.root.parent / "clone"
        subprocess.run(["git", "clone", "--quiet", "--no-local", "--branch", "release/two",
                        str(c.root), str(clone)], check=True)
        cloned_archive = clone / archive.relative_to(c.root)
        for path in scratch:
            self.assertFalse((cloned_archive / path).exists())
        created = fixtures.flow.release.feature(clone, "next-item")
        self.assertEqual(created["pr_base"], "release/two")

        # A previous candidate recorded hashes of local files. Its persisted
        # receipt must work on another machine while still detecting edits to evidence.
        for path in scratch:
            receipt["evidence"][path] = archiver.workflow.file_hash(archive / path)
        (cloned_archive / archiver.RECEIPT).write_text(json.dumps(receipt), encoding="utf-8")
        self.assertEqual(archiver.read_receipt(cloned_archive, "send"), receipt)
        c.write(cloned_archive / "certification-report.md", "corrupted certificate")
        with self.assertRaisesRegex(ValueError, "Archive evidence changed"):
            archiver.read_receipt(cloned_archive, "send")
