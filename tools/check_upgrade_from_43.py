"""Exercise 5.0 against a real certificate made by the last 4.3.0 source tree.

Run from a Git clone containing the release base. No existing factory is used.
"""
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
BASE = "b35579e17b74e7f57bd2f0af84bcdc0b03e2015d"
SCRIPTS = Path("skills/masterspec/scripts")


def command(root, script, *args):
    process = subprocess.run(
        [sys.executable, "-B", str(ROOT / SCRIPTS / script), "--root", str(root), *args],
        capture_output=True, encoding="utf-8",
    )
    if process.returncode:
        raise RuntimeError(f"{script} {args!r}\n{process.stderr}\n{process.stdout}")
    return json.loads(process.stdout)


def check(tmp):
    archive = tmp / "4.3.zip"
    subprocess.run(
        ["git", "archive", "--format=zip", "-o", str(archive), BASE, "skills"],
        cwd=ROOT, check=True,
    )
    with zipfile.ZipFile(archive) as source:
        source.extractall(tmp)
    sys.path.insert(0, str(tmp / SCRIPTS / "tests"))
    from test_workflow_v4 import WorkflowTest, flow
    if Path(flow.__file__).resolve() != (tmp / SCRIPTS / "workflow.py").resolve():
        raise RuntimeError("The fixture must use the 4.3 workflow")

    project = WorkflowTest()
    try:
        project.fixture(open_release=False)
        index = project.specs / "00-masterspec-index.md"
        old_map = project.specs / "03-codemap/00-repo-map.md"
        project.write(old_map, "---\ntype: repo-map\n---\n- **URL:** https://example.org/demo.git\n")
        project.write(index, "# Index\n## 5. Code\n03-codemap/00-repo-map.md\n")
        project.commit("Legacy map")
        flow.release.start(project.root, "one")
        project.commit("Start 4.3 release")
        flow.release.feature(project.root, "send")
        project.staged()
        project.planned()
        project.integrate()
        project.publish()
        project.verified("pass")
        project.certified()
        project.commit("4.3 certificate")
        status = command(project.root, "workflow.py", "status", "send")
        project.assertEqual(status["next"], "release-complete")
        project.assertEqual(status["checks"]["certify"], "pass")
        print("PASS 5.0 recognizes the completed 4.3 package", flush=True)

        def release(*args):
            return command(project.root, "release_flow.py", *args)

        project.write(project.root / "fix.py", "x = 1\n")
        project.commit("Emergency fix")
        project.assertEqual(len(release("start", "two")["archived"]), 1)
        project.commit("Successor")
        fingerprint = release("drop-codemap")["fingerprint"]
        project.assertEqual(release("drop-codemap", "--apply", fingerprint)["result"], "applied")
        project.assertFalse(old_map.exists())
        project.commit("Migrated")
        print("PASS successor and migration after an emergency fix", flush=True)

        # A second successor must validate against the historical inputs even
        # when both the live index and the live map have since changed.
        fresh = tmp / "source-branch"
        project.git("worktree", "add", str(fresh), "release/one")
        old_map = fresh / old_map.relative_to(project.root)
        index = fresh / index.relative_to(project.root)
        project.root = fresh
        project.write(index, index.read_text(encoding="utf-8") + "\nUpdated support contact\n")
        old_map.unlink()
        project.commit("Retire legacy map after release")
        project.assertEqual(len(release("start", "three")["archived"]), 1)
        print("PASS successor after the original map was removed and the index changed", flush=True)
    finally:
        project.doCleanups()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="mspx-upgrade-") as directory:
        check(Path(directory))
