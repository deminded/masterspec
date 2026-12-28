"""Produce isolated before/after specification trees for change review and native import."""
from __future__ import annotations

import argparse
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import uuid


_scope_spec = spec_from_file_location("masterspec_change_scope", Path(__file__).with_name("check-change-scope.py"))
SCOPE = module_from_spec(_scope_spec)
_scope_spec.loader.exec_module(SCOPE)
require = SCOPE.require
safe_path = SCOPE.safe_path
visible_lines = SCOPE.visible_lines


def regular(path: Path) -> Path:
    path = safe_path(path)
    require(path.is_file(), f"expected regular file: {path}")
    require(path.stat().st_nlink == 1, f"hard-linked input is unsupported: {path}")
    return path


def header_text(text: str) -> str:
    lines = text.splitlines()
    if not lines or lines[0].lstrip("\ufeff") != "---":
        return ""
    end = next((i for i in range(1, len(lines)) if lines[i] == "---"), None)
    require(end is not None, "unterminated frontmatter while discovering machine sidecars")
    return "\n".join(lines[1:end])


# These formats can be standalone reference targets of a machine contract even
# without their own Markdown companion. Unknown formats require a local owner.
CONTRACT_EXTENSIONS = {".yaml", ".yml", ".json", ".xml", ".xsd", ".wsdl", ".proto", ".graphql",
                       ".graphqls", ".gql", ".avsc", ".bpmn", ".dmn", ".mmd", ".puml", ".plantuml"}
SOURCE_EXTENSIONS = {".py", ".pyc", ".js", ".ts", ".tsx", ".jsx", ".c", ".cpp", ".h", ".java",
                     ".cs", ".go", ".rs", ".rb", ".php", ".sh", ".ps1", ".exe", ".dll", ".class",
                     ".kt", ".kts", ".scala", ".swift", ".sql", ".lua", ".bat", ".cmd", ".bash"}


REVIEW_EXCLUDED = SCOPE.SERVICE_NAMES | {".git", ".work", ".research", "changes"}


def review_document(path: Path) -> bool:
    return path.suffix == ".md" or (path.parts[0] == "02-specifications" and path.suffix.lower() in CONTRACT_EXTENSIONS)


def review_files_match(hashes: dict[str, str], before: dict[str, bytes], after: dict[str, bytes]) -> bool:
    """Check both content and membership against the inventory at review start."""
    for name in before.keys() | after.keys():
        if hashes.get(name) != (sha256(before[name]).hexdigest() if name in before else None):
            return False
    # A missing input is absent from both sides of the projection. Check
    # discovered documents and declared extension-specific sidecars as well.
    for name in hashes.keys() - before.keys():
        path = Path(name)
        if review_document(path) and not any(part.casefold() in REVIEW_EXCLUDED for part in path.parts):
            return False
    for name, data in before.items():
        if name.startswith("02-specifications/") and name.endswith(".md"):
            machine = declared_review_sidecar(data)
            if machine:
                target = Path(name).with_name(machine).as_posix()
                if target in hashes and target not in before:
                    return False
    return True


def declared_review_sidecar(content: bytes) -> str | None:
    import yaml

    try:
        header = header_text(content.decode("utf-8-sig"))
        if "sidecar" not in header and "schema" not in header:
            return None
        fields = yaml.safe_load(header)
    except (UnicodeError, ValueError, yaml.YAMLError):
        return None  # Malformed legacy metadata remains available as review evidence.
    if not isinstance(fields, dict) or fields.get("type") not in SCOPE.SIDECAR_TYPES:
        return None
    legacy = fields.get("schema")
    name = fields.get("sidecar") or (legacy.get("file") if isinstance(legacy, dict) else None)
    if not isinstance(name, str):
        return None
    try:
        path = SCOPE.relative_path(name)
    except ValueError:
        return None
    if (len(path.parts) == 1 and path.suffix.lower() not in SOURCE_EXTENSIONS
            and path.name == name and name.casefold() not in REVIEW_EXCLUDED):
        return name
    return None


