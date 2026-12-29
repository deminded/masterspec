"""Read the single operation-level list of business failures and its contract bindings."""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from hashlib import sha256
import json
import re

from case_yaml import mapping
from change_projection import header_text
from contract_validation import SnapshotContract
from evidence_markdown import Document
from norm_coverage import rows


@dataclass
class CodeRegistry:
    operations: set[str] = field(default_factory=set)
    codes: dict[str, set[str]] = field(default_factory=dict)
    legacy: set[str] | None = None
    legacy_line: int | None = None
    contract_errors: list[str] = field(default_factory=list)
    enums: dict[str, dict[str, set[str]]] = field(default_factory=dict)
    missing_ids: dict[str, dict[str, set[str]]] = field(default_factory=dict)
    # Nested `code` enums nobody has claimed or ruled out as the business code.
    unassigned: dict[str, dict[str, set[str]]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def for_operation(self, operation: str) -> set[str]:
        if self.legacy is not None and len(self.operations) == 1:
            return self.legacy
        return self.codes.get(operation, set())


def contract_dependencies(path: str, snapshot: dict[str, bytes]) -> set[str]:
    """All local files referenced by this API, including indirect schema references."""
    try:
        doc = mapping(snapshot[path].decode("utf-8-sig"), contract=True)
        if "openapi" in doc or "asyncapi" in doc:
            return SnapshotContract(doc, path, snapshot).dependencies
    except (ValueError, KeyError, RecursionError):
        pass  # read_codes reports malformed contracts in the appropriate release scope.
    return set()


def _candidates(schema):
    """Collect declared enum values, before validating each against the whole field."""
    if not isinstance(schema, dict):
        return False, None
    string = schema.get("type") == "string"
    limits = []
    if "enum" in schema:
        values = schema["enum"]
        if not isinstance(values, list) or not values or any(type(v) not in (str, int, float) for v in values):
            raise ValueError("invalid enum")
        # Imported codes can be numbers. JSON text keeps 10 distinct from "10".
        limits.append({json.dumps(value) for value in values})
    for mode in ("allOf", "oneOf", "anyOf"):
        branches = schema.get(mode)
        if not isinstance(branches, list) or not branches:
            continue
        types, enums = zip(*(_candidates(item) for item in branches))
        string |= any(types) if mode == "allOf" else all(types)
        limits.extend(values for values in enums if values is not None)
    if "if" in schema:
        # A predicate normally just selects a branch. If the alternative
        # rejects every value, the predicate itself constrains the field.
        if schema.get("else") is False:
            condition_string, allowed = _candidates(schema["if"])
            string |= condition_string
            if allowed is not None:
                limits.append(allowed)
        types, enums = zip(*(_candidates(schema.get(key)) for key in ("then", "else")))
        string |= all(types)
        limits.extend(values for values in enums if values is not None)
    return string, set.union(*limits) if limits else None


def _constraints(schema):
    """Return the string flag, allowed codes and every declared number."""
    string, candidates = _candidates(schema)
    if candidates is None:
        return string, None, set()
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError
    from referencing import Registry
    from referencing.exceptions import Unresolvable

    # SnapshotContract already expanded local references. An empty registry
    # disables retrieval if any unresolved or recursive reference remains.
    try:
        Draft202012Validator.check_schema(schema)
        validator = Draft202012Validator(schema, registry=Registry())
        valid = ((text, json.loads(text)) for text in candidates)
        allowed = [(text, code) for text, code in valid if validator.is_valid(code)]
        numbers = {text for text in candidates if not text.startswith('"')}
        return string, {code if isinstance(code, str) else text for text, code in allowed}, numbers
    except SchemaError as exc:
        raise ValueError(f"invalid business code schema: {exc.message}") from exc
    except (Unresolvable, TypeError, re.error) as exc:
        raise ValueError(f"invalid business code schema: {exc}") from exc


def _declared(codes, enum, numbers):
    """Match a number by value: a contract can spell 1000 as 1e3. Strings stay exact."""
    values = {Decimal(text): text for text in numbers}
    return {values.get(Decimal(code), code)
            if code not in enum and re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", code) else code
            for code in codes}


def _contract(meta, machine, path, snapshot):
    declaration = meta.get("schema")
    if declaration is not None:
        if not isinstance(declaration, dict) or not declaration.get("format") or not declaration.get("file"):
            raise ValueError("invalid legacy schema declaration: expected format and file")
        if "sidecar_format" in meta or "sidecar" in meta:
            raise ValueError("both legacy schema and canonical sidecar fields declared")
        fmt = declaration["format"]
    else:
        fmt = meta.get("sidecar_format", "")
    fmt = str(fmt).strip().lower()
    family = next((name for name in ("openapi", "asyncapi") if fmt.startswith(name)), None)
    if not family and fmt not in ("yaml", "json", "yml", ""):
        return None  # The extension owning this transport supplies its operation reader.
    doc = mapping(machine.decode("utf-8-sig"), typed_contract=True)
    if family and family not in doc:
        raise ValueError(f"missing {family} version in contract")
    if family and not str(doc[family]).startswith(("3.",) if family == "openapi" else ("2.", "3.")):
        raise ValueError(f"unsupported {family} version: {doc[family]!r}")
    # A valid API can expose no operations. Reject unreadable operation maps
    # without treating an empty map as a failed migration.
    if "openapi" in doc:
        sections = ("paths", "webhooks", "components")
        required = ("paths",) if str(doc["openapi"]).startswith("3.0.") else sections
    elif "asyncapi" in doc:
        sections = ("channels", "operations")
        required = ("channels",) if str(doc["asyncapi"]).startswith("2.") else ()
    else:
        sections = required = ()
    if required and not any(section in doc for section in required):
        raise ValueError(f"missing API section: expected one of {', '.join(required)}")
    for section in sections:
        if section in doc and not isinstance(doc[section], dict):
            raise ValueError(f"{section}: expected a mapping")
    return SnapshotContract(doc, path, snapshot)


def _code_list(value: str) -> set[str]:
    codes = [item.strip().strip(chr(96)) for item in value.split(",")]
    if (len(codes) != len(set(codes))
            or not all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", item) for item in codes)):
        raise ValueError(f"expected comma-separated business codes or N/A, got {value!r}")
    return set(codes)


def read_codes(md: str, machine: bytes, *, path: str = "api.yaml",
               snapshot: dict[str, bytes] | None = None, chosen: dict[str, str] | None = None) -> CodeRegistry:
    """Read the registry. Migration applies the owner's chosen address to the old one-line form."""
    registry = CodeRegistry()
    errors = registry.errors
    try:
        meta = mapping(header_text(md), line_offset=1)
        source = meta.get("contract_source")
        imported = meta.get("contract_origin") == "imported"
        if imported and (not isinstance(source, dict) or source.get("sha256") != sha256(machine).hexdigest()):
            errors.append("contract_source.sha256 differs from imported contract")
        exceptions = meta.get("legacy_code_enum", [])
        if not isinstance(exceptions, list) or not all(isinstance(item, str) for item in exceptions):
            errors.append("legacy_code_enum must name individual operation IDs")
            exceptions = []
        legacy = []
        for number, line in enumerate(Document(md).lines, 1):
            match = re.match(r"[ \t]*-[ \t]*\*\*Business-reject codes:\*\*[ \t]*(.*)", line, re.I)
            if match:
                legacy.append(match[1])
                registry.legacy_line = number
        if legacy:
            if len(legacy) != 1:
                registry.legacy_line = None
                raise ValueError("ambiguous legacy Business-reject codes registry")
            registry.legacy = (set() if re.fullmatch(r"N/A\s*[—-]\s*\S.*", legacy[0], re.I)
                               else _code_list(legacy[0]))
        selectors = {}
        for cells in rows(md, "Business-reject codes"):
            if cells[0] == "operationId":
                continue
            if len(cells) != 3 or not all(cells):
                errors.append(f"{cells[0]}: expected operationId, codes and enum field")
                continue
            operation, value, pointer = cells
            if operation in registry.codes or legacy:
                errors.append(f"{operation}: duplicate or mixed Business-reject codes registry")
            registry.codes[operation] = set() if value == "N/A" else _code_list(value)
            if pointer not in {"—", "-"}:
                selectors[operation] = pointer.removeprefix("#")
        if legacy:
            selectors.update(chosen or {})
        contract = _contract(meta, machine, path, snapshot)
        if contract is None:
            registry.operations.update(registry.codes)
            return registry
        registry.contract_errors.extend(contract.errors)
        for operation, node in contract.operations():
            identified = isinstance(operation, str) and bool(operation.strip())
            fields = {}
            if identified:
                if operation in registry.operations:
                    registry.contract_errors.append(f"{operation}: duplicate operationId")
                registry.operations.add(operation)
                registry.enums[operation] = fields
                pointer = selectors.get(operation)
            else:
                operation = contract.location(node)
                errors.append(f"{operation}: missing operationId")
                registry.missing_ids[operation] = fields
                pointer = None
            matched, bodies, nested, numbers = False, set(), [], set()
            for name, schema, default, body in contract.fields(node):
                if pointer and name != pointer:
                    continue
                if not default and name != pointer:
                    if name.endswith("/properties/code"):
                        nested.append((body, name, schema))
                    continue
                matched = True
                bodies.add(body)
                try:
                    string, enum, other = _constraints(schema)
                    if other and not imported:
                        raise ValueError("authored business code must be a string")
                except ValueError as exc:
                    registry.contract_errors.append(f"{operation} {name}: {exc}")
                    continue
                if enum is not None:
                    fields[name] = enum
                    numbers |= other if name == pointer else set()
                    if not imported and operation not in exceptions:
                        errors.append(f"{operation} {name}: authored business code must be a string without enum")
                elif not imported and not string:
                    errors.append(f"{operation} {name}: business code must be a string")
            # An explicit N/A already says that a nested status is not a business code.
            declared_none = registry.codes.get(operation, registry.legacy) == set()
            if not pointer and not declared_none:
                unassigned = {}
                for body, name, schema in nested:
                    if body in bodies:
                        continue
                    try:
                        enum = _constraints(schema)[1]
                    except ValueError:
                        enum = set()  # Not a list of codes. Only a chosen field must be one.
                    if enum is not None:
                        unassigned[name] = enum
                if unassigned:
                    registry.unassigned[operation] = unassigned
                    if identified and not matched and registry.for_operation(operation):
                        errors.append(f"{operation}: no code at the response root, "
                                      f"name the exact business code field {sorted(unassigned)}")
            if not identified:
                continue
            if fields and pointer not in fields:
                errors.append(f"{operation}: name the exact business code enum field {sorted(fields)}")
            if pointer and pointer not in fields:
                if imported or operation in exceptions:
                    errors.append(f"{operation} {pointer}: no reachable enum field")
                elif not matched:
                    errors.append(f"{operation} {pointer}: no reachable business code field")
            if pointer in fields:
                declared = _declared(registry.for_operation(operation), fields[pointer], numbers)
                for code in sorted(fields[pointer] ^ declared):
                    missing = "Markdown" if code not in declared else "contract"
                    errors.append(f"{operation} {pointer}: {code} missing from {missing}")
            if operation in exceptions and not fields:
                errors.append(f"{operation}: remove obsolete legacy_code_enum")
        if registry.legacy is not None:
            if len(registry.operations) > 1:
                errors.append("legacy Business-reject codes: owner must assign codes to each operation")
        else:
            for operation in sorted(registry.operations - registry.codes.keys()):
                errors.append(f"{operation}: missing Business-reject codes row (use N/A for none)")
        for operation in sorted((set(registry.codes) | set(exceptions)) - registry.operations):
            errors.append(f"{operation}: unknown operationId")
    except (ValueError, RecursionError) as exc:
        registry.contract_errors.append(str(exc))
    errors.extend(registry.contract_errors)
    return registry
