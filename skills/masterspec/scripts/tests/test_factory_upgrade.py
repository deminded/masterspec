"""Migration must preserve the predecessor, its evidence, and the next sync baseline."""
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("upgrade_fixture", Path(__file__).with_name("test_workflow_v4.py"))
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)
from operation_codes import read_codes
from algorithm_basis import check_algorithms, fields
from change_projection import update_ownership
import factory_upgrade as upgrade
import workflow


STEP = """## Шаги выполнения
1. **Действие:** Отправить заказ. <!-- step:accepted -->
   **Тестовые данные:** Заказ 42
   **Ожидаемый результат:** Сервис вернул HTTP 201.
"""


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

    def test_index_links_keep_source_lines_when_section_five_is_removed(self):
        c = self.c
        url = "https://git.corp/shop/blob/main/openspec/specs/03-codemap/00-repo-map.md"
        head = "# Index\r\n- before 00-repo-map\r\n"
        old = f"## 5. Code\r\n- 00-repo-map\r\n- {url}\r\n"
        tail = f"## 7. Белые пятна\r\n- keep\r\n- after 00-repo-map\r\n- {url}\r\n"
        self.index.write_bytes((head + old + tail).encode())
        c.commit("Index links across the removed section")
        workflow.release.start(c.root, "two")
        c.commit("Open successor")
        plan = self.plan(decisions={"unavailable": ["https://example.org/demo.git"]})
        self.assertEqual(plan["blockers"], [
            "00-masterspec-index.md:2: - before 00-repo-map",
            "00-masterspec-index.md:8: - after 00-repo-map",
        ])
        self.assertEqual(plan["warnings"], [
            f"00-masterspec-index.md:9: review remote link to the legacy map: {url}",
        ])
        self.assertEqual(upgrade._index_without_map(self.index.read_bytes()), (head + tail).encode())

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
        registry = workflow.release.registry(c.root)
        del registry["extension"]
        workflow.write_json(c.root / "openspec/.mspx-release.json", registry)
        saved = c.commit("previous certificate")
        self.assertEqual(c.cli("status")["next"], "release-complete")
        c.write(self.index, self.index.read_text() + "\nNew owner contact\n")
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
        c.write(c.specs / "02-specifications/08-test-cases/tc-int-payment.md", STEP.replace("accepted", "retry"))
        c.commit("Track the case")
        workflow.release.start(c.root, "two")
        c.commit("Successor")
        trace = self.map.parent / "trace-demo.md"
        c.write(trace, "---\ntype: scenario-trace\n---\n| tc-int-payment#retry | tests/test_pay.py |\n")
        with patch.object(upgrade.test_links, "inventory", return_value={"tc-int-payment#other": ["tests/test_pay.py:5"]}):
            self.assertIn("tc-int-payment#retry", str(self.plan()["blockers"]))
        with patch.object(upgrade.test_links, "inventory", return_value={"tc-int-payment#retry": ["old/tests/test_pay.py:5"]}):
            self.assertIn("tc-int-payment#retry", str(self.plan()["blockers"]))
        with patch.object(upgrade.test_links, "inventory", return_value={"tc-int-payment#retry": ["tests/test_pay.py:5"]}):
            self.assertFalse(self.plan()["blockers"])

    def test_trace_cannot_confirm_a_missing_case_even_with_matching_test(self):
        c = self.c
        link = "tc-int-no-such-case#no-such-step"
        trace = self.map.parent / "trace-orders.md"
        c.write(trace, f"| Грань | Автотест |\n|---|---|\n| {link} | tests/test_orders.py |\n")
        c.write(c.root / "tests/test_orders.py", f"# mspx:tc {link}\ndef test_orders(): pass\n")
        c.commit("Matching marker without a case")
        workflow.release.start(c.root, "two")
        head = c.commit("Successor")
        plan = self.plan()
        self.assertIn(f"tests/test_orders.py:1: mspx:tc {link}", str(plan["blockers"]))
        self.assertIn("missing test case", str(plan["blockers"]))
        self.assertFalse(plan["test_links"]["03-codemap/trace-orders.md:3"]["found"])
        with self.assertRaisesRegex(ValueError, "missing test case"):
            self.plan(approve=plan["fingerprint"])
        self.assertTrue(trace.is_file())
        self.assertTrue(self.map.is_file())
        self.assertEqual(c.git("rev-parse", "HEAD"), head)
        self.assertEqual(c.git("status", "--short"), "")

    def test_ignored_case_cannot_replace_the_committed_trace(self):
        c = self.c
        c.write(c.root / ".gitignore", "tc-int-orders.md\n")
        c.write(c.specs / "02-specifications/08-test-cases/tc-int-orders.md", STEP)
        c.write(self.map.parent / "trace-orders.md", "| tc-int-orders#accepted | tests/test_orders.py |\n")
        c.write(c.root / "tests/test_orders.py", "# mspx:tc tc-int-orders#accepted\n")
        c.commit("Trace and marker with a local-only case")
        workflow.release.start(c.root, "two")
        c.commit("Successor")
        plan = self.plan()
        self.assertIn("tests/test_orders.py:1: mspx:tc tc-int-orders#accepted", str(plan["blockers"]))
        with self.assertRaisesRegex(ValueError, "untracked test case"):
            self.plan(approve=plan["fingerprint"])
        self.assertTrue(self.map.exists())

    def test_local_step_hidden_from_git_cannot_confirm_a_trace(self):
        c = self.c
        path = "openspec/specs/02-specifications/08-test-cases/tc-int-orders.md"
        c.write(c.root / path, STEP.replace("accepted", "pending"))
        c.write(self.map.parent / "trace-orders.md", "| tc-int-orders#accepted | tests/test_orders.py |\n")
        c.write(c.root / "tests/test_orders.py", "# mspx:tc tc-int-orders#accepted\n")
        c.commit("Step missing in the published case")
        workflow.release.start(c.root, "two")
        c.commit("Successor")
        c.git("update-index", "--assume-unchanged", path)
        c.write(c.root / path, STEP)
        self.assertEqual(c.git("status", "--short"), "")
        plan = self.plan()
        self.assertIn("HEAD", str(plan["blockers"]))
        self.assertFalse(plan["test_links"]["03-codemap/trace-orders.md:1"]["found"])
        with self.assertRaisesRegex(ValueError, "tc-int-orders#accepted"):
            self.plan(approve=plan["fingerprint"])
        self.assertTrue(self.map.exists())

    def test_trace_steps_cannot_invent_a_step_or_use_an_unmarked_case(self):
        c = self.c
        case = c.specs / "01-requirements/08-test-cases/tc-acc-orders.md"
        trace = self.map.parent / "trace-orders.md"
        address = "03-codemap/trace-orders.md:3"
        link = "tc-acc-orders#accepted"
        decisions = {"trace_steps": {address: link}}
        c.write(trace, "| Грань | Автотест |\n|---|---|\n| Подтверждение | tests/test_orders.py |\n")
        c.write(c.root / "tests/test_orders.py", f"# mspx:tc {link}\ndef test_orders(): pass\n")
        c.write(case, STEP)
        c.commit("Prepare the named step before opening the successor")
        workflow.release.start(c.root, "two")
        c.commit("Successor")
        for body in (STEP.replace("accepted", "another"), STEP.replace("<!-- step:accepted -->", ""),
                     "## Шаги\n1. Отправить заказ.\n", STEP + STEP):
            with self.subTest(body=body):
                c.write(case, body)
                plan = self.plan(decisions=decisions)
                self.assertIn(f"tests/test_orders.py:1: mspx:tc {link}", str(plan["blockers"]))
                self.assertFalse(plan["test_links"][address]["found"])
                if "accepted" not in body:
                    self.assertIn("кейс есть, шаг не размечен", str(plan["blockers"]))
        c.write(case, STEP)
        plan = self.plan(decisions=decisions)
        self.assertFalse(plan["blockers"])
        self.assertEqual(plan["test_links"][address]["found"], {link: ["tests/test_orders.py:1"]})
        self.assertEqual(self.plan(approve=plan["fingerprint"], decisions=decisions)["result"], "applied")
        self.assertFalse(trace.exists())

    def test_trace_validates_every_matching_marker_but_ignores_unrelated_tests(self):
        c = self.c
        c.write(c.specs / "02-specifications/08-test-cases/tc-int-orders.md", STEP)
        c.write(self.map.parent / "trace-orders.md", "| tc-int-orders | tests/test_orders.py |\n")
        c.write(c.root / "tests/test_orders.py",
                "# mspx:tc tc-int-orders#accepted\n# mspx:tc tc-int-orders#absent\n")
        c.write(c.root / "tests/test_elsewhere.py", "# mspx:tc tc-int-orders#unrelated\n")
        c.commit("One real and one dangling target in the traced file")
        workflow.release.start(c.root, "two")
        c.commit("Successor")
        plan = self.plan()
        self.assertIn("tests/test_orders.py:2: mspx:tc tc-int-orders#absent", str(plan["blockers"]))
        self.assertNotIn("unrelated", str(plan["blockers"]))
        self.assertEqual(plan["test_links"]["03-codemap/trace-orders.md:1"]["found"],
                         {"tc-int-orders#accepted": ["tests/test_orders.py:1"]})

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

    def test_map_references_in_contract_and_approved_repair(self):
        c = self.c
        api = c.specs / "02-specifications/04-apis/external/api-demo.md"
        c.write(api, "---\ntype: api\nsidecar_format: OpenAPI-3.1\nsidecar: api-demo.openapi.yaml\n---\n# API\n")
        machine = api.with_suffix(".openapi.yaml")
        c.write(machine, "openapi: 3.1.0\npaths: {}\nexternalDocs:\n  url: ../../../03-codemap/00-repo-map.md\n")
        c.commit("legacy machine link")
        workflow.release.start(c.root, "two")
        c.commit("successor")
        blocked = self.plan()
        with self.assertRaisesRegex(ValueError, "drop-codemap"):
            workflow.release.feature(c.root, "premature")
        self.assertIn("api-demo.openapi.yaml:4", str(blocked["blockers"]))
        with self.assertRaisesRegex(ValueError, "api-demo.openapi.yaml"):
            self.plan(approve=blocked["fingerprint"])
        c.write(machine, "openapi: 3.1.0\npaths: {}\nexternalDocs:\n  url: https://example.org/demo.git\n")
        repair = c.commit("resolve machine reference in successor")
        plan = self.plan()
        self.assertFalse(plan["blockers"])
        self.assertEqual(plan["preparation"]["head"], repair)
        c.commit("unreviewed commit")
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.plan(approve=plan["fingerprint"])
        self.assertEqual(self.plan(approve=self.plan()["fingerprint"])["result"], "applied")

    def test_mermaid_click_blocks_map_removal(self):
        c = self.c
        scenario = c.specs / "02-specifications/02-scenarios/scn-delivery.md"
        target = "../../03-codemap/00-repo-map.md"
        diagram = ("---\ntype: scenario\nnotation: workflow\nslug: scn-delivery\n---\n# Выдача\n"
                   '```mermaid\nflowchart TD\n A -->|"[outcome:done] Готово"| B\n'
                   f' click B "{target}" "Адрес репозитория"\n```\n')
        c.write(scenario, diagram)
        c.commit("Legacy diagram")
        workflow.release.start(c.root, "two")
        c.commit("Successor")
        self.assertTrue((scenario.parent / target).is_file())
        plan = self.plan()
        self.assertIn("scn-delivery.md:10: click B", str(plan["blockers"]))
        with self.assertRaisesRegex(ValueError, "scn-delivery.md:10"):
            self.plan(approve=plan["fingerprint"])
        self.assertTrue(self.map.exists())
        c.write(scenario, diagram.replace(target, "https://example.org/docs/00-repo-map.html"))
        c.commit("Redirect diagram outside the factory")
        repaired = self.plan()
        self.assertFalse(repaired["blockers"])
        self.assertIn("scn-delivery.md:10", str(repaired["preparation"]))
        self.assertEqual(self.plan(approve=repaired["fingerprint"])["result"], "applied")

    def test_directory_url_blocks_map_removal(self):
        c = self.c
        api = c.specs / "02-specifications/04-apis/external/api-demo.md"
        c.write(api, "---\ntype: api\nsidecar_format: OpenAPI-3.1\nsidecar: api-demo.openapi.yaml\n---\n# API\n")
        machine = api.with_suffix(".openapi.yaml")
        target = "../../../03-codemap"
        c.write(machine, "openapi: 3.1.0\npaths: {}\nexternalDocs:\n  url: " + target + "\n")
        c.commit("API documentation points to the map directory")
        workflow.release.start(c.root, "two")
        c.commit("Successor")
        self.assertTrue((machine.parent / target).is_dir())
        plan = self.plan()
        self.assertIn("api-demo.openapi.yaml:4: url: " + target, str(plan["blockers"]))
        with self.assertRaisesRegex(ValueError, "api-demo.openapi.yaml:4"):
            self.plan(approve=plan["fingerprint"])
        self.assertTrue(self.map.is_file())

    def test_map_link_targets_distinguish_local_and_external_documents(self):
        source = "02-specifications/02-scenarios/scn-delivery.md"
        removed = ["03-codemap/00-repo-map.md"]
        for url in ("../../03-codemap?view=all", "../../03%2Dcodemap/#info", "../../03-codemap/00-repo-map.md",
                    "../../03-codemap/.", "../../../specs/03-codemap", "openspec/specs/03-codemap/00-repo-map.md"):
            with self.subTest(url=url):
                self.assertTrue(list(upgrade._references(source, f"[Docs]({url})".encode(), removed)))
        text = ("[Docs](https://example.org/docs/00-repo-map.html)\n"
                "https://example.org/03-codemap/00-repo-map.md\n"
                "[Other](../../03-codemap-archive/)\n"
                "[Another](../elsewhere/03-codemap/00-repo-map.md)\n"
                "```md\n-> 00-repo-map\n```\n"
                '```mermaid\n%% click B "../../03-codemap"\n```\n')
        self.assertFalse(list(upgrade._references(source, text.encode(), removed)))

    def test_git_map_url_is_a_warning_and_can_be_repaired(self):
        c = self.c
        git_url = "https://git.corp/my%20team/shop/-/blob/main/openspec/specs/03-codemap/00-repo-map.md"
        external = "https://example.org/docs/00-repo-map.html"
        text = self.passport.read_text() + f"\n[Map]({git_url})\n[Docs]({external})\n"
        c.write(self.passport, text)
        c.commit("Links to Git and external documentation")
        workflow.release.start(c.root, "two")
        c.commit("Successor")
        plan = self.plan()
        self.assertFalse(plan["blockers"])
        self.assertEqual(len(plan["warnings"]), 1)
        self.assertIn(git_url, plan["warnings"][0])
        self.assertIn("as-demo.md:", plan["warnings"][0])
        c.write(self.passport, text.replace(external, "https://example.org/unrelated"))
        c.commit("Unrelated URL change")
        self.assertIn("preparation", str(self.plan()["blockers"]))
        c.write(self.passport, text.replace(git_url, "https://git.corp/team/shop"))
        c.commit("Replace obsolete Git URL")
        repaired = self.plan()
        self.assertFalse(repaired["warnings"])
        self.assertFalse(repaired["blockers"])
        self.assertIn(git_url, str(repaired["preparation"]))
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.plan(approve=plan["fingerprint"])
        self.assertEqual(self.plan(approve=repaired["fingerprint"])["result"], "applied")

    def test_trace_repair_accepts_only_the_broken_test_cell_and_rechecks_markers(self):
        c = self.c
        c.write(c.specs / "02-specifications/08-test-cases/tc-int-orders.md", STEP)
        trace = self.map.parent / "trace-orders.md"
        test = c.root / "tests/test_orders.py"
        case = "tc-int-orders#accepted"
        marker = f"# mspx:tc {case}\ndef test_orders():\n    assert True\n"
        c.write(test, marker)
        old = ("---\ntype: scenario-trace\n---\n| Грань | Автотест |\n|---|---|\n"
               f"| {case} | неизвестно |\n| {case} | tests/test_orders.py |\n")
        c.write(trace, old)
        c.commit("Unresolved test link")
        workflow.release.start(c.root, "two")
        c.commit("Successor")
        self.assertIn("trace-orders.md:6", str(self.plan()["blockers"]))
        fixed = old.replace("неизвестно", "tests/test_orders.py")
        for invalid in (old.replace("неизвестно", "—"), fixed.replace("accepted", "unrelated", 1),
                        fixed + "Other changes\n", fixed.replace("Грань", "Описание"),
                        fixed.replace("tests/test_orders.py |\n", "`tests/test_orders.py` |\n")):
            with self.subTest(invalid=invalid):
                c.write(trace, invalid)
                c.commit("Unauthorized change")
                self.assertIn("preparation", str(self.plan()["blockers"]))
        c.write(trace, fixed)
        c.commit("Repair only the reported test cell")
        plan = self.plan()
        self.assertFalse(plan["blockers"])
        self.assertIn("trace-orders.md:6", str(plan["preparation"]))
        self.assertIn("tests/test_orders.py", str(plan["preparation"]))
        self.assertIn("tests/test_orders.py", str(plan["test_links"]))
        c.write(test, "# No marker\n")
        c.commit("Lose the test marker")
        self.assertIn("Missing mspx:tc marker", str(self.plan()["blockers"]))
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.plan(approve=plan["fingerprint"])
        self.assertTrue(trace.is_file())
        c.write(test, marker)
        c.commit("Restore the linked test")
        self.assertEqual(self.plan(approve=self.plan()["fingerprint"])["result"], "applied")
        self.assertFalse(trace.exists())

    def test_legacy_missing_id_enumerates_and_requires_a_narrow_repair(self):
        c = self.c
        api = c.specs / "02-specifications/04-apis/external/api-demo.md"
        c.write(api, "---\ntype: api\ncontract_origin: authored\n"
                "schema: {format: openapi-3.1, file: api-demo.openapi.yaml}\n---\n"
                "## Business-reject codes\n- **Business-reject codes:** OLD\n")
        sidecar = api.with_suffix(".openapi.yaml")
        raw = ("openapi: 3.1.0\npaths:\n  /ask:\n    get:\n      responses:\n        '400':\n"
               "          description: Rejected\n          content:\n            application/json:\n"
               "              schema:\n                type: object\n"
               "                properties: {code: {type: string, enum: [OLD]}}\n")
        raw = raw.replace("Rejected", "NO")
        c.write(sidecar, raw)
        c.commit("Legacy API without operationId")
        workflow.release.start(c.root, "two")
        c.commit("Successor")
        pointer = "/paths/~1ask/get"
        plan = self.plan()
        self.assertIn("operationId", str(plan["blockers"]))
        self.assertIn(pointer, str(plan["blockers"]))
        contract = plan["contracts"]["api-demo"]
        self.assertEqual(contract["operations"], [])
        self.assertEqual(list(contract["enums"][pointer].values()), [["OLD"]])
        with self.assertRaisesRegex(ValueError, "operationId"):
            self.plan(approve=plan["fingerprint"])
        fixed = raw.replace("      responses:", "      operationId: ask\n      responses:")
        c.write(sidecar, fixed.replace("NO", "OFF"))
        c.commit("Attempt an unrelated API edit")
        self.assertIn("preparation", str(self.plan()["blockers"]))
        c.write(sidecar, fixed)
        c.commit("Name the missing operation")
        self.assertIn("retain or remove", str(self.plan()["blockers"]))
        choice = {"contracts": {"api-demo": {"keep_enum": ["ask"]}}}
        repaired = self.plan(decisions=choice)
        self.assertFalse(repaired["blockers"])
        self.assertIn(pointer, str(repaired["preparation"]))
        self.assertEqual(self.plan(approve=repaired["fingerprint"], decisions=choice)["result"], "applied")
        self.assertIn("| ask | OLD |", api.read_text())
        self.assertEqual(fields(api.read_bytes())["legacy_code_enum"], ["ask"])

    def test_nested_legacy_enum_waits_for_the_owner(self):
        c = self.c
        api = c.specs / "02-specifications/04-apis/external/api-demo.md"
        machine = api.with_suffix(".openapi.yaml")
        head = "---\ntype: api\ncontract_origin: authored\nschema: {format: openapi-3.1, file: api-demo.openapi.yaml}\n---\n"
        c.write(api, head + "## Business-reject codes\n- **Business-reject codes:** OLD\n")
        c.write(machine, "openapi: 3.1.0\npaths:\n  /ask:\n    get:\n      operationId: ask\n      responses:\n"
                "        '400':\n          description: Rejected\n          content:\n            application/json:\n"
                "              schema:\n                type: object\n                properties:\n"
                "                  error: {type: object, properties: {code: {type: string, enum: [OLD]}}}\n")
        c.commit("Legacy API with a nested code")
        workflow.release.start(c.root, "two")
        c.commit("Successor")
        pointer = ("/paths/~1ask/get/responses/400/content/application~1json/schema"
                   "/properties/error/properties/code")
        plan = self.plan()
        self.assertEqual(plan["contracts"]["api-demo"]["unassigned_enums"], {"ask": {pointer: ["OLD"]}})
        self.assertIn("ask has nested code enums", str(plan["blockers"]))

        dismissed = self.plan(decisions={"contracts": {"api-demo": {"fields": {"ask": "—"}}}})
        self.assertFalse(dismissed["blockers"])
        self.assertIn("no code at the response root", str(dismissed["debt"]))

        choice = {"fields": {"ask": pointer}}
        decisions = {"contracts": {"api-demo": choice}}
        self.assertIn("retain or remove", str(self.plan(decisions=decisions)["blockers"]))
        choice["keep_enum"] = ["ask"]
        named = self.plan(decisions=decisions)
        self.assertFalse(named["blockers"])
        self.assertEqual(self.plan(approve=named["fingerprint"], decisions=decisions)["result"], "applied")
        self.assertIn(f"| ask | OLD | {pointer} |", api.read_text(encoding="utf-8"))

    def nested_api(self, body):
        """Two operations: a root code in 200 must not hide the nested code in 400."""
        c = self.c
        api = c.specs / "02-specifications/04-apis/external/api-demo.md"
        c.write(api, "---\ntype: api\ncontract_origin: authored\nsidecar_format: openapi-3.1\n"
                "sidecar: api-demo.openapi.yaml\n---\n" + body)

        def answer(properties):
            return {"description": "Answer", "content": {"application/json": {"schema": {"properties": properties}}}}

        text = {"type": "string"}
        nested = {"properties": {"code": text | {"enum": ["OLD"]}, "reason": text}}
        ask = {"operationId": "ask", "responses": {"200": answer({"code": text}), "400": answer({"error": nested})}}
        find = {"operationId": "find", "responses": {"200": answer({"code": text})}}
        c.write(api.with_suffix(".openapi.yaml"), json.dumps(
            {"openapi": "3.1.0", "paths": {"/ask": {"get": ask}, "/find": {"get": find}}}))
        c.commit("API with nested codes")
        workflow.release.start(c.root, "two")
        c.commit("Successor")
        base = "/paths/~1ask/get/responses/400/content/application~1json/schema/properties/error/properties/"
        return api, base

    def test_current_registry_reports_nested_enum_without_rewriting_it(self):
        table = ("## Business-reject codes\n| operationId | Коды | Поле enum |\n|---|---|---|\n"
                 "| find | N/A | — |\n| ask | STALE | — |\n")
        api, base = self.nested_api(table)
        for decisions in ({}, {"contracts": {"api-demo": {"fields": {"ask": base + "code"}, "codes": {"ask": ["OLD"]}}}}):
            with self.subTest(decisions=decisions):
                plan = self.plan(decisions=decisions)
                self.assertEqual(plan["blockers"], [])
                self.assertIn(f"ask has nested code enums ['{base}code']", str(plan["debt"]))
        before = api.read_bytes()
        self.assertEqual(self.plan(approve=self.plan()["fingerprint"])["result"], "applied")
        self.assertEqual(api.read_bytes(), before)

    def test_valid_neighbour_enum_does_not_turn_the_note_into_a_dead_end(self):
        api, base = self.nested_api("## Business-reject codes\n| operationId | Коды | Поле enum |\n|---|---|---|\n")
        machine = api.with_suffix(".openapi.yaml")
        doc = json.loads(machine.read_text())
        doc["paths"]["/ask"]["get"]["responses"].pop("200")
        field = doc["paths"]["/find"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
        field["properties"]["code"]["enum"] = ["BUSY"]
        raw = json.dumps(doc).encode()
        pointer = "/paths/~1find/get/responses/200/content/application~1json/schema/properties/code"
        head = f"---\ncontract_origin: imported\ncontract_source: {{sha256: {upgrade.work.digest(raw)}}}\n"
        text = (head + "sidecar_format: openapi-3.1\nsidecar: api-demo.openapi.yaml\n---\n## Business-reject codes\n"
                f"| operationId | Коды | Поле enum |\n|---|---|---|\n| ask | OLD | — |\n| find | BUSY | {pointer} |\n")
        report, edits = dict(blockers=[], debt=[], contracts={}), {}
        name = "02-specifications/04-apis/external/api-demo.md"
        upgrade._contracts({name: text.encode(), name[:-2] + "openapi.yaml": raw}, {}, report, edits)
        self.assertEqual((report["blockers"], edits), ([], {}))
        self.assertIn("ask has nested code enums", str(report["debt"]))

    def test_nested_enum_without_any_registry_is_not_skipped(self):
        self.nested_api("## Описание\nБез таблицы.\n")
        plan = self.plan()
        self.assertEqual(plan["blockers"], [])
        self.assertIn("ask has nested code enums", str(plan["debt"]))

    def test_success_root_code_does_not_hide_a_nested_reject(self):
        api, base = self.nested_api("## Business-reject codes\n- **Business-reject codes:** OLD\n")
        self.assertIn("ask has nested code enums", str(self.plan()["blockers"]))
        choice = {"codes": {"ask": ["OLD"], "find": []}, "fields": {"ask": "#" + base + "reason"}}
        decisions = {"contracts": {"api-demo": choice}}
        plan = self.plan(decisions=decisions)
        self.assertEqual(plan["blockers"], [])
        self.assertEqual(self.plan(approve=plan["fingerprint"], decisions=decisions)["result"], "applied")
        text = api.read_text(encoding="utf-8")
        self.assertIn(f"| ask | OLD | {base}reason |", text)
        self.assertEqual(read_codes(text, api.with_suffix(".openapi.yaml").read_bytes()).errors, [])

    def test_imported_id_repair_accepts_only_the_new_contract_digest(self):
        c = self.c
        api = c.specs / "02-specifications/04-apis/external/api-demo.md"
        machine = api.with_suffix(".openapi.yaml")
        raw = ("openapi: 3.1.0\npaths:\n  /ask:\n    get:\n      responses:\n        '400':\n"
               "          description: Rejected\n          content:\n            application/json:\n"
               "              schema:\n                type: object\n"
               "                properties: {code: {type: string, enum: [OLD]}}\n")
        c.write(machine, raw)
        previous = workflow.file_hash(machine)
        companion = ("---\ntype: api\ncontract_origin: imported\n"
                     f"contract_source: {{uri: partner, sha256: {previous}}}\n"
                     "sidecar_format: openapi-3.1\nsidecar: api-demo.openapi.yaml\n---\n"
                     "## Business-reject codes\n- **Business-reject codes:** OLD\n")
        c.write(api, companion)
        c.commit("Imported machine without an ID")
        workflow.release.start(c.root, "two")
        c.commit("Successor")
        self.assertIn("operationId", str(self.plan()["blockers"]))
        c.write(machine, raw.replace("      responses:", "      operationId: ask\n      responses:"))
        c.commit("Receive updated contract from partner")
        self.assertIn("sha256", str(self.plan()["blockers"]))
        updated = companion.replace(previous, workflow.file_hash(machine))
        c.write(api, updated.replace("partner", "different"))
        c.commit("Unrelated metadata change")
        self.assertIn("preparation", str(self.plan()["blockers"]))
        c.write(api, updated)
        c.commit("Pin only the new digest")
        plan = self.plan()
        self.assertFalse(plan["blockers"])
        self.assertEqual(self.plan(approve=plan["fingerprint"])["result"], "applied")
        self.assertIn("| ask | OLD |", api.read_text())
        self.assertNotIn("legacy_code_enum", fields(api.read_bytes()))

    def test_repair_link_labels_and_preserve_good_paths_in_lists(self):
        earlier = {"missing_files": ["tests/old.py"]}
        current = {"files": ["tests/good.py", "tests/orders.py"]}
        self.assertTrue(upgrade._repaired_cell("unknown", "[orders](tests/orders.py)", earlier, current))
        before = "tests/good.py, tests/old.py"
        self.assertTrue(upgrade._repaired_cell(before, "tests/good.py, tests/orders.py", earlier, current))
        self.assertFalse(upgrade._repaired_cell(before, "tests/orders.py", earlier, current))
        self.assertFalse(upgrade._repaired_cell(before, "tests/orders.py, tests/good.py", earlier, current))

    def test_trace_test_column_cannot_disappear_without_a_marker(self):
        c = self.c
        trace = self.map.parent / "trace-demo.md"
        c.write(c.root / "src/orders.spec.ts", "it('orders', () => expect(1).toBe(1))")
        for label, value in (("Автотест", "`src/orders.spec.ts`"), ("Автотест", "`src/orders.ts`"),
                             ("**Автотест**", "src/orders.ts"), ("Тест", "test"), ("Автотест", "unknown test")):
            with self.subTest(value=value):
                c.write(trace, "---\ntype: scenario-trace\n---\n-> scn-orders\n"
                        f"| Грань | {label} |\n|---|---|\n| -> fn-orders/OE-LOAD | " + value + " |\n")
                c.commit("legacy links")
                plan = self.plan()
                self.assertIn("trace-demo.md:7", str(plan["blockers"]))
                with self.assertRaisesRegex(ValueError, "trace-demo.md:7"):
                    self.plan(approve=plan["fingerprint"])
                self.assertTrue(trace.exists())

    def test_exact_repository_url_header_name_and_permissions(self):
        c = self.c
        c.write(self.passport, self.passport.read_text() + "\n- https://example.org/demo.gitops\nHeader `trace-id`\n")
        c.write(self.passport, self.passport.read_text() + "\n~~~md\n## Репозитории\n- https://example.org/demo.git\n~~~\n")
        c.commit("similar address")
        workflow.release.start(c.root, "two")
        c.commit("new branch")
        self.passport.chmod(0o664)
        mode = self.passport.stat().st_mode
        plan = self.plan()
        self.assertFalse(plan["blockers"])
        self.plan(approve=plan["fingerprint"])
        text = self.passport.read_text()
        self.assertEqual(text.count("## Репозитории\n- https://example.org/demo.git\n"), 2)
        self.assertIn("- https://example.org/demo.gitops\n", text)
        self.assertEqual(mode, self.passport.stat().st_mode)

    def test_legacy_schema_and_literal_example_survive_contract_migration(self):
        c = self.c
        api = c.specs / "02-specifications/04-apis/external/api-demo.md"
        sample = "## Sample\n```md\n- **Business-reject codes:** ARCHIVE_ONLY\n```\n"
        c.write(api, "---\ntype: api\ncontract_origin: authored\n"
                "schema: {format: openapi-3.1, file: api-demo.openapi.yaml}\n---\n"
                "## Business-reject codes\n- **Business-reject codes:** OLD\n\n" + sample)
        schema = {"type": "object", "properties": {"code": {"type": "string", "enum": ["OLD"]}}}
        c.write(api.with_suffix(".openapi.yaml"), json.dumps({"openapi": "3.1.0", "paths": {"/x": {"get": {
            "operationId": "ask", "responses": {"400": {"content": {"application/json": {"schema": schema}}}}}}}}))
        self.assertIn("ask", str(self.plan()["blockers"]))
        decision = {"contracts": {"api-demo": {"keep_enum": ["ask"]}}}
        plan, edits = upgrade.preview(c.root, "drop-codemap", decision)
        self.assertFalse(plan["blockers"])
        body = edits[api.relative_to(c.specs).as_posix()].decode().replace("\r\n", "\n")
        self.assertEqual(body.count("| ask | OLD |"), 1)
        self.assertTrue(body.endswith(sample))

    def test_recover_discrepancies_and_stamp_require_actual_migration(self):
        c = self.c
        workflow.release.feature(c.root, "send")
        c.staged()
        c.planned()
        c.integrate()
        c.publish()
        c.verified("pass")
        file = c.specs / "recover/_reconciliation.yaml"
        c.write(file, "spec-drift:\n  - {owner: fn-send, docs: 5, code: 30, status: open}\n")
        c.commit("unresolved")
        self.assertIn("fn-send", c.cli("gate", "certify", ok=False)["error"])
        c.write(file, "spec-drift:\n  - {owner: fn-send, docs: 5, code: 30, status: resolved, resolution: TODO}\n")
        c.commit("Placeholder instead of the owner's decision")
        refusal = c.cli("gate", "certify", ok=False)["error"]
        self.assertIn("spec-drift[1]: fn-send", refusal)
        c.write(file, "spec-drift:\n  - {owner: fn-other, status: open}\n")
        c.commit("unrelated")
        self.assertIn("fn-other", str(c.cli("gate", "certify")["reconciliation_debt"]))
        c.write(c.change / "certification-report.md", "EVIDENCE: reviewed\ncertification: full\n")
        c.write(file, "spec-drift:\n  - {owner: fn-send, status: open}\n")
        c.commit("reopened")
        self.assertIn("fn-send", c.cli("record", "certify", ok=False)["error"])
        c.write(file, "spec-drift:\n  - {owner: fn-send, status: closed, resolution: '  tBd  '}\n")
        c.commit("Placeholder after the gate")
        self.assertIn("spec-drift[1]: fn-send", c.cli("record", "certify", ok=False)["error"])
        c.write(file, "spec-drift:\n  - {owner: fn-send, status: resolved, resolution: owner approved 30}\n")
        c.commit("resolve")
        self.assertEqual(c.certified()["next"], "release-complete")
        with self.assertRaisesRegex(ValueError, "drop-codemap"):
            upgrade.stamp(c.root)
        self.assertNotIn("meta_model_version", self.passport.read_text())
        for row in ("owner: fn-send, status: open", "owner: [fn-send], status: open",
                    "owner: fn-send, status: resolved, resolution: true",
                    "owner: fn-send, status: resolved, resolution: '—'",
                    "owner: fn-send, status: resolved, resolution: '**Todo**'",
                    "owner: fn-send, status: closed, resolution: N/A"):
            with self.subTest(row=row):
                c.write(file, "spec-drift:\n  - {" + row + "}\n")
                c.commit("Reopen discrepancy")
                state = c.cli("status")
                self.assertEqual(state["checks"]["certify"], "stale")
                self.assertEqual(state["next"], "certify")
                self.assertIn("_reconciliation.yaml", state["reason"])
