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

    def test_exact_imported_field_ignores_nested_status_code(self):
        self.props["status"] = {"properties": {"code": {"type": "string", "enum": ["WAIT"]}}}
        self.assertEqual(self.registry().errors, [])
        self.assertEqual(self.registry("STALE").errors, [
            f"preview {CODE}: DENIED missing from Markdown", f"preview {CODE}: STALE missing from contract"])
        self.assertIn("no reachable enum", str(self.registry(field="/unrelated").errors))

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
