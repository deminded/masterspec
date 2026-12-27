"""Migration must preserve the predecessor, its evidence, and the next sync baseline."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("upgrade_fixture", Path(__file__).with_name("test_workflow_v4.py"))
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)
from algorithm_basis import check_algorithms, fields
from change_projection import update_ownership
import factory_upgrade as upgrade
import workflow


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        c = self.c = fixtures.WorkflowTest()
        self.addCleanup(c.doCleanups)
        c.fixture(open_release=False)
        self.map = c.specs / "03-codemap/00-repo-map.md"
        self.passport = c.specs / "01-requirements/01-system/as-demo.md"
        self.index = c.specs / "00-masterspec-index.md"
        c.write(self.map, "---\ntype: repo-map\n---\n- **URL:** https://example.org/demo.git\n")
        c.write(self.index, "# Index\n## 5. Code\n03-codemap/00-repo-map.md\n## 7. Белые пятна\n- keep\n")
        c.commit("legacy map")
        workflow.release.start(c.root, "one")
        c.commit("start")

    def plan(self, action="drop-codemap", approve=None, decisions=None):
        return upgrade.migrate(self.c.root, action, decisions or {}, approve)

    def test_preview_stale_link_and_rerun(self):
        c = self.c
        original = self.plan()
        self.assertTrue(original["drop_index_section_5"])
        self.assertEqual(c.git("status", "--short"), "")
        c.write(self.passport, self.passport.read_text() + "-> 00-repo-map\n")
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.plan(approve=original["fingerprint"])
        broken = self.plan()
        with self.assertRaisesRegex(ValueError, "00-repo-map"):
            self.plan(approve=broken["fingerprint"])
        self.assertTrue(self.map.exists())
        c.git("restore", "openspec/specs/01-requirements/01-system/as-demo.md")
        sha = self.plan(approve=original["fingerprint"])["base_commit"]
        self.assertEqual(c.git("rev-parse", "HEAD"), sha)
        self.assertIn("https://example.org/demo.git", self.passport.read_text())
        self.assertNotIn("5. Code", self.index.read_text())
        self.assertIn("- keep", self.index.read_text())
        self.assertFalse(self.map.parent.exists())
        self.assertEqual(self.plan(approve=original["fingerprint"])["result"], "already-applied")

    def test_owner_confirmed_alg_and_rule(self):
        c = self.c
        algorithm = c.specs / "02-specifications/03-algorithms/alg-pagination.md"
        c.write(algorithm, "---\ntype: algorithm\nform: procedural\n---\n## Правила\n7. Лимит размера страницы — 100.\n")
        c.write(c.specs / "04-decisions/adr-pages.md", "---\ntype: adr\nstatus: accepted\n---\n# Pages")
        c.write(c.specs / "02-specifications/08-test-cases/tc-int-check.md", "-> alg-pagination#rule-7\n")
        c.commit("pagination")
        plan = self.plan("alg-review")
        self.assertTrue(plan["algorithms"]["alg-pagination"]["used_by"])
        self.assertTrue(plan["debt"])
        decision = {"algorithms": {"alg-pagination": {"basis": "business", "basis_ref": "adr-pages"}}}
        plan = self.plan("alg-review", decisions=decision)
        self.assertFalse(plan["blockers"])
        snapshot = upgrade.spec_slice(c.specs, review=True)
        path = algorithm.relative_to(c.specs).as_posix()
        updated = snapshot | {path: upgrade._header(snapshot[path], **decision["algorithms"]["alg-pagination"])}
        self.assertEqual(check_algorithms(updated, snapshot), ([], []))
        self.assertIn("basis", str(check_algorithms(snapshot, updated)[0]))
        removed = updated | {path: updated[path].split(b"7.")[0]}
        self.assertIn("alg-pagination#rule-7", str(check_algorithms(removed, updated)[0]))
        self.assertTrue(algorithm.exists())

    def test_old_nonempty_map_certificate_hotfix_successor_and_first_sync(self):
        c = self.c
        workflow.release.feature(c.root, "send")
        c.staged()
        c.planned()
        c.integrate()
        c.publish()
        # Model the saved v4 fingerprint, which included the whole original map.
        old = {self.map.relative_to(c.specs).as_posix(): workflow.file_hash(self.map)}
        with patch.object(fixtures.flow.Workflow, "_historical_inputs", (old,), create=True):
            c.verified("pass")
            c.certified()
        engine = workflow.Workflow(c.root, "send")
        engine.load()
        del engine.state["certify"]["formula"]
        workflow.write_json(engine.state_file, engine.state)
        saved = c.commit("previous certificate")
        c.write(c.root / "fix.py", "value = 2\n")
        c.commit("emergency fix")
        workflow.release.start(c.root, "two")
        c.commit("successor")
        report = self.plan()
        self.plan(approve=report["fingerprint"])
        c.commit("bind upgraded base")
        workflow.release.feature(c.root, "send")
        c.staged(outcome="Delivered")
        c.planned()
        c.commit("feature plan")
        c.git("switch", "release/two")
        c.git("merge", "--no-ff", "feature/two/send", "-m", "plan")
        workflow.release.plan_release(c.root, ["send"], [], [])
        c.commit("sync plan")
        c.publish(result="Delivered")
        self.assertTrue(c.git("show", "release/one:openspec/specs/03-codemap/00-repo-map.md"))

        # Checkout of the same predecessor leaves the first archive's local lock.
        c.git("switch", "release/one")
        self.map.unlink()
        c.commit("remove obsolete map above the old certificate")
        self.assertEqual(upgrade.certificate_commit(engine, engine.state["certify"]), saved)
        other = workflow.release.start(c.root, "three")
        self.assertEqual(len(other["archived"]), 1)

    def test_no_map_reads_and_stamp_after_full_only(self):
        c = self.c
        report = self.plan()
        self.plan(approve=report["fingerprint"])
        c.commit("bind base")
        workflow.release.feature(c.root, "send")
        walk = Path.iterdir

        def guarded(path):
            if "03-codemap" in path.parts:
                raise AssertionError("visited legacy map")
            return walk(path)

        self.map.parent.mkdir()
        with patch.object(Path, "iterdir", guarded):
            c.staged()
            c.planned()
            c.integrate()
            c.publish()
            c.verified()
            with self.assertRaisesRegex(ValueError, "certification"):
                upgrade.stamp(c.root)
            c.certified()
            self.assertEqual(upgrade.stamp(c.root)["meta_model_version"], "4.0")
            self.assertEqual(c.cli("status")["next"], "release-complete")

    def test_owner_grants_enum_exception_until_removed(self):
        c = self.c
        api = c.specs / "02-specifications/04-apis/external/api-demo.md"
        c.write(api, "---\ntype: api\ncontract_origin: authored\nsidecar_format: openapi-3.1\n"
                "sidecar: api-demo.openapi.yaml\n---\n## Business-reject codes\n- **Business-reject codes:** OLD\n")
        schema = {"type": "object", "properties": {"code": {"type": "string", "enum": ["OLD"]}}}
        machine = api.with_suffix(".openapi.yaml")
        c.write(machine, json.dumps({"openapi": "3.1.0", "paths": {"/x": {"get": {
            "operationId": "ask", "responses": {"400": {"content": {"application/json": {"schema": schema}}}}}}}}))
        blocked = self.plan()
        self.assertIn("ask", str(blocked["blockers"]))
        choice = {"contracts": {"api-demo": {"keep_enum": ["ask"]}}}
        plan, edits = upgrade.preview(c.root, "drop-codemap", choice)
        self.assertFalse(plan["blockers"])
        upgraded = edits[api.relative_to(c.specs).as_posix()]
        self.assertIn("| ask | OLD | /paths/~1x", upgraded.decode())
        self.assertEqual(fields(upgraded)["legacy_code_enum"], ["ask"])
        self.assertNotIn(machine.relative_to(c.specs).as_posix(), edits)
        block = dict(field="legacy_code_enum", before="[ask]", after="[]")
        cleared = update_ownership(upgraded, block, [])
        self.assertEqual(fields(cleared)["legacy_code_enum"], [])
        with self.assertRaisesRegex(ValueError, "only be removed"):
            update_ownership(cleared, dict(block, before="[]", after="[ask]"), [])

    def test_old_test_link_needs_matching_case_and_test_file(self):
        c = self.c
        trace = self.map.parent / "trace-demo.md"
        c.write(trace, "---\ntype: scenario-trace\n---\n| tc-int-payment#retry | tests/test_pay.py |\n")
        with patch.object(upgrade.test_links, "inventory", return_value={"tc-int-payment#other": ["tests/test_pay.py:5"]}):
            self.assertIn("tc-int-payment#retry", str(self.plan()["blockers"]))
        with patch.object(upgrade.test_links, "inventory", return_value={"tc-int-payment#retry": ["tests/test_pay.py:5"]}):
            self.assertFalse(self.plan()["blockers"])

    def test_interrupted_registry_write_resumes_only_the_approved_commit(self):
        c = self.c
        original_write = workflow.write_json

        def fail_registry(path, data):
            if path.name == ".mspx-release.json":
                raise OSError("interrupted")
            original_write(path, data)

        approved = self.plan()["fingerprint"]
        with patch.object(upgrade.work, "write_json", fail_registry):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.plan(approve=approved)
        applied = c.git("rev-parse", "HEAD")
        with self.assertRaisesRegex(ValueError, "Resume"):
            self.plan(approve=approved, decisions={"unavailable": ["https://example.org/demo.git"]})
        self.assertEqual(self.plan(approve=approved)["base_commit"], applied)
        self.assertEqual(c.git("rev-parse", "HEAD"), applied)
        self.assertEqual(workflow.release.registry(c.root)["base_commit"], applied)

    def test_previous_release_cannot_resume_in_v5(self):
        c = self.c
        data = workflow.release.registry(c.root)
        del data["extension"]
        workflow.write_json(c.root / "openspec/.mspx-release.json", data)
        c.commit("legacy release")
        with self.assertRaisesRegex(ValueError, "original MasterSpec"):
            workflow.release.start(c.root, "one")
        with self.assertRaisesRegex(ValueError, "original MasterSpec"):
            workflow.release.feature(c.root, "wrong")
        self.assertEqual(workflow.release.start(c.root, "two")["release"], "two")

    def test_interrupted_before_commit_preserves_concurrent_edits(self):
        c = self.c
        original = self.map.read_bytes()
        key = self.map.relative_to(c.specs).as_posix()
        pending = {"before": {key: workflow.digest(original)}, "after": {key: None}}
        self.map.write_bytes(original + b"another author\n")
        with self.assertRaisesRegex(ValueError, "concurrent edit"):
            upgrade._rollback(c.root, pending)
        self.assertIn(b"another author", self.map.read_bytes())
        self.map.unlink()
        upgrade._rollback(c.root, pending)
        self.assertEqual(self.map.read_bytes(), original)

    def test_machine_baseline_must_match_the_sync_receipt(self):
        c = self.c
        machine = c.specs / "02-specifications/04-apis/external/api-pay.openapi.yaml"
        c.write(machine, "openapi: 3.1.0\n")
        path = machine.relative_to(c.specs).as_posix()
        receipt = {"baseline_sha": c.commit("machine contract"), "before": {path: workflow.file_hash(machine)}}
        self.assertEqual(workflow.sync_baseline(c.root, receipt, path, ""), machine.read_bytes())
        receipt["before"][path] = "0" * 64
        with self.assertRaisesRegex(ValueError, "Cannot reproduce sync baseline"):
            workflow.sync_baseline(c.root, receipt, path, "")
