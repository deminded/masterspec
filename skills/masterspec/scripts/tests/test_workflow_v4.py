"""Exercise the same CLI and validators used by the v4 skills."""

from contextlib import redirect_stderr, redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "workflow.py"


def module(name, path):
    spec = spec_from_file_location(name, path)
    result = module_from_spec(spec)
    sys.modules[name] = result
    spec.loader.exec_module(result)
    return result


flow = module("masterspec_v4_workflow", SCRIPT)
telemetry = module("workflow_telemetry_fixture", Path(__file__).with_name("test_check_verify_report.py"))


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "project"
        self.specs = self.root / "openspec" / "specs"
        self.changes = self.specs.parent / "changes"
        self.change = self.changes / "send"
        self.changes.mkdir(parents=True)
        self.specs.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.write(self.specs.parent / "config.yml", "schema: masterspec-v4\n")
        self.write(self.specs.parent / "schemas" / "masterspec-v4" / "schema.yaml", "name: masterspec-v4\n")

    def write(self, path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def cli(self, verb, *args, ok=True, name="send"):
        out, err = StringIO(), StringIO()
        with redirect_stderr(err), redirect_stdout(out):
            code = flow.main(["--root", str(self.root), verb, name, *args])
        self.assertEqual(code, 0 if ok else 1, err.getvalue() + out.getvalue())
        return json.loads(out.getvalue() if ok else err.getvalue())

    def staged(self, route="spec-only", *args):
        self.assertEqual(self.cli("new", "--route", route, *args)["next"], "proposal")
        self.write(self.change / "proposal.md", "# Why\nDeliver messages.\n")
        self.assertEqual(self.cli("status")["next"], "change")
        target = "01-requirements/02-functions/fn-send.md"
        self.write(self.specs / target, "---\ntype: function\nslug: fn-send\n---\n# Send\n")
        subprocess.run(["git", "-C", str(self.root), "add", "openspec/specs"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                        "commit", "-qm", "Baseline"], check=True)
        self.baseline = subprocess.check_output(["git", "-C", str(self.root), "rev-parse", "HEAD"], text=True).strip()
        self.write(self.change / "change.md", f"""# Change: send
> **Статус**: На согласовании
> **Область**: spec-only
## 2. Затронутые артефакты
### 2.1. MODIFIED
| # | Тип | Slug | Путь | Описание |
|---|---|---|---|---|
| 1 | function | fn-send | `{target}` | Уточнить |
### 2.2. ADDED
| # | Тип | Slug | Путь | Описание |
|---|---|---|---|---|
### 2.3. REMOVED
| # | Тип | Slug | Путь | Описание |
|---|---|---|---|---|
## 4. MODIFIED — diff-блоки
### 4.1. change
**Файл**: `{target}`
ПОСЛЕ:
```
# Sent
```
## 5. ADDED
Нет изменений.
""")
        self.assertEqual(self.cli("status")["next"], "review")

    def write_review(self, ready="yes"):
        self.write(self.change / "verify-report.md", telemetry.report().replace("scope: spec", "scope: change")
                   + f"\n- cascade_ready: {ready}\n")

    def approved(self):
        self.cli("begin", "review")
        self.write_review()
        self.assertEqual(self.cli("record", "review")["next"], "approval")
        self.cli("record", "approve", ok=False)
        return self.cli("record", "approve", "--basis", "Owner confirmed delivery")

    def set_status(self, status):
        path = self.change / "change.md"
        lines = path.read_text(encoding="utf-8").splitlines()
        lines[1] = "> **Статус**: " + status
        self.write(path, "\n".join(lines) + "\n")

    def test_spec_only_review_approval_sync_and_partial_recertification(self):
        self.staged()
        self.cli("gate", "sync", ok=False)
        self.cli("record", "review", ok=False)
        self.assertEqual(self.approved()["next"], "sync")
        self.cli("gate", "apply", ok=False)
        self.cli("gate", "sync")
        self.assertEqual(self.cli("status")["next"], "recover-sync")
        self.cli("gate", "sync", ok=False)
        fn = "01-requirements/02-functions/fn-send.md"
        old = hashlib.sha256((self.specs / fn).read_bytes()).hexdigest()
        self.write(self.specs / fn, "---\ntype: function\nslug: fn-send\n---\n# Sent\n")
        new = hashlib.sha256((self.specs / fn).read_bytes()).hexdigest()
        self.write(self.specs / "00-masterspec-index.md", "Index after sync")
        self.cli("abort-sync", ok=False)
        self.write(self.change / "apply-report.md", "Applied the revised requirement\ncertification: partial")
        journal = {"baseline_sha": self.baseline, "targets": [
            {"path": fn, "before_sha256": old, "after_sha256": new},
            {"path": "00-masterspec-index.md", "before_sha256": None,
             "after_sha256": hashlib.sha256((self.specs / "00-masterspec-index.md").read_bytes()).hexdigest()}]}
        self.write(self.change / "apply-transaction.json", json.dumps(journal))
        self.set_status("Применено, не сертифицировано")
        stray = self.specs / "01-requirements" / "extra.md"
        self.write(stray, "Unexpected side effect")
        self.assertIn("Unjournaled", self.cli("record", "sync", "--verdict", "partial", ok=False)["error"])
        stray.unlink()
        self.assertEqual(self.cli("record", "sync", "--verdict", "partial")["next"], "certify")
        self.cli("gate", "archive", ok=False)
        self.cli("gate", "certify")
        self.set_status("Реализовано")
        self.cli("record", "sync", ok=False)
        self.write(self.change / "apply-report.md", "Applied the revised requirement\ncertification: full")
        self.assertEqual(self.cli("record", "sync")["next"], "archive")
        self.write(self.specs / "00-masterspec-index.md", "Another change regenerated the shared index")
        self.write(self.specs / "01-requirements" / "other.md", "Independent change")
        self.cli("gate", "archive")
        self.write(self.specs / fn, "Someone edited this specific target")
        self.cli("gate", "archive", ok=False)
        self.set_status("Черновик")
        self.cli("gate", "archive", ok=False)

    def test_changed_review_inputs_and_contradictory_verdict(self):
        self.staged()
        self.cli("begin", "review")
        self.write_review()
        self.write(self.change / "proposal.md", "Updated intent")
        self.cli("record", "review", ok=False)
        self.cli("begin", "review")
        self.write_review("yes\n- cascade_ready: no")
        self.cli("record", "review", ok=False)
        self.write_review("no")
        self.assertEqual(self.cli("record", "review", "--verdict", "fail")["checks"]["review"], "fail")
        self.approved()
        self.write(self.specs / "00-masterspec-index.md", "Index changed concurrently")
        status = self.cli("status")
        self.assertEqual(status["checks"]["approval"], "stale")
        self.assertEqual(status["approval_basis"], "Owner confirmed delivery")
        self.assertEqual(status["next"], "review")

    def test_external_code_change_invalidates_verify_and_reopens_gate(self):
        repo = self.root.parent / "service"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        self.write(repo / "main.txt", "first")
        self.staged("implementation", "--code-root", str(repo))
        self.assertEqual(self.approved()["code_roots"], ["../service"])
        self.write(self.change / "design.md", "Design for service")
        self.assertEqual(self.cli("record", "design")["next"], "tasks")
        tasks = "## 1. Service\n- [ ] Delivery\n## Проверка\nAccept a message\n"
        self.write(self.change / "tasks.md", tasks)
        self.assertEqual(self.cli("record", "tasks")["next"], "apply")
        self.cli("gate", "apply")
        self.cli("begin", "verify", ok=False)
        self.write(self.change / "tasks.md", tasks.replace("[ ]", "[x]"))
        self.cli("begin", "verify")
        self.write(self.change / "implementation-verification.md", "EVIDENCE: Test message accepted\nVERDICT: PASS")
        self.write(repo / "main.txt", "changed while verifying")
        self.cli("record", "verify", ok=False)
        self.cli("begin", "verify")
        self.assertEqual(self.cli("record", "verify")["next"], "sync")
        self.write(repo / "new-file.txt", "Additional source")
        self.cli("gate", "sync", ok=False)
        self.assertEqual(self.cli("status")["next"], "verify")
        self.write(self.change / "tasks.md", tasks.replace("[ ]", "[x]").replace("a message", "two messages"))
        self.assertEqual(self.cli("status")["next"], "tasks")

    def test_repeated_new_conflicts_and_legacy(self):
        self.cli("new")
        state = self.cli("new")
        self.assertEqual(state["next"], "proposal")
        self.cli("new", "--route", "implementation", ok=False)
        self.write(self.change / ".openspec.yaml", "schema: spec-driven\n")
        self.assertEqual(self.cli("status")["next"], "use-original-version")
        self.cli("begin", "review", ok=False)
        self.assertFalse((self.change / ".mspx.lock").exists())
        for name in ("../outside", "archive", "CON", "lpt1", "a\\b", "a:b"):
            with self.subTest(name=name):
                self.cli("new", name=name, ok=False)

    def test_gate_abort_without_target_writes_and_stale_new_inputs(self):
        self.staged()
        self.approved()
        self.cli("gate", "sync")
        self.assertEqual(self.cli("abort-sync")["next"], "sync")
        self.cli("gate", "sync")
        self.write(self.change / "new" / "extra.md", "Added while merging")
        self.cli("record", "sync", ok=False)
        self.assertEqual(self.cli("abort-sync")["next"], "review")

    def test_parallel_changes_reserve_one_sync_at_a_time(self):
        self.staged()
        self.approved()
        shutil.copytree(self.change, self.changes / "other")
        self.cli("gate", "sync")
        self.assertIn("Unfinished sync", self.cli("gate", "sync", name="other", ok=False)["error"])
        self.cli("abort-sync")
        self.cli("gate", "sync", name="other")

    def test_redirected_change_is_rejected(self):
        target = self.root.parent / "other"
        target.mkdir()
        try:
            os.symlink(target, self.change, target_is_directory=True)
        except OSError as error:
            if os.name != "nt":
                self.skipTest(str(error))
            import _winapi
            _winapi.CreateJunction(str(target), str(self.change))
        self.cli("new", ok=False)
        self.assertEqual(list(target.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
