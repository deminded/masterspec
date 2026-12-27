"""Git integration, optional PR checks and the cross-release debt ledger."""
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch


spec = spec_from_file_location("drift_fixture", Path(__file__).with_name("test_change_summary.py"))
summary = module_from_spec(spec)
spec.loader.exec_module(summary)
flow = summary.flow
drift = flow.drift


class DriftTests(unittest.TestCase):
    def setUp(self):
        self.summary = summary.SummaryTests()
        self.addCleanup(self.summary.doCleanups)
        self.summary.setUp()
        self.c = self.summary.c
        self.root = self.c.root
        self.base = self.c.git("rev-parse", "HEAD")
        self.branch = self.c.git("branch", "--show-current")
        self.path = self.root / "openspec" / drift.CONFIG
        self.app = dict(path=".", branch=self.branch, start=self.base, include=["src/**", "send.txt"],
                        exclude=["src/*_test.py"], areas={"orders": ["src/orders/**"], "sales": ["src/sales/**"]})
        self.configure()

    def configure(self, **other):
        self.c.write(self.path, flow.yaml.safe_dump(dict(roots=dict(app=self.app, **other), ci="block")))

    def cli(self, *args, ok=True):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = flow.main(["--root", str(self.root), "drift", *args])
        self.assertEqual(code, 0 if ok else 1, out.getvalue() + err.getvalue())
        return json.loads(out.getvalue() if ok else err.getvalue())

    def code(self, name, message):
        self.c.write(self.root / f"src/{name}.py", message)
        return self.c.commit(message)

    def decide(self, sha, decision, *args, ok=True):
        return self.cli("decide", "--repo", "app", "--sha", sha, "--decision", decision, *args, ok=ok)

    def test_baseline_unavailable_and_cached_status(self):
        del self.app["start"]
        self.configure()
        self.assertIn("baseline", self.cli(ok=False)["error"])
        self.assertEqual(self.cli("baseline")["app"], self.base)
        sha = self.code("orders/add", "Work")
        self.code("orders/add_test", "Not working code")
        self.assertEqual(self.cli("baseline")["app"], self.base)
        self.configure(db=dict(path="../missing", kind="ddl", branch="main",
                               start=self.base, include=["*.sql"]))
        report = self.cli()
        self.assertEqual([sha], [r["sha"] for r in report["debt"]])
        self.assertEqual(report["unchecked"][0]["repo"], "db")
        with patch.object(drift, "checkout", side_effect=AssertionError("must read only cached drift")):
            self.assertEqual(self.c.cli("new")["drift"]["debt"], report["debt"])
            self.assertEqual(self.c.cli("status")["drift"]["unchecked"], report["unchecked"])

    def test_recover_preserves_human_work_and_only_committed_decisions_settle(self):
        first = self.code("orphan", "urgent")
        second = self.code("sales/archive", "broken")
        args = ("recover", "--repo", "app", "--range", f"{self.base}..{second}")
        draft = self.root / self.cli(*args)["draft"]
        content = json.loads(draft.read_bytes())
        self.assertEqual([first, second], [r["sha"] for r in content["changes"]])
        content["changes"][0]["decision"] = "intended"
        self.c.write(draft, json.dumps(content))
        self.cli(*args)
        self.assertEqual(json.loads(draft.read_bytes()), content)
        self.assertEqual(self.cli()["unassigned"][0]["sha"], first)
        self.assertIn("reason", self.decide(first, "none", "--reason", "  ", ok=False)["error"])
        self.decide(first, "deferred", "--reason", "hotfix", "--due", "2020-12-01", "--area", "orders")
        self.decide(second, "defect", "--issue", "BUG-3")
        self.assertEqual(self.cli()["debt"][0]["sha"], second)
        self.c.commit("decisions")
        report = self.cli()
        self.assertTrue(report["debt"][0]["overdue"])
        self.assertEqual(report["closed"][0]["issue"], "BUG-3")
        self.decide(first, "none", "--reason", "Formatting only")
        self.c.commit("classification")
        self.assertFalse(self.cli()["debt"])

    def test_ci_modes_declarations_and_non_product_diff(self):
        args = ("ci", "--repo", "app", "--base", self.base)
        self.code("orders/add_test", "Tests")
        self.assertEqual(self.cli(*args)["files"], [])
        self.code("orders/add", "No declaration")
        self.assertFalse(self.cli(*args, "--mode", "off")["errors"])
        self.assertTrue(self.cli(*args, "--mode", "warn")["errors"])
        self.assertTrue(self.cli(*args, ok=False)["errors"])
        for bad in ("none", "none — ", "deferred — later", "deferred — later, 2025-02-29", "nonsense"):
            self.c.commit("message\n\nSpec-Impact: " + bad)
            self.assertIn("Spec-Impact", self.cli(*args, ok=False)["errors"][0])
        self.c.commit("message\n\nSpec-Impact: deferred — waiting for owner, 2030-01-01")
        self.assertEqual(self.cli(*args)["decision"], "deferred")
        self.c.commit("message\n\nSpec-Impact: none — whitespace only")
        self.assertEqual(self.cli(*args)["decision"], "none")

    def test_ddl_second_repository_sha_unrelated_to_code(self):
        db = self.root.parent / "ddl"
        subprocess.run(["git", "init", "-q", "-b", "main", str(db)], check=True)
        def commit():
            flow.git_output(db, "add", ".")
            flow.git_output(db, "-c", "user.name=Test", "-c", "user.email=t@example.invalid",
                            "commit", "--allow-empty", "-qm", "DDL")
            return drift.resolve(db, "HEAD")
        old = commit()
        self.c.write(db / "schema.sql", "CREATE TABLE test (id INTEGER);")
        head = commit()
        self.configure(db=dict(path="../ddl", kind="ddl", branch="main", start=old, include=["*.sql"]))
        self.assertEqual(self.cli()["unassigned"][0]["sha"], head)
        self.c.cli("new", "--code-root", ".", "--code-root", "../ddl")
        self.cli("decide", "--repo", "db", "--sha", head, "--decision", "none", "--reason", "Test table")
        package = flow.Workflow(self.root, self.c.change.name)
        package.load()
        meta = package.read_meta()
        meta["mspx_ddl"] = {"db": old}
        self.c.write(package.meta, flow.yaml.safe_dump(meta))
        self.c.commit("wrong pin")
        with self.assertRaisesRegex(ValueError, "mspx_ddl"):
            drift.check(package)
        meta["mspx_ddl"]["db"] = head
        self.c.write(package.meta, flow.yaml.safe_dump(meta))
        self.c.commit("right pin")
        self.assertEqual(drift.check(package)["roots"]["db"]["head"], head)

    def test_certify_refuses_a_bypass_with_fresh_reports(self):
        c = self.c
        self.app["branch"] = "@release"
        self.configure()
        c.staged()
        c.planned()
        c.integrate()
        sha = self.code("orders/untested", "Emergency")
        c.publish()
        c.verified("pass")
        self.assertIn(sha, c.cli("gate", "certify", ok=False)["error"])
        self.decide(sha, "none", "--reason", "Formatting")
        c.commit("reason")
        self.assertEqual(c.certified()["next"], "release-complete")

    def test_recovered_intent_requires_publication_and_defect_does_not_change_the_spec(self):
        c = self.c
        c.fixture(open_release=False)
        self.root, self.path = c.root, c.root / "openspec" / drift.CONFIG
        rule = "01-requirements/04-rules/rules-send.md"
        original = "---\ntype: rules\nslug: rules-send\nstatus: actual\n---\n# Send\n## Delivery\nPending\n"
        c.write(c.specs / rule, original)
        self.base = c.commit("rule baseline")
        flow.release.start(self.root, "one")
        self.app.update(branch="@release", start=self.base)
        self.configure()
        c.commit("release")
        flow.release.feature(self.root, "send")
        c.staged()
        draft = c.change / "change.md"
        c.write(draft, draft.read_text(encoding="utf-8").replace(summary.fixtures.TARGET, rule)
                .replace("function | fn-send", "rules | rules-send"))
        c.planned(slugs=("rules-send",), basis="rules-send")
        c.integrate()
        first = self.code("orders/add", "Owner intends delivery")
        second = self.code("orders/invalid", "An unintended side effect")
        self.cli("recover", "--repo", "app", "--range", f"{self.base}..{second}")
        self.decide(first, "intended", "--change", "send")
        self.decide(second, "defect", "--issue", "BUG-5")
        c.commit("classify both revisions")
        self.assertEqual(self.cli()["debt"][0]["sha"], first)
        with patch.object(summary.fixtures, "TARGET", rule), patch.object(summary.fixtures, "ORIGINAL", original):
            c.publish()
        result = self.cli()
        self.assertFalse(result["debt"])
        self.assertEqual([r["sha"] for r in result["closed"]], [first, second])
        self.assertEqual(result["closed"][0]["links"], ["rules-send"])
        self.assertNotIn("BUG-5", (c.specs / rule).read_text(encoding="utf-8"))

    def test_unrelated_debt_survives_certification_and_archive(self):
        c = self.c
        self.app["branch"] = "@release"
        self.configure()
        c.staged()
        meta = c.change / ".openspec.yaml"
        self.c.write(meta, meta.read_text() + "mspx_areas: [orders]\n")
        c.planned()
        c.integrate()
        sha = self.code("sales/untested", "Emergency")
        c.publish()
        c.verified("pass")
        self.assertEqual(c.certified()["drift"]["debt"][0]["sha"], sha)
        c.commit("certified")
        cert = json.loads((c.change / ".mspx-state.json").read_bytes())["certify"]
        flow.release.start(self.root, "two")
        c.commit("archive")
        fresh = self.cli()
        self.assertEqual(fresh["roots"]["app"]["start"], cert["code_revisions"][0]["commit"])
        self.assertEqual(fresh["debt"][0]["sha"], sha)
        self.app["exclude"].append("src/sales/**")
        self.configure()
        self.assertEqual(self.cli()["unassigned"][0]["sha"], sha)
        self.decide(sha, "defect", "--issue", "BUG-42")
        c.commit("reconcile pre-archive debt")
        self.assertEqual(self.cli()["closed"][0]["sha"], sha)

    def test_real_pr_green_wrong_identity_stale_head_and_squash(self):
        c = self.c
        self.app["branch"] = "@release"
        self.configure()
        # The workflow fixture's fn-* change alone is intentionally insufficient.
        c.staged("implementation")
        rule = "01-requirements/04-rules/rules-send.md"
        c.write(c.change / "new/rules-send.md", "---\ntype: rules\nslug: rules-send\nstatus: draft\n---\n# Send\n")
        draft = c.change / "change.md"
        c.write(draft, draft.read_text(encoding="utf-8").replace("### 2.3.", f"| 2 | rules | rules-send | {rule} | New |\n### 2.3.")
                .replace("Нет изменений.", "- new/rules-send.md"))
        c.planned("implementation", slugs=("fn-send", "rules-send"), basis="fn-send, rules-send")
        self.summary.save()
        c.cli("record", "feature-pr", "--basis", "#23")
        c.run_red()
        c.cli("gate", "apply")
        c.write(c.change / "tasks.md", "## 1. Plan\n- [x] Delivery TP:D1\n")
        c.implement()
        head = c.commit("feature")
        args = ("ci", "--repo", "app", "--base", self.base, "--change", "send", "--pr")
        self.assertIn("wrong PR", self.cli(*args, "#24", ok=False)["errors"][0])
        self.assertEqual(self.cli(*args, "#23")["links"], ["rules-send"])
        c.git("switch", "--detach", head)
        self.assertEqual(self.cli(*args, "#23")["head"], head)
        c.git("switch", self.branch)
        self.code("orders/new", "late")
        self.assertIn("GREEN", self.cli(*args, "#23", ok=False)["errors"][0])
        c.git("switch", "release/one")
        c.git("merge", "--squash", head)
        merged = c.commit("squashed")
        report = self.cli()
        self.assertEqual(report["unassigned"][0]["package"], "one/send")
        self.assertEqual(report["unassigned"][0]["sha"], merged)
        self.assertTrue(report["unassigned"][0]["open"])
