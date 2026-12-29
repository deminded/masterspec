"""Business code registries and case surfaces must see the same released API."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from case_index import CaseIndex, read_snapshot
from case_yaml import operations
from contract_validation import validate_contract
from operation_codes import contract_dependencies, read_codes
from scenario_coverage import affected_scenarios, check_completeness

LABEL = SCRIPTS.parents[2] / "tools/fixtures/oe-run/openspec/specs"
COMPANION = "02-specifications/04-apis/external/api-label.md"
MACHINE = COMPANION[:-2] + "openapi.yaml"
SCHEMA = "02-specifications/05-data/data-reject.json"
CODE = "/components/schemas/Reject/properties/code"
TABLE = "## Business-reject codes\n| operationId | Коды | Поле enum |\n|---|---|---|\n"


def raw(obj):
    return json.dumps(obj).encode()


def companion(machine, rows, fmt="openapi-3.1", origin="imported"):
    return (f"---\ntype: api\nslug: api-label\nstatus: actual\nfactory: label\n"
            f"sidecar_format: {fmt}\nsidecar: api-label.openapi.yaml\ncontract_origin: {origin}\n"
            f"contract_source: {{uri: local, revision: latest, sha256: {sha256(machine).hexdigest()}}}\n---\n"
            + TABLE + "".join(f"| {op} | {codes} | {field} |\n" for op, codes, field in rows))


class OpenApiCodes(unittest.TestCase):
    def setUp(self):
        self.data = read_snapshot(LABEL)
        self.doc = yaml.safe_load(self.data[MACHINE])
        self.doc["openapi"] = "3.1.0"
        self.path_item = self.doc["paths"]["/preview"]
        self.props = {"code": {"type": "string", "enum": ["DENIED"]}}
        self.reject = {"type": "object", "properties": self.props}
        self.doc["components"] = {"schemas": {"Reject": self.reject}}
        self.response = {"schema": {"$ref": "#/components/schemas/Reject"}}
        self.path_item["get"]["responses"]["400"] = {
            "description": "Rejection", "content": {"application/json": self.response}}

    def registry(self, codes="DENIED", field=CODE, origin="imported"):
        machine = self.data[MACHINE] = raw(self.doc)
        md = companion(machine, [("preview", codes, field)], origin=origin)
        self.data[COMPANION] = md.encode()
        return read_codes(md, machine, path=MACHINE, snapshot=self.data)

    def test_format_case_does_not_authorize_fictional_operations(self):
        machine = raw(self.doc)
        for fmt in ("openapi-3.1", "OpenAPI-3.1", "' OPENAPI-3.1 '", "YAML"):
            with self.subTest(fmt=fmt):
                md = companion(machine, [("preview", "DENIED", "—"), ("fiction", "N/A", "—")], fmt, "authored")
                result = read_codes(md, machine)
                self.assertEqual(result.operations, {"preview"})
                self.assertIn("fiction: unknown operationId", result.errors)
                self.assertIn("without enum", str(result.errors))

    def test_old_schema_declaration_and_visible_registry_line(self):
        md = ("---\ntype: api\nschema: {format: openapi-3.1, file: api-label.openapi.yaml}\n---\n"
              "~~~md\n- **Business-reject codes:** EXAMPLE\n~~~\n"
              "## Business-reject codes\n- **Business-reject codes:** DENIED\n")
        registry = read_codes(md, raw(self.doc))
        self.assertEqual(registry.legacy_line, 9)
        self.assertEqual(registry.legacy, {"DENIED"})
        self.assertEqual(registry.enums, {"preview": {CODE: {"DENIED"}}})
        self.assertFalse(registry.contract_errors)
        self.assertIn("without enum", str(registry.errors))
        for malformed in (b"{}", b"openapi: [", b"openapi: 3.1.0\n", b"openapi: 3.1.0\npaths: []"):
            self.assertTrue(read_codes(md, malformed).contract_errors)
        del self.path_item["get"]["operationId"]
        unknown = read_codes(md, raw(self.doc))
        self.assertIn("missing operationId", str(unknown.errors))
        self.assertFalse(unknown.contract_errors)
        self.assertEqual(unknown.missing_ids, {"/paths/~1preview/get": {CODE: {"DENIED"}}})
        self.assertFalse(unknown.operations)
        self.assertFalse(unknown.enums)
        self.props["code"] = {"type": "string"}
        self.assertEqual(read_codes(md, raw(self.doc)).missing_ids, {"/paths/~1preview/get": {}})

    def test_empty_api_sections_are_distinct_from_unreadable_sections(self):
        for fmt, section in (("openapi-3.1", "paths"), ("openapi-3.1", "webhooks"),
                             ("asyncapi-2.6", "channels"), ("asyncapi-3.0", "operations")):
            with self.subTest(fmt=fmt, section=section):
                family, version = fmt.split("-")
                doc = {family: version + ".0", "info": {"title": "Orders", "version": "1"}, section: {}}
                machine = raw(doc)
                md = f"---\ntype: api\nsidecar_format: {fmt}\nsidecar: api-label.yaml\n---\n# Orders\n"
                result = read_codes(md, machine)
                self.assertEqual(result.operations, set())
                self.assertEqual(result.errors, [])
                fake = companion(machine, [("invented", "N/A", "—")], fmt)
                self.assertIn("invented: unknown operationId", read_codes(fake, machine).errors)
                doc[section] = []
                self.assertIn(section + ": expected a mapping", read_codes(md, raw(doc)).contract_errors)

    def test_missing_operation_maps_follow_each_contract_version(self):
        for fmt, extra, accepted in (("openapi-3.0", {"components": {}}, False),
                                     ("openapi-3.1", {"components": {}}, True),
                                     ("openapi-3.1", {}, False),
                                     ("asyncapi-2.6", {}, False),
                                     ("asyncapi-3.0", {}, True)):
            with self.subTest(fmt=fmt, extra=extra):
                family, version = fmt.split("-")
                machine = raw({family: version + ".0", "info": {"title": "Orders", "version": "1"}, **extra})
                md = companion(machine, [], fmt)
                self.assertEqual(not read_codes(md, machine).errors, accepted)

    def test_composed_constraints_are_checked_at_the_property_address(self):
        self.doc["components"]["schemas"]["Reason"] = {"enum": ["DENIED", "OTHER"]}
        self.props["code"] = {"allOf": [
            {"type": "string"}, {"$ref": "#/components/schemas/Reason"}, {"enum": ["DENIED"]}]}
        self.assertEqual(self.registry().errors, [])
        self.assertIn("without enum", str(self.registry(origin="authored", field="—").errors))
        for mode in ("anyOf", "oneOf"):
            with self.subTest(mode=mode):
                self.props["code"] = {"type": "string", mode: [{"enum": ["DENIED"]}, {"enum": ["OTHER"]}]}
                self.assertEqual(self.registry("DENIED, OTHER").errors, [])
                self.assertIn(CODE + ": OTHER missing from Markdown", str(self.registry().errors))
                self.assertIn("without enum", str(self.registry(origin="authored", field="—").errors))
        self.props["code"] = {"allOf": [{"type": "string"}, {"maxLength": 8}]}
        self.assertEqual(self.registry(origin="authored", field="—").errors, [])

    def test_conditional_enum_is_checked_in_both_branches(self):
        for keyword, condition in (("then", {}), ("else", False)):
            with self.subTest(keyword=keyword):
                self.props["code"] = {"type": "string", "if": condition, keyword: {"enum": ["DENIED"]}}
                self.assertIn("without enum", str(self.registry(origin="authored", field="—").errors))
                self.assertFalse(self.registry().errors)
        self.props["code"] = {"type": "string", "if": {"enum": ["DENIED"]}, "then": True, "else": False}
        self.assertIn("without enum", str(self.registry(origin="authored", field="—").errors))
        self.assertFalse(self.registry().errors)
        self.props["code"]["else"] = True
        self.assertFalse(self.registry(origin="authored", field="—").errors)
        self.props["code"] = {"type": "string", "if": {"pattern": "^D"},
                              "then": {"enum": ["DENIED", "NO"]}, "else": {"enum": ["DECLINED", "FULL"]}}
        registry = self.registry(codes="DENIED, FULL")
        self.assertEqual(registry.errors, [])
        self.assertEqual(registry.enums["preview"][CODE], {"DENIED", "FULL"})

    def test_schema_scalars_preserve_boolean_schemas_and_string_identifiers(self):
        machine = b"""openapi: 3.1.0
