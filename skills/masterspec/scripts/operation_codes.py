"""Read the single operation-level list of business failures and its contract bindings."""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
import re

from case_yaml import mapping
from change_projection import header_text
from evidence_markdown import Document
from norm_coverage import rows


@dataclass
class CodeRegistry:
    operations: set[str] = field(default_factory=set)
    codes: dict[str, set[str]] = field(default_factory=dict)
    legacy: set[str] | None = None
    enums: dict[str, dict[str, set[str]]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def for_operation(self, operation: str) -> set[str]:
        if self.legacy is not None and len(self.operations) == 1:
            return self.legacy
        return self.codes.get(operation, set())


def _pointer(path):
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in path)


def _operation_nodes(doc):
    if "openapi" in doc:
        sections = ("paths", "webhooks")
        verbs = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
    elif str(doc.get("asyncapi", "")).startswith("2."):
        sections = ("channels",)
        verbs = {"publish", "subscribe"}
    else:
        items = doc.get("operations")
        if isinstance(items, dict):
            for name, node in items.items():
                yield name, ("operations", name), node
        return
    for section in sections:
        if not isinstance(doc.get(section), dict):
            continue
        for address, item in doc[section].items():
            if isinstance(item, dict):
                for key, node in item.items():
                    if key in verbs and isinstance(node, dict):
                        yield node.get("operationId"), (section, address, key), node


def _local_target(doc, ref):
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return None
    parts = tuple(item.replace("~1", "/").replace("~0", "~") for item in ref[2:].split("/"))
    target = doc
    try:
        for part in parts:
            target = target[int(part)] if isinstance(target, list) else target[part]
    except (KeyError, ValueError, TypeError, IndexError):
        return None  # contract_validation supplies the unresolved-reference error
    return parts, target


def _field_schema(doc, schema):
    """Preserve the field's address even if the enum itself lives behind a reference."""
    visited = set()
    merged = {}
    while isinstance(schema, dict) and id(schema) not in visited:
        visited.add(id(schema))
        for key in ("enum", "type"):
            if key in schema:
                merged.setdefault(key, schema[key])
        target = _local_target(doc, schema.get("$ref"))
        if target is None:
            break
        schema = target[1]
    return merged


def _reachable_fields(doc, path, node):
    """Walk only this operation and its local references. Keep physical JSON pointers."""
    pending = [(path, node)]
    visited = set()
    while pending:
        path, node = pending.pop()
        if not isinstance(node, (dict, list)) or id(node) in visited:
            continue
        visited.add(id(node))
        if isinstance(node, list):
            pending.extend((path + (number,), value) for number, value in enumerate(node))
            continue
        if target := _local_target(doc, node.get("$ref")):
            pending.append(target)
        if len(path) >= 2 and path[-2] == "properties":
            yield _pointer(path), _field_schema(doc, node)
        pending.extend((path + (key,), value) for key, value in node.items()
                       if key not in {"example", "examples", "default", "enum", "description"})


def _code_list(value: str) -> set[str]:
    codes = [item.strip().strip(chr(96)) for item in value.split(",")]
    if (len(codes) != len(set(codes))
            or not all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", item) for item in codes)):
        raise ValueError(f"expected comma-separated business codes or N/A, got {value!r}")
    return set(codes)


def read_codes(md: str, machine: bytes) -> CodeRegistry:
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
        visible = "\n".join(Document(md).lines)
        legacy = re.findall(r"(?im)^[ \t]*-[ \t]*\*\*Business-reject codes:\*\*[ \t]*([^\n]*)", visible)
        if legacy:
            if len(legacy) != 1:
                errors.append("ambiguous legacy Business-reject codes registry")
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
        fmt = str(meta.get("sidecar_format", ""))
        if not fmt.startswith(("openapi", "asyncapi")) and fmt not in ("yaml", "json", "yml"):
            # Extension-defined transports have no operation reader. Their own
            # checker owns operation resolution, IDs remain explicit in Markdown.
            registry.operations.update(registry.codes)
            return registry
        doc = mapping(machine.decode("utf-8-sig"), contract=True)
        for operation, path, node in _operation_nodes(doc):
            if not isinstance(operation, str) or not operation:
                errors.append(f"{_pointer(path)}: missing operationId")
                continue
            if operation in registry.operations:
                errors.append(f"{operation}: duplicate operationId")
            registry.operations.add(operation)
            pointer = selectors.get(operation)
            fields = {}
            registry.enums[operation] = fields
            for name, schema in _reachable_fields(doc, path, node):
                if name != pointer and not name.endswith("/properties/code"):
                    continue
                enum = schema.get("enum")
                if enum is not None:
                    if not isinstance(enum, list) or not all(isinstance(v, str) for v in enum):
                        errors.append(f"{operation} {name}: invalid enum")
                        continue
                    fields[name] = set(enum)
                    if not imported and operation not in exceptions:
                        errors.append(f"{operation} {name}: authored business code must be a string without enum")
                elif not imported and schema.get("type") != "string":
                    errors.append(f"{operation} {name}: business code must be a string")
            if fields and (pointer not in fields or any(name.endswith("/properties/code") and name != pointer
                                                        for name in fields)):
                errors.append(f"{operation}: name the exact business code enum field {sorted(fields)}")
            if pointer and pointer not in fields:
                errors.append(f"{operation} {pointer}: no reachable enum field")
            if pointer in fields:
                declared = registry.for_operation(operation)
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
        errors.append(str(exc))
    return registry