def spec_slice(factory: Path, *, review: bool = False, targets: tuple = (), targets_only: bool = False) -> dict[str, bytes]:
    """Read Markdown and declared sidecars only; never recurse outside allowed layers."""
    result = {}

    def visit(path: Path) -> None:
        path = safe_path(path)
        relative = path.relative_to(factory).as_posix()
        if path.is_dir():
            for child in sorted(path.iterdir()):
                if review and child.name.casefold() in REVIEW_EXCLUDED:
                    continue
                require(child.name not in {".git", ".work", "changes", "03-codemap"},
                        f"unexpected service/code directory in specification layer: {child}")
                visit(child)
        elif path.suffix == ".md" or (review and review_document(Path(relative))):
            if relative != "00-masterspec-index.md":
                SCOPE.target_path(relative)
            result[relative] = regular(path).read_bytes()

    if not targets_only:
        index = safe_path(factory / "00-masterspec-index.md")
        if not review or index.exists():
            visit(index)
        for name in ["00-glossary.md", *sorted(SCOPE.LAYERS)]:
            candidate = safe_path(factory / name)
            if candidate.exists():
                visit(candidate)
    if review:
        for relative in targets:
            name = relative.as_posix()
            if name not in result:
                path = safe_path(factory / name)
                if path.is_file():
                    result[name] = regular(path).read_bytes()
        # Also retain an explicitly owned local machine file of an extension-defined format.
        for relative, content in list(result.items()):
            if not relative.startswith("02-specifications/") or not relative.endswith(".md"):
                continue
            name = declared_review_sidecar(content)
            if name:
                machine = (Path(relative).parent / name).as_posix()
                path = safe_path(factory / machine)
                if machine not in result and path.is_file():
                    result[machine] = regular(path).read_bytes()
        return result
    for relative, content in list(result.items()):
        if relative in {"00-masterspec-index.md", "00-glossary.md"}:
            continue
        text = content.decode("utf-8-sig")
        header = header_text(text)
        # Unchanged legacy Markdown does not acquire new metadata requirements.
        # A declared machine pair still needs an unambiguous bounded sidecar.
        if re.search(r"(?m)^.*\bsidecar(?:_format)?\b.*:", header):
            metadata = SCOPE.frontmatter(factory / relative)
            slug = metadata.get("slug")
            require(isinstance(slug, str) and bool(slug), f"sidecar companion has no slug: {relative}")
            machine = SCOPE.sidecar(metadata, slug)
            if machine:
                name = (Path(relative).parent / machine).as_posix()
                SCOPE.target_path(name)
                result[name] = regular(factory / name).read_bytes()
    return result


def body_start(lines: list[str]) -> int:
    if not lines or lines[0].lstrip("\ufeff") != "---":
        return 0
    end = next((i for i in range(1, len(lines)) if lines[i] == "---"), None)
    require(end is not None, "unterminated target frontmatter")
    return end + 1


def visible_body_lines(text: str) -> list[str]:
    original, visible = visible_lines(text)
    # Frontmatter is metadata, never the body of a normal diff operation.
    start = body_start(original)
    visible[:start] = [""] * start
    return visible


def h2_title(line: str) -> str:
    match = re.fullmatch(r" {0,3}##[ \t]+(.*)", line)
    if not match:
        return ""
    # ATX headings may end with a space and optional closing hashes.
    return re.sub(r"(?:^|[ \t]+)#+$", "", match[1].strip())


