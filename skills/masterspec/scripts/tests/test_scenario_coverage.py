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
