"""Release planning with untracked review projections in a nested Git project."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("workdir_fixture", Path(__file__).with_name("test_workflow_v4.py"))
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)
release = fixtures.flow.release


class ReleaseWorkdirTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.WorkflowTest()
        self.case.fixture(nested=True)
        self.addCleanup(self.case.doCleanups)

    def test_review_projection_survives_plan_sync_and_rollover_without_gitignore(self):
        c = self.case
        c.staged()
        result = subprocess.run([sys.executable, fixtures.SCRIPT.with_name("change_projection.py"), c.change],
                                capture_output=True, check=True)
        projected = Path(json.loads(result.stdout)["after"]) / fixtures.TARGET
        snapshot = projected.read_bytes()
        c.planned()
        c.git("add", "--", "openspec/changes/send", ":(exclude)openspec/changes/send/.work")
        c.git("commit", "-qm", "Prepare reviewed feature")
        c.git("switch", "release/one")
        c.git("merge", "--no-ff", "feature/one/send", "-m", "Integrate reviewed feature")

        state = c.change / ".mspx-state.json"
        original = state.read_bytes()
        state.write_bytes(original + b"\n")
        with self.assertRaisesRegex(ValueError, "Commit or resolve.*[.]mspx-state[.]json") as error:
            release.plan_release(c.root, ["send"], [], [])
        self.assertNotIn(".work/", str(error.exception))
        state.write_bytes(original)

        plan = release.plan_release(c.root, ["send"], [], [])
        self.assertEqual(plan["order"], ["send"])
        c.git("add", "--", release.REGISTRY)
        c.git("commit", "-qm", "Approve release plan")
        c.baseline = c.git("rev-parse", "HEAD")

        def commit_evidence(message):
            c.git("add", "-A", "--", ".", ":(exclude,glob)openspec/changes/**/.work/**",
                  ":(exclude)**/.mspx.lock", ":(exclude)**/.mspx-sync.lock")
            c.git("commit", "-qm", message)
            return c.git("rev-parse", "HEAD")

        with patch.object(c, "commit", commit_evidence):
            c.publish()
        c.verified()
        c.certified()
        predecessor = commit_evidence("Certify release")
        self.assertEqual(projected.read_bytes(), snapshot)
        self.assertEqual(c.git("ls-files", "--", "openspec/changes/send/.work"), "")

        # A resumed rollover must still reject unrelated files added beside the projection.
        with patch.object(release, "archive_module", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                release.start(c.root, "two")
        unexpected = c.change / "new/.work/note.md"
        c.write(unexpected, "unrecorded package file")
        with self.assertRaisesRegex(ValueError, "Cannot archive: next=inspect-sync"):
            release.start(c.root, "two")
        unexpected.unlink()
        rollover = release.start(c.root, "two")
        self.assertEqual(rollover["branch"], "release/two")
        archive, = map(Path, rollover["archived"])
        self.assertEqual((archive / projected.relative_to(c.change)).read_bytes(), snapshot)
        receipt = json.loads((archive / ".mspx-archive.json").read_bytes())
        self.assertFalse(any(path.startswith(".work/") for path in receipt["evidence"]))
        self.assertEqual(c.git("rev-parse", "release/one"), predecessor)
        commit_evidence("Archive inherited package")
        self.assertEqual(release.dirty(c.root, "openspec"), [])
        self.assertEqual(release.feature(c.root, "next")["branch"], "feature/two/next")

    def test_only_untracked_files_inside_package_workdirs_are_exempt(self):
        c = self.case
        active = "openspec/changes/send/.work"
        archived = "openspec/changes/archive/2026-12-07-prev/.work"
        tracked = f"{active}/tracked.md"
        staged = f"{archived}/staged.md"
        c.write(c.root / tracked, "recorded")
        c.git("add", "--", tracked)
        c.git("commit", "-qm", "Previously tracked scratch file")
        c.write(c.root / tracked, "edited")
        c.write(c.root / staged, "staged")
        c.git("add", "--", staged)
        for scratch in (active, archived):
            c.write(c.root / scratch / "review-abc/after/example.md", "local")
        other = ["openspec/changes/send/.mspx-state.json", "openspec/changes/send/new/.work/oops",
                 "openspec/changes/archive/.work/oops", "openspec/specs/norm/.work/oops"]
        for name in other:
            c.write(c.root / name, "requires attention")

        paths = release.dirty(c.root, "openspec")
        self.assertEqual(set(paths), {"tenant/" + name for name in [tracked, staged, *other]})