def section_range(text: str, selector: str, *, glossary: bool = False) -> tuple[int, int, int]:
    """Return body line bounds and level, ignoring fenced examples and comments."""
    selector = selector.strip()
    if selector.startswith("`") and selector.endswith("`") and selector.count("`") == 2:
        selector = selector[1:-1]
    if selector == "## Шаги выполнения" or selector.startswith(("## Шаг ", "## НФТ NFR-")):
        from evidence_markdown import Document
        start, end = Document(text).section_range(selector[3:])
        return start, end, 2
    visible = visible_body_lines(text)
    chain = [SCOPE.literal(part) for part in selector.split("→")]
    lower, upper, level = 0, len(visible), 0 if glossary else 1
    for heading in chain:
        match = re.fullmatch(r"(#{1,6})\s+\S.*", heading)
        require(match is not None and len(match[1]) > level, f"invalid heading route: {selector}")
        level = len(match[1])
        positions = [i for i in range(lower, upper) if visible[i] == heading]
        require(len(positions) == 1, f"section missing or ambiguous: {selector}")
        lower = positions[0] + 1
        upper = next((i for i in range(lower, upper)
                      if re.match(rf"^ {{0,3}}#{{1,{level}}}(?:[ \t]|$)", visible[i])), upper)
    return lower, upper, level


def diff_blocks(text: str, *, review: bool = False) -> list[dict[str, str]]:
    original, visible = visible_lines(text)
    starts = [i for i, line in enumerate(visible) if re.match(r"^##\s+4(?:\.|\s|$)", line)]
    require(len(starts) == 1, "expected one section 4")
    start = starts[0] + 1
    end = next((i for i in range(start, len(visible)) if re.match(r"^#{1,2}\s", visible[i])), len(visible))
    blocks = [i for i in range(start, end) if re.match(r"^#{3,4}\s+4\.\d+(?:\.|\s|$)", visible[i])]
    result = []
    for left, right in zip(blocks, [*blocks[1:], end]):
        fields = {}
        for line in visible[left + 1:right]:
            field, value = SCOPE.diff_field(line)
            if field:
                fields.setdefault(field, []).append(value)

        def one(*names: str) -> str:
            values = [v for name in names for v in fields.get(name, [])]
            require(len(values) == 1 and values[0], f"diff block needs exactly one {'/'.join(names)}")
            return values[0]

        record = {"path": SCOPE.target_path(one("Файл")).as_posix(),
                  "operation": SCOPE.literal(one("Тип правки", "Тип"))}
        if review and record["operation"] == "set-frontmatter":
            record.update(field=SCOPE.literal(one("Поле")), before=one("Было"), after=one("Стало"),
                          basis=one("Основание"))
            result.append(record)
            continue
        require(record["operation"] in {"modify-bullet", "replace-section", "add-subsection", "add-section"},
                f"unsupported projection operation: {record['operation']}")
        record["section"] = one("Раздел")
        for label, key in (("ДО:", "before"), ("ПОСЛЕ:", "after")):
            found = [i for i in range(left + 1, right) if visible[i].strip() == label]
            require(len(found) <= 1, f"duplicate {label} payload")
            if not found:
                require(key == "before" and record["operation"] != "modify-bullet", f"missing {label}")
                record[key] = ""
                continue
            fence_line = found[0] + 1
            while fence_line < right and not original[fence_line].strip():
                fence_line += 1
            marker = re.fullmatch(r"\s{0,3}(`{3,}|~{3,})([^\n]*)", original[fence_line]) if fence_line < right else None
            require(marker is not None, f"{label} must use a fenced payload")
            closing = next((i for i in range(fence_line + 1, right)
                            if re.fullmatch(r"\s{0,3}" + re.escape(marker[1][0]) +
                                            "{" + str(len(marker[1])) + r",}\s*", original[i])), None)
            require(closing is not None, f"unterminated {label} payload")
            record[key] = "\n".join(original[fence_line + 1:closing])
        result.append(record)
    return result


