from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from case_index import CaseIndex, read_snapshot
from norm_coverage import clause_changes
from operation_codes import read_codes
from scenario_coverage import affected_scenarios, check_completeness, steps_by_scenario
from scenario_notation import parse_scenario

FACTORY = SCRIPTS.parent / "examples/operational-envelope-factory"
SCN = "02-specifications/02-scenarios/scn-send-notification.md"
BPMN = SCN[:-2] + "bpmn"
CASES = "02-specifications/08-test-cases/"
FAULT = CASES + "tc-flt-send-notification.md"
HAPPY = CASES + "tc-int-send-notification.md"
API = "02-specifications/04-apis/external/api-notification-channel.md"
SCENARIO = "scn-send-notification"
TARGET = "api-notification-channel/publishNotification"
FUNCTION = "fn-send-notification"
OLD = "scn-old"
RULES = "01-requirements/04-rules/rules-send.md"


class ReleaseScopeTest(unittest.TestCase):
    def test_published_packages_have_separate_evidence_even_with_removed_shared_links(self):
        import release_scope
        import workflow

        def scenario(slug, value):
            return (f"---\ntype: scenario\nslug: {slug}\nnotation: yaml-graph\n---\n"
                    f"## Цель сценария\n{value}\n").encode()

        left = SCN.replace(SCENARIO, "scn-left")
        right = SCN.replace(SCENARIO, "scn-right")
        shared = SCN.replace(SCENARIO, "scn-shared")
        live = {left: scenario("scn-left", "new left"), right: scenario("scn-right", "new right"),
                shared: scenario("scn-shared", "consumer removed"), RULES: b"new rule"}
        receipts = {
            "left": {"before": {left: scenario("scn-left", "old left"),
                                shared: scenario("scn-shared", "-> rules-send")}},
            "right": {"before": {right: scenario("scn-right", "old right"), RULES: b"old rule"}},
        }
        for name in receipts:
            flow = SimpleNamespace(branch={"order": list(receipts)}, root=SCRIPTS, name=name,
                                   release_progress=lambda: (receipts, True, None))
            with self.subTest(name=name), patch.object(workflow, "git_output", return_value=b""), \
                    patch.object(workflow, "sync_baseline", side_effect=lambda root, row, p, prefix: row["before"][p]):
                result = release_scope.assessment(flow, before=live)
                self.assertFalse(result["errors"])
                self.assertEqual(result["affected"], ["scn-left", "scn-right", "scn-shared"])
                self.assertEqual(set(result["evidence_scenarios"]), {"scn-" + name, "scn-shared"})

    def test_pending_changes_set_separate_code_and_combined_spec_scopes(self):
        import release_scope
        import workflow

        right = SCN.replace(SCENARIO, "scn-right")
        live = {SCN: b"---\ntype: scenario\nslug: scn-send-notification\n---\n# Left\n",
                right: b"---\ntype: scenario\nslug: scn-right\n---\n# Right\n"}
        after = {**live, SCN: live[SCN] + b"Update left"}
        flow = SimpleNamespace(branch={"order": ["left", "right"]}, root=SCRIPTS, name="left",
                               specs=SCRIPTS, change=SCRIPTS / "left", code_roots=["../left"],
                               release_progress=lambda: ({}, False, None))
        projected = {**after, right: live[right] + b"Update right"}
        with patch.object(release_scope.SCOPE, "check"), patch.object(release_scope, "project_plan", return_value=projected):
            result = release_scope.assessment(flow, before=live, after=after)
        self.assertFalse(result["errors"])
        self.assertEqual(result["affected"], ["scn-right", SCENARIO])
        self.assertEqual(result["evidence_scenarios"], [SCENARIO])
        flow.validate = lambda script, args: captured.extend(args)
        captured = []
        workflow.Workflow.check_layer(flow, "code", result)
        self.assertEqual(json.loads(captured[captured.index("--affected") + 1]), result["affected"])
        self.assertEqual(json.loads(captured[captured.index("--evidence-affected") + 1]), [SCENARIO])


class CodeRegistryTest(unittest.TestCase):
    def contract(self, family, origin="imported", codes="A, B", pointer="/components/schemas/Error/properties/code"):
        schema = {"type": "object", "properties": {"code": {"type": "string", "enum": ["A", "B"]},
                                                     "status": {"enum": ["other"]}}}
        ref = {"$ref": "#/components/schemas/Error"}
        doc = {"components": {"schemas": {"Error": schema}}}
        if family == "openapi":
            doc.update(openapi="3.1.0", paths={"/x": {"get": {"operationId": "ask", "responses": {
                "400": {"content": {"application/json": {"schema": ref}}}}}}})
            fmt = "openapi-3.1"
        else:
            doc.update(asyncapi="2.6.0", channels={"out": {"subscribe": {
                "operationId": "ask", "message": {"payload": ref}}}})
            fmt = "asyncapi-2.x"
        machine = json.dumps(doc).encode()
        md = (f"---\ntype: api\nsidecar_format: {fmt}\ncontract_origin: {origin}\n"
              f"contract_source: {{sha256: {sha256(machine).hexdigest()}}}\n---\n"
              f"## Business-reject codes\n| operationId | Коды | Поле enum |\n|---|---|---|\n"
              f"| ask | {codes} | {pointer} |\n")
        return md, machine

    def test_exact_field_bidirectional_diff_and_ownership(self):
        for family in ("openapi", "asyncapi"):
            with self.subTest(family=family):
                md, machine = self.contract(family)
                self.assertFalse(read_codes(md, machine).errors)
                self.assertIn("sha256", str(read_codes(md, machine + b" ").errors))
                self.assertIn("authored", str(read_codes(*self.contract(family, "authored")).errors))
                for codes, absent in (("A, B, C", "C"), ("A", "B")):
                    errors = str(read_codes(*self.contract(family, codes=codes)).errors)
                    self.assertIn(f"ask /components/schemas/Error/properties/code: {absent} missing", errors)
                self.assertIn("no reachable enum", str(read_codes(*self.contract(family, pointer="/wrong")).errors))

    def test_code_field_keeps_its_pointer_when_schema_references_a_shared_enum(self):
        md, machine = self.contract("openapi")
        doc = json.loads(machine)
        schemas = doc["components"]["schemas"]
        fields = schemas["Error"]["properties"]
        schemas["BusinessCode"] = fields["code"]
        fields["code"] = {"$ref": "#/components/schemas/BusinessCode"}
        changed = json.dumps(doc).encode()
        md = md.replace(sha256(machine).hexdigest(), sha256(changed).hexdigest())
        self.assertFalse(read_codes(md, changed).errors)
        errors = read_codes(md.replace("A, B", "B"), changed).errors
        self.assertIn("code: A missing", str(errors))
        self.assertIn("without enum", str(read_codes(md.replace("imported", "authored"), changed).errors))


if __name__ == "__main__":
    unittest.main()
