"""Select the most recent change audit and compare its declared scope with §2."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import re

import yaml

from change_projection import SCOPE, header_text, regular, require


NAME = re.compile(r"route-run-(\d{8}T\d{4}Z)(?:-([a-zA-Z0-9_-]+))?\.md")


def latest(change: Path) -> tuple[Path, str] | None:
    """Order minute collisions numerically. Never fall back to an older passing audit."""
    candidates = []
    for path in change.glob("route-run-*.md"):
        match = NAME.fullmatch(path.name)
        if match:
            stamp, suffix = match.groups()
            number = int(suffix) if suffix and suffix.isdecimal() else bool(suffix)
            candidates.append((stamp, number, path.name, path))
    if candidates:
        stamp, _, _, path = max(candidates)
        return path, stamp
    return None


def elements(text: str) -> list[str]:
    lines = SCOPE.markdown_lines(text)
    starts = [i for i, line in enumerate(lines) if line.strip() == "## По элементам"]
    require(len(starts) == 1, "expected exactly one '## По элементам' table")
    rows = []
    for line in lines[starts[0] + 1:]:
        if re.match(r"^#{1,2}\s", line):
            break
        if line.strip().startswith("|"):
            cells = re.split(r"(?<!\\)\|", line.strip())[1:-1]
            require(line.strip().endswith("|") and cells, "invalid 'По элементам' row")
            rows.append([cell.strip() for cell in cells])
    require(len(rows) >= 2 and all(re.fullmatch(r":?-+:?", cell) for cell in rows[1])
            and all(len(row) == len(rows[0]) for row in rows), "malformed 'По элементам' table")
    return [SCOPE.literal(row[0]) for row in rows[2:] if any(row)]


def inspect_route(change: Path, change_text: str, expected: str) -> tuple[dict, str]:
    """Return a serializable status and the exact document used for the coverage check."""
    result = dict(state="missing", input=expected, file=None, sha256=None, errors=[])
    errors = result["errors"]
    selected = latest(change)
    if not selected:
        errors.append("Missing route-run-<YYYYMMDDTHHMMZ>.md. Recompute the cascade before review")
        return result, ""
    path, stamp = selected
    data = regular(path).read_bytes()
    result.update(file=path.name, sha256=sha256(data).hexdigest())
    text = ""
    try:
        text = data.decode("utf-8-sig")
        datetime.strptime(stamp, "%Y%m%dT%H%MZ")
        fields = yaml.compose(header_text(text), Loader=yaml.SafeLoader)
        require(isinstance(fields, yaml.MappingNode), "missing route-run YAML header")
        for field, value in (("type", "route-run"), ("flow", "change"), ("ts", stamp), ("route_input", expected)):
            nodes = [(k, v) for k, v in fields.value if k.value == field]
            if len(nodes) != 1 or not isinstance(nodes[0][1], yaml.ScalarNode) or nodes[0][1].value != value:
                errors.append(f"{path.name}: expected {field}: {value}")
        lines = SCOPE.markdown_lines(change_text)
        declared = {slug for section in ("2.1", "2.2", "2.3")
                    for _, slug, _ in SCOPE.declarations(lines, section)}
        actual = Counter(elements(text))
        missing, extra = declared - actual.keys(), actual.keys() - declared
        duplicates = {slug for slug, count in actual.items() if count > 1}
        if missing or extra or duplicates:
            errors.append(f"{path.name}: {sum(actual.values())} rows vs {len(declared)} slugs in §2. "
                          f"Missing: {sorted(missing)}, extra: {sorted(extra)}, duplicates: {sorted(duplicates)}")
    except (ValueError, yaml.YAMLError) as exc:
        errors.append(f"{path.name}: {exc}")
    result["state"] = "stale" if errors else "current"
    return result, text