def apply_block(data: bytes, block: dict[str, str]) -> bytes:
    text = data.decode("utf-8-sig")
    lines = text.splitlines(keepends=True)
    start, end, level = section_range(text, block["section"], glossary=block.get("path") == "00-glossary.md")
    newline = "\r\n" if "\r\n" in text else "\n"
    after = block["after"].splitlines()
    _, after_visible = visible_lines(block["after"])
    operation = block["operation"]
    if operation == "add-section":
        require(level == 2, "add-section requires an H2 anchor")
        heading_index = next((i for i, line in enumerate(after) if line.strip()), len(after))
        title = h2_title(after_visible[heading_index]) if heading_index < len(after) else ""
        require(bool(title) and after[heading_index].startswith("##"), "add-section must start with an H2 heading")
        require(all(h2_title(line) != title for line in visible_body_lines(text)), "add-section heading already exists")
        after = after[heading_index:]
        after_visible = after_visible[heading_index + 1:]
    require(not any(re.match(rf"^ {{0,3}}#{{1,{level}}}(?:[ \t]|$)", line) for line in after_visible),
            "payload escapes its selected section")
    if level == 2 and block["section"].strip(" `").startswith(("## Шаг ", "## НФТ NFR-", "## Шаги выполнения")):
        from evidence_markdown import Document
        content = after[1:] if operation == "add-section" else after
        require(not Document("\n".join(content)).sections, "payload escapes its selected section")
    if operation == "modify-bullet":
        before = block["before"].splitlines()
        require(bool(before), "modify-bullet requires nonempty BEFORE")
        normalized = [line.lstrip(" \t") for line in before]
        candidates = [i for i in range(start, end - len(before) + 1)
                      if [line.rstrip("\r\n").lstrip(" \t") for line in lines[i:i + len(before)]] == normalized]
        require(len(candidates) == 1, f"BEFORE must match exactly once: {block['path']} / {block['section']}")
        left, right = candidates[0], candidates[0] + len(before)
        terminal = lines[right - 1].endswith(("\n", "\r"))
        replacement = [line + newline for line in after]
        if replacement and not terminal:
            replacement[-1] = replacement[-1].rstrip("\r\n")
        lines[left:right] = replacement
    elif operation == "replace-section":
        # BEFORE is review history for this operation; snapshot checks guard drift.
        prefix = [newline] if start < end and not lines[start].strip() else []
        suffix = [newline] if start < end and not lines[end - 1].strip() else []
        lines[start:end] = prefix + [line + newline for line in after] + suffix
    elif operation == "add-section":
        # Insert after all descendants, preserving the file's line ending at EOF.
        insertion = [line + newline for line in after]
        if not lines[end - 1].endswith(("\r", "\n")):
            lines[end - 1] += newline
            insertion[-1] = after[-1]
        if lines[end - 1].strip():
            insertion.insert(0, newline)
        if end < len(lines):
            insertion.append(newline)
        lines[end:end] = insertion
    else:
        require(operation == "add-subsection", f"unsupported projection operation: {operation}")
        first = next((line for line in after_visible if line.strip()), "")
        require(re.match(rf"^#{{{level + 1}}}\s+\S", first) is not None,
                "add-subsection must start with a direct child heading")
        _, visible = visible_lines(text)
        require(first not in visible[start:end], "add-subsection heading already exists")
        position = next((i for i in range(start, end) if visible[i].strip() == "---"), end)
        prefix = [] if position > 0 and not lines[position - 1].strip() else [newline]
        lines[position:position] = prefix + [line + newline for line in after] + [newline]
    result = "".join(lines)
    visible_lines(result)  # Reject newly broken fences/comments, never silently truncate.
    return (b"\xef\xbb\xbf" if data.startswith(b"\xef\xbb\xbf") else b"") + result.encode("utf-8")


