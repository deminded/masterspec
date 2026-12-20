"""Exercise compatibility via the installed workflow and release CLI in temporary Git projects."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

fixture_spec = spec_from_file_location('compat_flow_tests', Path(__file__).with_name('test_workflow_v4.py'))
fixtures = module_from_spec(fixture_spec)
fixture_spec.loader.exec_module(fixtures)


def release(root, *args, ok=True):
    out = StringIO()
    err = StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = fixtures.flow.release.main(["--root", str(root), *args])
    if code != (0 if ok else 1):
        raise AssertionError(out.getvalue() + err.getvalue())
    return json.loads(out.getvalue() if ok else err.getvalue())


class CompatibilityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.specs = self.root / "openspec/specs"
        self.folder = self.specs / "02-specifications/05-data"
        self.folder.mkdir(parents=True)
        (self.root / "openspec/changes").mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "core.autocrlf", "false")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], text=True).strip()

    def legacy(self, slug, machine=None, style="block", fmt="json", origin=""):
        filename = machine or slug + ".schema.json"
        schema = ('schema:\r\n  format: ' + fmt + '\r\n  file: ' + filename
                  if style == "block" else 'schema: {format: ' + fmt + ', file: ' + filename + '}')
        path = self.folder / (slug + ".md")
        text = "\ufeff---\r\ntype: data-schema\r\nslug: " + slug + "\r\n" + schema + "\r\n" + origin
        path.write_bytes((text + "# unrelated comment\r\nstatus: actual\r\n---\r\n# Модель\r\n").encode())
        blob = self.folder / filename
        blob.write_bytes(b'{"$schema":"https://json-schema.org/draft/2020-12/schema","type":"object"}\n')
        return path, blob

    def test_preflight_deterministic_advisory_and_shared_owners(self):
        a, machine = self.legacy("data-z", "shared.json")
        b, _ = self.legacy("data-a", "shared.json", style="flow")
        self.git("add", ".")
        self.git("commit", "-qm", "legacy baseline")
        sha = self.git("rev-parse", "HEAD")
        pre = release(self.root, "preflight")
        self.assertEqual(release(self.root, "preflight"), pre)
        self.assertEqual([i["path"] for i in pre["issues"]], [p.relative_to(self.specs).as_posix() for p in (b, a)])
        self.assertTrue(all("shared sidecar" in " ".join(i["reasons"]) for i in pre["issues"]))
        self.assertIn("shared sidecar", release(self.root, "migrate-sidecar", a.relative_to(self.specs).as_posix(), ok=False)["error"])
        start = release(self.root, "start", "r1")
        self.assertEqual(start["compatibility"], pre)
        self.assertEqual(start["base_commit"], sha)
        self.assertEqual(self.git("diff", "--name-only", sha, "--", "openspec/specs"), "")

    def test_preflight_distinguishes_broken_dependencies_from_shared_sidecar_warnings(self):
        owners = [self.legacy(name, "shared.json")[0] for name in ("data-a", "data-b")]
        broken = self.folder / "data-request.md"
        broken.write_text("---\ntype: data-schema\nprovenance:\n- source-a\n"
                          "provenance:\n- source-b\n---\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "existing factory with mixed compatibility findings")

        pre = release(self.root, "preflight")
        self.assertFalse(pre["compatible"])
        self.assertIn("Before the first /mspx-release start", pre["guidance"])
        issues = {item["path"]: item for item in pre["issues"]}
        issue = issues[broken.relative_to(self.specs).as_posix()]
        self.assertIn("duplicate provenance", " ".join(issue["reasons"]))
        self.assertEqual(issue["review_impact"], {"as_target": "blocker", "as_dependency": "blocker"})
        for owner in owners:
            issue = issues[owner.relative_to(self.specs).as_posix()]
            self.assertIn("shared sidecar", " ".join(issue["reasons"]))
            self.assertEqual(issue["review_impact"], {"as_target": "blocker", "as_dependency": "warning"})
        self.assertEqual(release(self.root, "start", "r1")["compatibility"], pre)

    def test_migration_preserves_bom_newlines_body_and_machine_validates_fingerprint(self):
        p, blob = self.legacy("data-probe")
        doc = p.relative_to(self.specs).as_posix()
        raw, before = blob.read_bytes(), p.read_bytes()
        self.git("add", ".")
        self.git("commit", "-qm", "source")
        plan = release(self.root, "migrate-sidecar", doc)
        self.assertEqual(plan["sidecar_sha256"], sha256(raw).hexdigest())
        self.assertEqual(plan["sidecar_format"], "json-schema")
        self.assertEqual(p.read_bytes(), before)
        blob.write_bytes(raw + b" ")
        self.assertIn("preview changed", release(self.root, "migrate-sidecar", doc, "--apply", plan["fingerprint"], ok=False)["error"])
        self.assertEqual(p.read_bytes(), before)
        blob.write_bytes(raw)
        result = release(self.root, "migrate-sidecar", doc, "--apply", plan["fingerprint"])
        self.assertEqual(result["status"], "migrated")
        self.assertEqual(p.read_bytes(), before.replace(plan["before"].encode(), plan["after"].encode(), 1))
        self.assertEqual(blob.read_bytes(), raw)
        self.assertEqual(release(self.root, "migrate-sidecar", doc, "--apply", plan["fingerprint"])["status"], "already-current")
        self.assertTrue(release(self.root, "preflight")["compatible"])

    def test_migration_refuses_modified_import_and_registered_baseline(self):
        p, _ = self.legacy("data-p", origin="contract_origin: imported\r\ncontract_source: {uri: x, revision: abc, sha256: wrong}\r\n")
        doc = p.relative_to(self.specs).as_posix()
        self.assertIn("SHA-256", release(self.root, "migrate-sidecar", doc, ok=False)["error"])
        self.legacy("data-p", style="flow", fmt="json-schema")
        self.git("add", ".")
        self.git("commit", "-qm", "baseline")
        plan = release(self.root, "migrate-sidecar", doc)
        source = self.git("branch", "--show-current")
        release(self.root, "start", "r2", "--branch", "release-r2")
        self.assertIn("before release start", release(self.root, "migrate-sidecar", doc, "--apply", plan["fingerprint"], ok=False)["error"])
        self.assertFalse(release(self.root, "preflight")["compatible"])
        self.git("add", "openspec/.mspx-release.json")
        self.git("commit", "-qm", "register release")
        self.git("switch", "-q", source)
        error = release(self.root, "migrate-sidecar", doc, "--apply", plan["fingerprint"], ok=False)["error"]
        self.assertIn("refs/heads/release-r2", error)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_migration_infers_openapi_from_content_and_checks_structure(self):
        p = self.folder / "api-probe.md"
        p.write_text("---\ntype: api\nslug: api-probe\nschema: {format: yaml, file: api-probe.openapi.yaml}\n---\n# API\n", encoding="utf-8")
        blob = p.with_name("api-probe.openapi.yaml")
        blob.write_text("openapi: 3.0.3\n", encoding="utf-8")
        doc = p.relative_to(self.specs).as_posix()
        self.assertIn("info", release(self.root, "migrate-sidecar", doc, ok=False)["error"])
        blob.write_text("openapi: 3.0.3\ninfo: {title: T, version: v1}\npaths: {}\n", encoding="utf-8")
        self.assertEqual(release(self.root, "migrate-sidecar", doc)["sidecar_format"], "openapi")
        blob.write_text("data: arbitrary\n", encoding="utf-8")
        self.assertIn("version marker", release(self.root, "migrate-sidecar", doc, ok=False)["error"])


class DependencyTest(unittest.TestCase):
    def test_foreign_shared_bytes_pinned_but_direct_or_unsafe_targets_block(self):
        t = fixtures.WorkflowTest()
        t.setUp()
        self.addCleanup(t.doCleanups)
        t.staged()
        prefix = "02-specifications/04-apis/internal/"
        for slug in ("api-first", "api-second"):
            path = t.specs / (prefix + slug + ".md")
            t.write(path, f"---\ntype: api\nslug: {slug}\nscope: internal\nsidecar_format: openapi\nsidecar: shared.openapi.yaml\n---\n# API\n-> fn-send\n")
        machine = t.specs / (prefix + "shared.openapi.yaml")
        t.write(machine, "version: one\n")
        status = t.cli("status")
        self.assertEqual(status["next"], "test-plan")
        self.assertIn("shared sidecar", " ".join(status["warnings"]))
        t.approved()
        t.write(machine, "version: two\n")
        self.assertEqual(t.cli("status")["checks"]["review"], "stale")
        change = t.change / "change.md"
        t.write(change, change.read_text(encoding="utf-8").replace(fixtures.TARGET, prefix+"api-first.md").replace("| function | fn-send |", "| api | api-first |"))
        status = t.cli("status")
        self.assertEqual((status["next"], status["checks"]["review"]), ("resolve-inputs", "blocked"))
        self.assertIn("api-first", t.cli("begin", "review", ok=False)["error"])
        path = t.specs / (prefix + "api-second.md")
        path.write_bytes(path.read_bytes().replace(b"shared.openapi.yaml", b"../escape.yaml"))
        t.write(change, change.read_text(encoding="utf-8").replace(prefix+"api-first.md",fixtures.TARGET).replace("| api | api-first |", "| function | fn-send |"))
        status = t.cli("status")
        self.assertEqual(status["next"], "resolve-inputs")
        self.assertIn("api-second", " ".join(status["blockers"]))
        path.write_bytes(b"\xff bad metadata\n-> fn-send\n")
        self.assertEqual(t.cli("status")["next"], "resolve-inputs")
