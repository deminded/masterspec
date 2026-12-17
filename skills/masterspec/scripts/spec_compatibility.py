"""Read-only contract inventory and single-companion legacy declaration migration."""

from collections import defaultdict
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import sys
import tempfile

import yaml


def schema_declaration(path):
    """Locate the exact legacy mapping without reserializing the rest of the document."""
    text = path.read_bytes().decode("utf-8")
    header = re.match(r"\A\ufeff?---\r?\n(.*?)^---(?:\r?\n|\Z)", text, re.S | re.M)
    if not header:
        raise ValueError("missing YAML frontmatter")
    node = yaml.compose(header[1], Loader=yaml.SafeLoader)
    if not isinstance(node, yaml.MappingNode):
        raise ValueError("frontmatter must be a mapping")
    pairs = [(k, v) for k, v in node.value if k.value == "schema"]
    if len(pairs) != 1 or not isinstance(pairs[0][1], yaml.MappingNode):
        raise ValueError("expected exactly one legacy schema: {format, file} mapping")
    key, mapping = pairs[0]
    if any(not isinstance(k, yaml.ScalarNode) or k.start_mark.index < mapping.start_mark.index
           or v.start_mark.index <= k.start_mark.index for k, v in mapping.value):
        raise ValueError("legacy schema must use literal format and file values")
    values = {k.value: v.value for k, v in mapping.value
              if isinstance(k, yaml.ScalarNode) and isinstance(v, yaml.ScalarNode)
              and v.tag == "tag:yaml.org,2002:str"}
    if len(mapping.value) != 2 or set(values) != {"format", "file"}:
        raise ValueError("legacy schema must declare exactly one scalar format and file")
    if not re.fullmatch(r"[a-z][a-z0-9._-]*", values["format"]):
        raise ValueError("invalid legacy format identifier")
    # A block mapping's end_mark can include subsequent comments and blank lines.
    end = mapping.end_mark.index if mapping.flow_style else max(v.end_mark.index for _, v in mapping.value)
    start = key.start_mark.index
    if key.start_mark.column != 0 or mapping.start_mark.index < start:
        raise ValueError("legacy schema must be a top-level literal mapping")
    return values, text, (header.start(1) + start, header.start(1) + end)


def inventory(work, specs, documents):
    """Map local machine bytes to owners. Invalid declarations are kept per path."""
    findings = defaultdict(list)
    machines = {}
    unreadable = set()
    owners = defaultdict(list)
    for doc in sorted(documents):
        try:
            path = work.child(specs, *Path(doc).parts)
            fields = work.scope.frontmatter(path, optional=True) or {}
            if not fields:
                # scope.frontmatter(optional=True) also accepts opaque binary removals.
                # Files selected as normative Markdown must be readable for link discovery.
                path.read_bytes().decode("utf-8-sig")
            declared = fields.get("sidecar")
            if "schema" in fields:
                if declared or "sidecar_format" in fields:
                    raise ValueError("both legacy schema and canonical sidecar fields declared")
                values, _, _ = schema_declaration(path)
                declared = values["file"]
                findings[doc].append("legacy schema {format, file}; preview migrate-sidecar for this companion")
            if declared is None and "sidecar_format" in fields:
                raise ValueError("sidecar_format without a declared machine file")
            if declared is None and fields.get("type") in {"api", "data", "data-schema"}:
                findings[doc].append("API or data-schema has no machine sidecar declaration")
            if declared is not None:
                local = work.scope.relative_path(declared)
                if len(local.parts) != 1 or local.name != declared or local.suffix.lower() == ".md":
                    raise ValueError("sidecar must be a local machine filename")
                machine = Path(doc).with_name(local.name).as_posix()
                owners[machine.casefold()].append(doc)
                if not work.child(specs, *Path(machine).parts).is_file():
                    raise ValueError(f"missing sidecar: {machine}")
                machines[doc] = machine
        except (ValueError, OSError, yaml.YAMLError) as exc:
            findings[doc].append(str(exc))
            unreadable.add(doc)
            continue
        if "schema" not in fields:
            try:
                work.scope.sidecar(fields, path.stem)
            except ValueError as exc:
                findings[doc].append(str(exc))
    for names in owners.values():
        if len(names) > 1:
            for doc in names:
                findings[doc].append("shared sidecar; declared owners: " + ", ".join(names))
    return machines, findings, unreadable