def update_ownership(data: bytes, block: dict, added: list) -> bytes:
    """Replace only the selected top-level ownership field; keep unrelated bytes intact."""
    import yaml

    name = SCOPE.literal(block["field"])
    require(name in {"contract_origin", "contract_source", "legacy_code_enum"},
            f"unsupported set-frontmatter field: {name}")
    text = data.decode("utf-8-sig")
    match = re.match(r"\A---\r?\n(.*?)^---[ \t]*(?:\r?\n|$)", text, re.M | re.S)
    require(match is not None, "missing YAML header for set-frontmatter")
    header = match[1]
    try:
        metadata = yaml.safe_load(header)
        fields = yaml.compose(header)
        old = yaml.safe_load(block["before"])
        new = yaml.safe_load(block["after"])
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid set-frontmatter YAML: {exc}") from exc
    require(isinstance(metadata, dict) and metadata.get("type") in {"api", "data-schema", "data"},
            "set-frontmatter ownership requires an API or data contract")
    pairs = [(k, v) for k, v in fields.value if k.value == name]
    require(len(pairs) == 1 and metadata.get(name) == old, f"old {name} differs from baseline")
    if name == "contract_origin":
        decisions = {slug for kind, slug, _ in added if kind in {"dr", "decision-record"}}
        basis = re.search(r"(?:->|→)\s*(dr-[a-z0-9-]+)\b", block["basis"])
        require(old == "imported" and new == "authored" and basis and basis[1] in decisions,
                "adopting contract_origin requires imported -> authored and a declared DR in this change")
        value = "authored"
    elif name == "legacy_code_enum":
        require(metadata.get("type") == "api" and isinstance(new, list) and isinstance(old, list)
                and all(isinstance(op, str) for op in old + new) and len(new) == len(set(new))
                and set(new) < set(old), "legacy_code_enum exceptions can only be removed")
        value = json.dumps(new, ensure_ascii=False)
    else:
        require(metadata.get("contract_origin") == "imported" and isinstance(new, dict) and
                all(isinstance(new.get(k), str) and new[k].strip() for k in ("uri", "revision", "sha256")) and
                re.fullmatch("[0-9a-f]{64}", new["sha256"]), "re-import requires uri, revision and sha256")
        value = json.dumps(new, ensure_ascii=False)
    key, node = pairs[0]
    # Replace the value, including an old block mapping, preserving subsequent top-level fields.
    end = node.end_mark.index
    if end > 0 and header[end - 1] == "\n":
        end -= 2 if header[:end].endswith("\r\n") else 1
    replaced = header[:key.end_mark.index] + ": " + value + header[end:]
    require(yaml.safe_load(replaced) == {**metadata, name: new}, f"ambiguous {name} replacement")
    return (b"\xef\xbb\xbf" if data.startswith(b"\xef\xbb\xbf") else b"") + (
        text[:match.start(1)] + replaced + text[match.end(1):]).encode("utf-8")