paths:
  /ask:
    get:
      operationId: on
      responses:
        400:
          content:
            application/json:
              schema:
                properties:
                  code: {type: string, if: false, else: {enum: [NO, '123']}}
"""
        address = "/paths/~1ask/get/responses/400/content/application~1json/schema/properties/code"
        md = companion(machine, [("on", "NO, 123", address)])
        self.assertEqual(read_codes(md, machine).errors, [])
        malformed = machine.replace(b"if: false", b"if: 'false'")
        registry = read_codes(companion(malformed, [("on", "NO, 123", address)]), malformed)
        self.assertIn("invalid business code schema", str(registry.contract_errors))

    def test_one_of_excludes_candidates_that_match_two_branches(self):
        code = self.props["code"] = {"type": "string", "oneOf": [
            {"enum": ["DENIED", "RETRY"]}, {"enum": ["RETRY"]}]}
        registry = self.registry()
        self.assertEqual(registry.errors, [])
        self.assertEqual(registry.enums["preview"][CODE], {"DENIED"})
        self.assertIn(f"preview {CODE}: RETRY missing from contract", self.registry("DENIED, RETRY").errors)
        code["anyOf"] = code.pop("oneOf")
        self.assertIn(f"preview {CODE}: RETRY missing from Markdown", self.registry().errors)

    def test_one_of_honors_snapshot_references_and_non_enum_constraints(self):
        self.data[SCHEMA] = raw({"$defs": {"codes": {"enum": ["DENIED", "RETRY", "LONGERNAME"]}}})
        self.props["code"] = {"type": "string", "maxLength": 6, "oneOf": [
            {"$ref": "../../05-data/data-reject.json#/$defs/codes"}, {"pattern": "^RE"}]}
        self.assertEqual(self.registry().errors, [])
        self.assertIn("without enum", str(self.registry(origin="authored", field="—").errors))
        del self.data[SCHEMA]
        self.assertIn("missing from specification snapshot", str(self.registry().contract_errors))
        self.props["code"]["oneOf"] = [{"$ref": "https://example.invalid/reasons.json"}, {"enum": ["DENIED"]}]
        self.assertIn("remote retrieval disabled", str(self.registry().contract_errors))

    def test_declared_codes_need_an_address_when_only_nested_enum_exists(self):
        nested = "/components/schemas/Reject/properties/error/properties/code"
        self.props.clear()
        self.props["error"] = {"type": "object", "properties": {"code": {"type": "string", "enum": ["DENIED"]}}}
        for origin in ("authored", "imported"):
            with self.subTest(origin=origin):
                registry = self.registry(origin=origin, field="—")
                self.assertIn(f"name the exact business code field ['{nested}']", str(registry.errors))
                self.assertEqual(registry.unassigned, {"preview": {nested: {"DENIED"}}})
                none = self.registry(codes="N/A", origin=origin, field="—")
                self.assertEqual((none.errors, none.unassigned), ([], {}))
        self.assertEqual(self.registry(field=nested).errors, [])
        self.reject["not"] = {"properties": {"code": {"enum": ["OTHER"]}}}
        self.assertEqual(self.registry(field="—").unassigned, {"preview": {nested: {"DENIED"}}})
        del self.reject["not"]
        self.props["error"]["properties"]["code"] = {"type": "object", "enum": [{"state": 1}]}
        self.assertEqual(self.registry(field="—").contract_errors, [])
        self.props["code"] = {"type": "string"}
        same = self.registry(origin="authored", field="—")
        self.assertEqual((same.errors, same.unassigned), ([], {}))

    def test_imported_numeric_codes_match_their_markdown_text(self):
        code = self.props["code"] = {"type": "integer", "enum": [10, 20]}
        self.assertEqual(self.registry("10, 20").errors, [])
        self.assertIn(f"preview {CODE}: 20 missing from Markdown", self.registry("10").errors)
        code["maximum"] = 15
        self.assertEqual(self.registry("10").errors, [])
        code.update(type="string", enum=["10"])
        del code["maximum"]
        self.assertEqual(self.registry("10").errors, [])
        code.update(type="number", enum=[1000.0, 1.5])
        self.assertEqual(self.registry("1e3, 1.50").errors, [])
        code["enum"] = [1000]
        self.assertEqual(self.registry("1e3").errors, [])
        self.assertIn("1000 missing from Markdown", str(self.registry("1000.00000000000000001").errors))
        for value in (True, None):
            code["enum"] = [value]
            self.assertIn("invalid enum", str(self.registry(json.dumps(value)).errors))
        code.update(type="string", enum=["1.5"])
        self.assertEqual(self.registry("1.5").errors, [])
        self.assertIn("1.50 missing from contract", str(self.registry("1.50").errors))
        code["enum"] = [["10"]]
        self.assertIn("invalid enum", str(self.registry("10").errors))
        code.update(type="integer", enum=[10])
        self.assertIn("must be a string", str(self.registry("10", origin="authored").contract_errors))
        self.props["code"] = {"enum": ["DENIED", 1], "not": {"const": 1}}
        self.assertIn("must be a string", str(self.registry(origin="authored").contract_errors))

    def test_authored_code_is_a_response_field_with_optional_explicit_address(self):
        status = {"type": "object", "properties": {"code": {"type": "string", "enum": ["WAIT"]}}}
        self.props["code"] = {"type": "string"}
        self.props["status"] = status
        self.path_item["get"]["requestBody"] = {"content": {"application/json": {"schema": status}}}
        self.assertEqual(self.registry(origin="authored", field="—").errors, [])
        self.doc["components"]["schemas"]["Status"] = status
        self.props["status"] = {"$ref": "#/components/schemas/Status"}
        self.assertEqual(self.registry(origin="authored", field="—").errors, [])
        self.assertEqual(self.registry(origin="authored").errors, [])
        self.assertIn("no reachable", str(self.registry(origin="authored", field="/unknown").errors))
        self.props["error"] = {"type": "object", "properties": {"reason": {"type": "string"}}}
        pointer = "/components/schemas/Reject/properties/error/properties/reason"
        self.assertEqual(self.registry(origin="authored", field=pointer).errors, [])
        self.props["error"]["properties"]["reason"]["enum"] = ["DENIED"]
        self.assertIn("without enum", str(self.registry(origin="authored", field=pointer).errors))

    def test_exact_imported_field_ignores_nested_status_code(self):
        self.props["status"] = {"properties": {"code": {"type": "string", "enum": ["WAIT"]}}}
        self.assertEqual(self.registry().errors, [])
        self.assertEqual(self.registry("STALE").errors, [
            f"preview {CODE}: DENIED missing from Markdown", f"preview {CODE}: STALE missing from contract"])
        self.assertIn("no reachable enum", str(self.registry(field="/unrelated").errors))
        nested = "/components/schemas/Reject/properties/status/properties/code"
        explicit = self.registry(codes="WAIT", field=nested)
        self.assertEqual(explicit.errors, [])
        self.assertEqual(explicit.enums, {"preview": {nested: {"WAIT"}}})

    def test_path_item_references_preserve_case_surface_and_code_address(self):
        self.doc["components"]["pathItems"] = {"Check": self.path_item}
        self.doc["paths"]["/preview"] = {"$ref": "#/components/pathItems/Check"}
        self.assertEqual(self.registry().errors, [])
        self.assertEqual(list(operations(self.doc)), ["preview"])
        self.assertEqual(check_completeness(self.data), ([], []))
        case = CaseIndex(self.data, plan=True).case("02-specifications/08-test-cases/tc-int-label.md")
        self.assertFalse(case.errors, case.errors)
        self.doc["paths"]["/preview"] = {"$ref": "path.yaml"}
        self.path_item["get"]["responses"].pop("400")
        self.data[MACHINE.rsplit("/", 1)[0] + "/path.yaml"] = raw(self.path_item)
        self.assertFalse(self.registry(codes="N/A", field="—").errors)
        CaseIndex(self.data, plan=True).check_target("api-label/preview")

    def test_transitive_schema_links_use_snapshot_relative_to_each_document(self):
        del self.doc["components"]
        self.response["schema"] = {"$ref": "../../05-data/data-reject.json"}
        field = "../../05-data/data-reject.json#/properties/code"
        reason = "02-specifications/05-data/types/reason.yaml"
        self.props["code"] = {"$ref": "types/reason.yaml#/Reason"}
        self.data[SCHEMA] = raw(self.reject)
        self.data[reason] = b"Reason: {type: string, enum: [DENIED]}\n"
        self.assertEqual(self.registry(field=field).errors, [])
        self.assertEqual(contract_dependencies(MACHINE, self.data), {SCHEMA, reason})
        self.assertIn("without enum", str(self.registry(origin="authored", field="—").errors))
        self.assertIn(field, str(check_completeness(self.data)[0]))
        changed = {**self.data, reason: b"Reason: {type: string}\n"}
        self.assertEqual(affected_scenarios(self.data, changed), {"scn-label"})
        self.assertEqual(check_completeness(changed), ([], []))
        self.data[reason] = b"Reason: {type: string, enum: [NO]}\n"
        self.assertEqual(self.registry(codes="NO", field=field).errors, [])
        del self.data[reason]
        self.assertIn("missing from specification snapshot", str(self.registry(field=field).contract_errors))

    def test_reference_resolution_is_offline_and_bounded_by_snapshot(self):
        for url in ("https://example.invalid/blocked.json", "../../../../private.json"):
            with self.subTest(url=url):
                self.response["schema"] = {"$ref": url}
                self.assertTrue(self.registry().contract_errors)

    def test_operational_gate_follows_path_item_and_external_rejection_schema(self):
        self.doc["components"] = {"pathItems": {"Check": self.path_item}}
        self.doc["paths"]["/preview"] = {"$ref": "#/components/pathItems/Check"}
        self.response["schema"] = {"$ref": "../../05-data/data-reject.json"}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "specs"
            shutil.copytree(LABEL, root)
            (root / MACHINE).write_bytes(raw(self.doc))
            md = self.data[COMPANION].decode().replace("openapi-3.0", "OpenAPI-3.1")
            (root / COMPANION).write_text(md, encoding="utf-8")
            schema = root / SCHEMA
            schema.parent.mkdir()
            schema.with_name("data-reject.md").write_text(
                "---\ntype: data-schema\nslug: data-reject\nsidecar: data-reject.json\n"
                "sidecar_format: json-schema\ncontract_origin: authored\n---\n", encoding="utf-8")
            command = [sys.executable, "-X", "utf8", "-B", str(SCRIPTS / "check-operational-envelope.py"),
                       str(root), "--layer", "spec"]
            schema.write_bytes(raw(self.reject))
            result = subprocess.run(command, capture_output=True, encoding="utf-8")
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("preview ../../05-data/data-reject.json#/properties/code: authored", result.stdout)
            del self.props["code"]["enum"]
            schema.write_bytes(raw(self.reject))
            result = subprocess.run(command, capture_output=True, encoding="utf-8")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class AsyncApiCodes(unittest.TestCase):
    def test_selection_restricts_shared_channel_and_implicit_selection_uses_all_messages(self):
        channel = {"address": "events", "messages": {}}
        doc = {"asyncapi": "3.0.0", "info": {"title": "Orders", "version": "1.0"},
               "channels": {"events": channel}, "operations": {}, "components": {"messages": {}}}
        rows = []
        for op, code in (("buy", "LIMIT"), ("cancel", "CLOSED")):
            schema = {"type": "object", "properties": {"code": {"type": "string", "enum": [code]}}}
            doc["components"]["messages"][op] = {"payload": schema}
            channel["messages"][op] = {"$ref": f"#/components/messages/{op}"}
            doc["operations"][op] = {"action": "receive", "channel": {"$ref": "#/channels/events"},
                                     "messages": [{"$ref": f"#/channels/events/messages/{op}"}]}
            rows.append((op, code, f"/components/messages/{op}/payload/properties/code"))
        self.assertEqual(validate_contract(Path("api-label.asyncapi.yaml"), doc, "asyncapi-3.0"), [])
        machine = raw(doc)
        md = companion(machine, rows, "AsyncAPI-3.0")
        self.assertEqual(read_codes(md, machine).errors, [])
        wrong = md.replace("LIMIT", "CLOSED").replace("messages/buy/", "messages/cancel/")
        self.assertIn("no reachable enum", str(read_codes(wrong, machine).errors))
        del doc["operations"]["buy"]["messages"]
        machine = raw(doc)
        self.assertEqual(read_codes(companion(machine, rows, "AsyncAPI-3.0"), machine).errors, [])


if __name__ == "__main__":
    unittest.main()