def preflight(work, root):
    from case_index import CaseIndex, read_snapshot
    from norm_coverage import TC_DIRS

    specs = work.project_directory(root, "specs")
    docs = [path.relative_to(specs).as_posix()
            for layer in sorted(work.scope.LAYERS)
            for path in work.files(work.child(specs, layer)) if path.suffix == ".md"]
    _, issues, unreadable = inventory(work, specs, docs)
    report = {
        "checked": len(docs),
        "compatible": not issues,
        "issues": [
            {"path": name, "reasons": issues[name],
             "review_impact": {"as_target": "blocker",
                               "as_dependency": "blocker" if name in unreadable else "warning"}}
            for name in sorted(issues)
        ],
    }
    tests = [name for name in docs if name.startswith(TC_DIRS) and Path(name).stem.startswith(("tc-acc-", "tc-int-"))]
    if tests:
        # Compatibility of historical sidecars and adoption of the case profile are independent.
        index = CaseIndex(read_snapshot(specs))
        cases = [index.case(name) for name in tests if name in index.data]
        report["cases"] = dict(checked=len(cases), legacy=[c.slug for c in cases if c.legacy and c.active],
                               invalid=[c.slug for c in cases if c.active and not c.legacy and c.errors],
                               guidance="Preview /mspx-migrate cases. Review affected cases before editing.")
    if issues:
        report["guidance"] = (
            "Before the first /mspx-release start, fix and commit review blockers for the planned "
            "targets and their dependencies on the source branch. Warnings on dependencies alone "
            "can be deferred. Repeating start keeps the recorded baseline."
        )
    return report