def project_plan(change: Path, factory: Path, baseline: dict[str, bytes], *,
                 review: bool = False, text: str | None = None,
                 draft: dict[str, bytes] | None = None) -> dict[str, bytes]:
    def staged(name: str) -> bytes:
        if draft is None:
            return regular(change / "new" / name).read_bytes()
        require("new/" + name in draft, f"missing staged input: {name}")
        return draft["new/" + name]

    if text is None:
        text = regular(change / "change.md").read_text(encoding="utf-8-sig")
    lines = SCOPE.markdown_lines(text)
    groups = {operation: SCOPE.declarations(lines, number) for operation, number in
              (("MODIFIED", "2.1"), ("ADDED", "2.2"), ("REMOVED", "2.3"))}
    planned = baseline.copy()
    blocks = diff_blocks(text, review=review)
    require({block["path"] for block in blocks} ==
            {path.as_posix() for _, _, path in groups["MODIFIED"] if path.suffix == ".md"},
            "parsed diff targets differ from MODIFIED declarations")
    for block in blocks:
        name = block["path"]
        require(name in planned, f"missing MODIFIED target: {name}")
        if block["operation"] == "set-frontmatter":
            planned[name] = update_ownership(planned[name], block, groups["ADDED"])
        else:
            planned[name] = apply_block(planned[name], block)
    removals = set()
    for operation, rows in groups.items():
        for _, slug, relative in rows:
            name = relative.as_posix()
            if operation == "ADDED":
                require(name not in planned, f"ADDED collision: {name}")
                artifact = change / "new" / relative.name
                planned[name] = staged(relative.name)
                metadata = SCOPE.frontmatter(artifact, data=planned[name]) if name != "00-glossary.md" else {}
                machine = SCOPE.sidecar(metadata, slug)
                if machine:
                    target = (relative.parent / machine).as_posix()
                    require(target not in planned, f"ADDED sidecar collision: {target}")
                    planned[target] = staged(machine)
            elif operation == "REMOVED":
                removals.add(name)
                if relative.suffix == ".md" and name != "00-glossary.md":
                    require(name in baseline, f"missing REMOVED target: {name}")
                    metadata = SCOPE.frontmatter(factory / name, optional=True, data=baseline[name]) or {}
                    machine = SCOPE.sidecar(metadata, slug, removing=True)
                    if machine:
                        removals.add((relative.parent / machine).as_posix())
            elif relative.suffix != ".md":
                owner = (relative.parent / (slug + ".md")).as_posix()
                if review:
                    # Ownership follows the projected companion. A re-import must name the new content.
                    import yaml
                    metadata = yaml.safe_load(header_text(planned[owner].decode("utf-8-sig"))) or {}
                    origin = metadata.get("contract_origin", "authored")
                    if origin == "imported":
                        require(any(b["path"] == owner and b.get("field") == "contract_source" for b in blocks),
                                f"imported sidecar replacement requires contract_source update: {name}")
                    else:
                        require(origin == "authored", f"unknown contract_origin: {owner}")
                else:
                    require(owner in baseline, f"missing sidecar owner: {owner}")
                    header = header_text(baseline[owner].decode("utf-8-sig"))
                    origins = re.findall(r"(?m)^contract_origin:\s*(.*?)\s*$", header)
                    require(len(origins) == 1 and origins[0] in {"authored", '"authored"', "'authored'"},
                            f"projection only supports explicitly authored sidecar replacements: {name}")
                planned[name] = staged(relative.name)
    for block in blocks:
        if block.get("field") == "contract_source":
            import yaml
            owner = Path(block["path"])
            meta = yaml.safe_load(header_text(planned[block["path"]].decode("utf-8-sig")))
            sidecar = SCOPE.sidecar(meta, owner.stem)
            require(sidecar is not None, f"re-import needs a declared sidecar: {owner}")
            target = (owner.parent / sidecar).as_posix()
            require(target in planned and meta["contract_source"]["sha256"] == sha256(planned[target]).hexdigest(),
                    f"contract_source digest differs from projected sidecar: {target}")
    for name in removals:
        require(name in baseline, f"missing REMOVED target: {name}")
        planned.pop(name)
    return planned


def change_inputs(change: Path) -> dict:
    result = {"change.md": regular(change / "change.md").read_bytes()}
    for name in ("import-map.json", "source-inventory.json"):
        path = safe_path(change / name)
        if path.exists():
            result[name] = regular(path).read_bytes()
    require(("import-map.json" in result) == ("source-inventory.json" in result),
            "Native import requires both import-map.json and source-inventory.json")
    staging = safe_path(change / "new")
    if staging.exists():
        require(staging.is_dir(), "new/ must be a directory")
        for path in sorted(staging.iterdir()):
            SCOPE.relative_path(path.name)
            result["new/" + path.name] = regular(path).read_bytes()
    return result


