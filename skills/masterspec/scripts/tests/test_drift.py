"""Git integration, optional PR checks and the cross-release debt ledger."""
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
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
            out = StringIO()
            with redirect_stdout(out):
                self.assertEqual(flow.main(["--root", str(self.root), "status"]), 0)
            saved = json.loads(out.getvalue())["drift"]
            self.assertEqual(saved["debt"], report["debt"])
            self.assertEqual(saved["unchecked"], report["unchecked"])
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

    def test_ci_filters_cannot_hide_working_code(self):
        base = self.c.commit("Configure protected paths")
        args = ("ci", "--repo", "app", "--base", base, "--mode", "block")
        self.code("orders/add", "No declaration")
        self.app["include"] = ["unused/**"]
        self.configure()
        self.assertIn(drift.CONFIG, self.cli(*args, ok=False)["errors"][0])
        self.c.commit("Narrow filters in the PR")
        blocked = self.cli(*args, ok=False)
        self.assertEqual(blocked["files"], ["src/orders/add.py"])
        self.assertIn("--change", blocked["errors"][0])
        self.c.write(self.root / "unused/new.py", "print(1)")
        self.c.commit("Newly protected path")
        self.assertEqual(self.cli(*args, ok=False)["files"], ["src/orders/add.py", "unused/new.py"])

    def test_bad_settings_respect_ci_mode(self):
        args = ("ci", "--repo", "app", "--base", self.base)
        self.c.write(self.path, "ci: warn\nroots:\n  app: {path: ., branch: main, include: []}\n")
        for mode in ((), ("--mode", "warn")):
            self.assertIn("include", self.cli(*args, *mode)["errors"][0])
        self.assertIn("include", self.cli(*args, "--mode", "block", ok=False)["errors"][0])
        self.c.write(self.path, "roots: [")
        self.assertTrue(self.cli(*args, "--mode", "warn")["errors"])
        self.assertFalse(self.cli(*args, "--mode", "off")["errors"])

    def test_first_scan_uses_archived_pre_drift_code_revision_not_hotfix(self):
        # This is the committed 4.x journal shape, without drift or a formula field.
        journal = self.c.changes / "archive/2026-01-01-delivery/.mspx-state.json"
        row = dict(root=".", commit=self.base, content_sha256="b" * 64)
        cert = dict(at="2026-01-01T10:00:00Z", verdict="pass", code_revisions=[row])
        self.c.write(journal, json.dumps(dict(certify=cert)))
        self.c.commit("Archived 4.x certificate")
        sha = self.code("orders/add", "Hotfix after certificate")
        del self.app["start"]
        self.configure()
        self.assertEqual(self.cli("baseline")["app"], self.base)
        self.assertEqual(self.cli()["debt"][0]["sha"], sha)
        # An old baseline generated by a previous installer cannot mask the hotfix either.
        self.c.write(self.path.parent / ".mspx-baseline.json", json.dumps({"app": sha}))
        self.assertEqual(self.cli()["debt"][0]["sha"], sha)
        self.decide(sha, "none", "--reason", "Owner inspected the hotfix")

    def test_old_certificate_replays_committed_decisions_without_cursor(self):
        sha = self.code("orders/add", "Owner needs to inspect")
        self.decide(sha, "deferred", "--reason", "Await review", "--due", "2030-01-01")
        base = self.c.commit("Owner decision")
        journal = self.c.changes / "archive/2026-01-01-orders/.mspx-state.json"
        row = dict(root=".", commit=base, content_sha256="b" * 64)
        cert = dict(at="2026-01-01T10:00:00Z", verdict="pass", code_revisions=[row])
        self.c.write(journal, json.dumps(dict(certify=cert)))
        self.c.commit("Legacy certificate without a decision cursor")
        report = self.cli()
        self.assertEqual(report["roots"]["app"]["start"], base)
        self.assertEqual([(r["sha"], r["decision"]) for r in report["debt"]], [(sha, "deferred")])

    def test_declared_commits_require_settings_even_after_committed_deletion(self):
        c = self.c
        c.staged()
        meta = c.change / ".openspec.yaml"
        c.write(meta, meta.read_text(encoding="utf-8") + f"mspx_commits: {{app: ['{self.base}']}}\n")
        c.planned()
        c.integrate()
        c.publish()
        c.verified("pass")
        self.path.unlink()
        c.commit("Remove drift settings with an active commit binding")
        self.assertEqual(c.git("status", "--short", "--", "openspec/" + drift.CONFIG), "")
        self.assertIn(drift.CONFIG, c.cli("gate", "certify", ok=False)["error"])

    def test_retry_only_when_the_selected_branch_moves(self):
        def publish_and_move(root, project):
            self.assertEqual(project, self.base)
            self.code("sales/fix", "Hotfix arriving during scan")
            return {}

        with patch.object(drift, "published", side_effect=publish_and_move):
            self.assertIn("Integration branch moved", self.cli(ok=False)["error"])
        self.assertFalse(drift.cache_file(self.root).exists())
        self.assertEqual([r["sha"] for r in self.cli()["debt"]], [self.c.git("rev-parse", "HEAD")])

    def shipped_hotfix(self):
        c = self.c
        main, = [name for name in c.git("branch", "--format=%(refname:short)").splitlines()
                 if not name.startswith(("feature/", "release/"))]
        self.app.update(branch="@release", start=c.git("rev-parse", main))
        self.configure()
        c.staged()
        c.planned()
        c.integrate()
        c.publish()
        c.verified("pass")
        self.assertEqual(c.certified()["next"], "release-complete")
        release = c.commit("Certified release")
        cert = json.loads((c.change / ".mspx-state.json").read_bytes())["certify"]
        c.git("switch", main)
        c.git("merge", "--ff-only", "release/one")
        self.app.update(branch=main)
        self.configure()
        c.commit("Monitor main")
        sha = self.code("sales/fix", "Hotfix after shipping the release")
        return main, release, cert, sha

    def test_shallow_history_preserves_the_unchecked_cursor_until_fetch(self):
        main, _, cert, sha = self.shipped_hotfix()
        repo = flow.repo_root(self.root)
        with tempfile.TemporaryDirectory() as temp:
            copy = Path(temp) / "copy"
            subprocess.run(["git", "clone", "-q", "--depth", "1", "--branch", main,
                            repo.as_uri(), str(copy)], check=True)
            self.root = copy / self.root.relative_to(repo)
            report = self.cli()
            self.assertEqual(report["roots"], {})
            row, = report["unchecked"]
            self.assertEqual((row["repo"], row["start"]), ("app", cert["code_revisions"][0]["commit"]))
            self.assertIn("fetch-depth: 0", row["error"])
            self.assertIn("full history", row["error"])
            flow.git_output(copy, "fetch", "--unshallow")
            report = self.cli()
            self.assertFalse(report["unchecked"])
            self.assertEqual([r["sha"] for r in report["debt"]], [sha])

    def test_hotfix_on_main_after_the_certified_release(self):
        c = self.c
        main, release, cert, sha = self.shipped_hotfix()
        for _ in range(2):
            report = self.cli()
            self.assertFalse(report["unchecked"])
            self.assertEqual(report["roots"]["app"]["start"], cert["code_revisions"][0]["commit"])
            self.assertEqual(report["roots"]["app"]["head"], sha)
            self.assertEqual([(r["sha"], r["areas"]) for r in report["debt"]], [(sha, ["sales"])])
        self.assertEqual(c.git("rev-parse", "release/one"), release)
        self.assertEqual(c.git("rev-parse", main), sha)
        self.assertEqual(c.git("branch", "--show-current"), main)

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
        meta["mspx_commits"] = {"db": [head]}
        del meta["mspx_ddl"]
        self.c.write(package.meta, flow.yaml.safe_dump(meta))
        self.c.commit("DDL association without pin")
        with self.assertRaisesRegex(ValueError, "mspx_ddl"):
            drift.check(package)
        package.code_roots = ["."]
        with self.assertRaisesRegex(ValueError, r"db: .*--code-root"):
            drift.check(package)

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
        config = self.path.read_bytes()
        self.path.unlink()
        self.assertIn(drift.CONFIG, c.cli("gate", "certify", ok=False)["error"])
        self.path.write_bytes(config)
        self.decide(sha, "none", "--reason", "Formatting")
        c.commit("reason")
        c.cli("gate", "certify")
        c.write(c.change / "certification-report.md", "EVIDENCE: Recorded checks\ncertification: full\n")
        self.path.unlink()
        self.assertIn(drift.CONFIG, c.cli("record", "certify", ok=False)["error"])
        self.path.write_bytes(config)
        self.assertEqual(c.certified()["next"], "release-complete")
        c.commit("Full certificate")
        self.assertFalse(self.cli()["debt"])
        self.decide(sha, "deferred", "--reason", "Owner reopens", "--due", "2020-12-01")
        c.commit("Correct the decision on an already certified SHA")
        self.assertEqual(self.cli()["debt"][0]["sha"], sha)
        flow.release.start(c.root, "two")
        c.commit("Archive")
        self.assertEqual(self.cli()["debt"][0]["sha"], sha)

    def test_recovered_intent_requires_publication_and_defect_does_not_change_the_spec(self):
        c = self.c
        c.fixture(open_release=False)
        self.root, self.path = c.root, c.root / "openspec" / drift.CONFIG
        c.write(c.root / ".git/info/exclude", "/.work/\n")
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
        flow.release.feature(c.root, "next")
        self.assertEqual(self.cli()["closed"], result["closed"])
        # A local, unmerged decision on the new feature is not release evidence.
        self.decide(first, "deferred", "--reason", "feature-only", "--due", "2030-01-01")
        c.commit("Feature-specific notes")
        self.assertEqual(self.cli()["closed"], result["closed"])
        c.git("switch", "release/one")
        unrelated = self.code("orders/other", "Not in the reviewed package\n\nSpec-Package: one/send")
        self.assertEqual(self.cli()["debt"][0]["sha"], unrelated)
        c.verified("pass")
        self.assertIn(unrelated, c.cli("gate", "certify", ok=False)["error"])

        # Only the configured integration tree is authoritative. HEAD can
        # be detached and the release can carry a newer, unmerged decision.
        remote = c.commit("Verified")
        c.git("update-ref", "refs/remotes/origin/main", remote)
        self.decide(first, "deferred", "--reason", "local only", "--due", "2030-01-01")
        self.app["branch"] = "refs/remotes/origin/main"
        self.configure()
        detached = c.commit("Local release ahead of origin/main")
        c.git("switch", "--detach", detached)
        for _ in range(2):
            report = self.cli()
            self.assertFalse(report["unchecked"])
            self.assertEqual(report["roots"]["app"]["head"], remote)
            self.assertEqual(report["closed"], result["closed"])
            self.assertEqual([r["sha"] for r in report["debt"]], [unrelated])
        self.assertEqual(c.git("rev-parse", "HEAD"), detached)
        self.assertEqual(c.git("branch", "--show-current"), "")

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
        c.write(self.root / "send.txt", "Broken")
        broken = c.commit("late product edit after GREEN")
        self.assertIn("GREEN", self.cli(*args, "#23", ok=False)["errors"][0])
        c.write(self.root / "send.txt", "Sent")
        self.assertEqual(c.git("show", broken + ":send.txt"), "Broken")
        self.assertIn("verified source", self.cli(*args, "#23", ok=False)["errors"][0])
        c.git("restore", "send.txt")
        c.git("switch", "release/one")
        c.git("merge", "--squash", head)
        merged = c.commit("squashed")
        report = self.cli()
        self.assertEqual(report["unassigned"][0]["package"], "one/send")
        self.assertEqual(report["unassigned"][0]["sha"], merged)
        self.assertTrue(report["unassigned"][0]["open"])