def migrate_sidecar(work, root, name, approval=None):
    """Preview or atomically replace just the legacy schema declaration."""
    relative = work.scope.target_path(name)
    if relative.parts[0] != "02-specifications" or relative.suffix != ".md":
        raise ValueError("Expected a specification Markdown companion relative to openspec/specs")
    specs = work.child(root, "openspec", "specs")
    path = work.child(specs, *relative.parts)
    fields = work.scope.frontmatter(path)
    if fields.get("type") not in {"api", "data", "data-schema"} or fields.get("slug") != path.stem:
        raise ValueError("Expected an API or data-schema companion matching its slug")
    docs = [p.relative_to(specs).as_posix() for p in path.parent.glob("*.md")]
    machines, findings, unreadable = inventory(work, specs, docs)
    doc = relative.as_posix()
    if unreadable:
        raise ValueError("Cannot verify local ownership: " + "; ".join(
            n + ": " + ", ".join(findings[n]) for n in sorted(unreadable)))
    machine = machines.get(doc)
    if not machine:
        raise ValueError(f"{doc}: no declared machine file")
    owners = sorted(p for p, m in machines.items() if m.casefold() == machine.casefold())
    if owners != [doc]:
        raise ValueError(f"{machine}: shared sidecar; resolve ownership before migration: {owners}")
    if "schema" not in fields:
        work.scope.sidecar(fields, path.stem)
        return {"status": "already-current", "companion": doc, "sidecar": machine}

    legacy, original, (start, end) = schema_declaration(path)
    canonical = dict(type=fields["type"], sidecar=legacy["file"], sidecar_format=legacy["format"])
    work.scope.sidecar(canonical, path.stem)  # Naming or file moves require an explicit ownership decision.
    machine_path = work.child(specs, *Path(machine).parts)
    if machine_path.stat().st_nlink != 1:
        raise ValueError("Machine file has multiple filesystem links; ownership is ambiguous")
    raw = machine_path.read_bytes()
    fmt = legacy["format"]
    if fmt in {"yaml", "yml", "json"}:
        content = json.loads(raw) if fmt == "json" else yaml.safe_load(raw)
        if not isinstance(content, dict):
            raise ValueError("Legacy carrier needs a format marker in its machine document")
        if fields["type"] == "api":
            families = {"openapi", "asyncapi"}.intersection(content)
            if len(families) != 1:
                raise ValueError("Legacy API carrier needs exactly one openapi or asyncapi version marker")
            fmt = families.pop()
        elif "$schema" in content and fmt == "json":
            fmt = "json-schema"
        else:
            raise ValueError("Legacy data carrier needs a JSON Schema dialect marker")
    supported = ("openapi", "asyncapi") if fields["type"] == "api" else ("json-schema",)
    if not fmt.startswith(supported):
        raise ValueError(f"{doc}: migration needs a verified contract format; found {fmt!r}")
    spec = spec_from_file_location("mspx_migration_oe", Path(__file__).with_name("check-operational-envelope.py"))
    validator = module_from_spec(spec)
    sys.modules[spec.name] = validator
    spec.loader.exec_module(validator)
    missing = validator.dependency_error("spec")
    if missing:
        raise ValueError(missing)
    problems = validator.parse_sidecar(machine_path, raw.decode("utf-8-sig"), fmt)
    if problems:
        raise ValueError("; ".join(problems))
    if fmt.startswith("json-schema"):
        from jsonschema import SchemaError
        from jsonschema.validators import validator_for
        document = json.loads(raw)
        schema_class = validator_for(document, default=None) if "$schema" in document else validator_for(document)
        if schema_class is None:
            raise ValueError("Unsupported JSON Schema dialect; verify it before migration")
        try:
            schema_class.check_schema(document)
        except SchemaError as exc:
            raise ValueError(f"Invalid JSON Schema: {exc.message}") from exc
    machine_hash = sha256(raw).hexdigest()
    normalized = original.lstrip("\ufeff").replace("\r\n", "\n")
    metadata = validator.frontmatter_map(normalized)
    if metadata.get("contract_origin") == "imported":
        origin_errors = validator.check_contract_origin(path, normalized)
        if origin_errors:
            raise ValueError("; ".join(origin_errors))
        expected = str(metadata["contract_source"]["sha256"]).removeprefix("sha256:")
        if expected != machine_hash:
            raise ValueError("Imported contract_source SHA-256 does not match the machine file")
    newline = "\r\n" if "\r\n" in original else "\n"
    # JSON string literals are also unambiguous YAML strings.
    replacement = "sidecar_format: " + fmt + newline + "sidecar: " + json.dumps(legacy["file"], ensure_ascii=False)
    after = original[:start] + replacement + original[end:]
    ticket = work.key(doc, machine, sha256(original.encode()).hexdigest(), sha256(after.encode()).hexdigest(), machine_hash)
    result = dict(status="planned", companion=doc, sidecar=machine, sidecar_format=fmt,
                  sidecar_sha256=machine_hash, fingerprint=ticket, before=original[start:end], after=replacement)
    if approval is None:
        return result
    prefix = os.fsdecode(work.release.git(root, "rev-parse", "--show-prefix").stdout).strip()
    registry_in_head = work.release.git(root, "cat-file", "-e", "HEAD:" + prefix + work.release.REGISTRY,
                                       allow_failure=True).returncode == 0
    if registry_in_head or work.release.registry(root):
        raise ValueError("Migrate the baseline before release start; a registered release requires a planned change")
    if approval != ticket:
        raise ValueError("Migration preview changed; inspect the new fingerprint")
    if path.stat().st_nlink != 1:
        raise ValueError("Refusing multiply linked companion")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".mspx-migrate-", delete=False) as f:
        temp = Path(f.name)
    try:
        temp.write_bytes(after.encode("utf-8"))
        temp.chmod(path.stat().st_mode)
        if path.read_bytes() != original.encode() or work.file_hash(machine_path) != machine_hash:
            raise ValueError("Companion or machine file changed during migration")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    return dict(result, status="migrated")