def checked_review_plan(change: Path, factory: Path, *, expected_change: str | None = None,
                        full_snapshot: bool = False) -> tuple:
    """Validate the declarations and apply every operation to an in-memory baseline."""
    # Check names and redirections before opening any bytes in the staging directory.
    regular(change / "change.md")
    source_dir = safe_path(change / "new")
    if source_dir.exists():
        require(source_dir.is_dir(), "new/ must be a directory")
        for source in source_dir.iterdir():
            regular(source)
            require(source.suffix.lower() not in SOURCE_EXTENSIONS, f"source code outside review scope: {source.name}")
    draft = change_inputs(change)
    text = draft["change.md"].decode("utf-8-sig")
    require(expected_change is None or text == expected_change, "Inputs changed during review; begin again")
    lines = SCOPE.markdown_lines(text)
    modified = SCOPE.declarations(lines, "2.1")
    removed = SCOPE.declarations(lines, "2.3")
    targets = tuple(path for _, _, path in (*modified, *SCOPE.declarations(lines, "2.2"), *removed))
    for path in targets:
        require(path.suffix.lower() not in SOURCE_EXTENSIONS and
                not any(part.casefold() in REVIEW_EXCLUDED for part in path.parts),
                f"source/service target outside review scope: {path}")
    # A machine-only row also needs its owner's current contract declaration.
    owners = tuple(path.with_name(slug + ".md") for _, slug, path in (*modified, *removed) if path.suffix != ".md")
    baseline = spec_slice(factory, review=True, targets=targets + owners, targets_only=not full_snapshot)
    # Removal accepts legacy headers whose unrelated fields may carry local
    # YAML tags. Use exactly the scope parser, even for an unknown extension.
    for _, slug, path in removed:
        if path.suffix != ".md" or path.as_posix() not in baseline:
            continue
        meta = SCOPE.frontmatter(factory / path, optional=True, data=baseline[path.as_posix()])
        machine = SCOPE.sidecar(meta or {}, slug, removing=True)
        if machine:
            pair = SCOPE.target_path((path.parent / machine).as_posix())
            require(pair.suffix.lower() not in SOURCE_EXTENSIONS, f"source file outside review scope: {pair}")
            require(not any(item == pair for _, _, item in modified),
                    f"REMOVED pair conflicts with MODIFIED declaration: {pair}")
            targets += (pair,)
            if pair.as_posix() not in baseline:
                baseline[pair.as_posix()] = regular(factory / pair).read_bytes()
    # Scope and projection must see the exact same bytes, even if a live
    # working file changes and is restored during review.
    change_root, factory_root = change.resolve(), factory.resolve()
    inputs = {change_root / name: data for name, data in draft.items()}
    inputs.update({factory_root / name: data for name, data in baseline.items()})
    SCOPE.check(change, factory, snapshot=inputs)
    imported = "import-map.json" in draft
    planned = project_plan(change, factory, baseline, review=not imported, text=text, draft=draft)
    for _, _, path in modified:
        name = path.as_posix()
        require(planned[name] != baseline[name], f"MODIFIED target is unchanged: {name}")
    return draft, targets, baseline, planned


def review_projection(change: Path, run: str | None = None) -> dict:
    change = safe_path(change)
    require(change.is_dir() and change.parent.name == "changes" and change.parent.parent.name == "openspec",
            "expected the change directory directly under openspec/changes")
    require(re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", change.name) and change.name != "archive",
            "expected an active change")
    factory = SCOPE.project_directory(change.parent.parent.parent, "specs")
    run = run or "review-" + uuid.uuid4().hex[:12]
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", run), "run must be one safe directory name")
    SCOPE.relative_path(run)
    work = safe_path(change / ".work")
    output = safe_path(work / run)
    require(not output.exists(), f"review output already exists: {output}")
    draft, targets, baseline, planned = checked_review_plan(change, factory, full_snapshot=True)
    report = {"result": "review-projection", "production_apply": False, "scope": "spec-only",
              "baseline": str(output / "baseline"), "after": str(output / "after"),
              "changed_files": sorted(name for name in baseline.keys() | planned.keys()
                                      if baseline.get(name) != planned.get(name))}
    work.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=work, prefix=".projection-") as temp:
        staging = Path(temp) / "output"
        for label, contents in (("baseline", baseline), ("after", planned)):
            dest = staging / label
            dest.mkdir(parents=True)
            for name, data in contents.items():
                target = dest / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        (staging / "projection.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        require(change_inputs(change) == draft and spec_slice(factory, review=True, targets=targets) == baseline,
                "inputs changed during the review projection; retry")
        require(not safe_path(output).exists(), f"review output already exists: {output}")
        staging.rename(output)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("change", type=Path, help="openspec/changes/<name>")
    parser.add_argument("--run", help="new directory name under the package's .work")
    args = parser.parse_args()
    try:
        result = review_projection(args.change, args.run)
    except (ValueError, OSError) as exc:
        print(f"BLOCKER: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
