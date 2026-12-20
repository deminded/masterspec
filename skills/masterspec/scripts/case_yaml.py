"""Read unambiguous case metadata and operation IDs in machine contracts."""
from __future__ import annotations


def mapping(text: str, *, contract: bool = False, key_lines: dict | None = None, line_offset=0) -> dict:
    """Reject duplicate keys instead of silently choosing a classification or a plan."""
    import yaml

    # Machine APIs use integer HTTP response keys and identifiers such as "on".
    # For operation lookup only the exact strings matter.
    class UniqueLoader(yaml.BaseLoader if contract else yaml.SafeLoader):
        def construct_document(self, node):
            if key_lines is not None and isinstance(node, yaml.MappingNode):
                key_lines.update((key.value, key.start_mark.line + 1 + line_offset)
                                 for key, _ in node.value if isinstance(key, yaml.ScalarNode))
            return super().construct_document(node)

        def construct_mapping(self, node, deep=False):
            values = super().construct_mapping(node, deep)
            if len(values) != len(node.value) or any(not isinstance(k, str) for k in values):
                seen = set()
                for key, _ in node.value:
                    value = self.construct_object(key, deep=deep)
                    if not isinstance(value, str) or value in seen:
                        line = key.start_mark.line + 1 + line_offset
                        raise ValueError(f"line {line}: expected unique string keys in YAML, got {value!r}")
                    seen.add(value)
                raise ValueError("expected unique string keys in YAML")
            return values

    try:
        value = yaml.load(text, Loader=UniqueLoader)
    except yaml.MarkedYAMLError as exc:
        # PyYAML reports coordinates in the sliced front matter. Translate
        # both ends (which can be the same mark) back to the physical file.
        marks = (exc.context_mark, exc.problem_mark)
        for mark in {id(m): m for m in marks if m is not None}.values():
            mark.line += line_offset
        at = exc.problem_mark or exc.context_mark
        where = f"line {at.line + 1}: " if at else ""
        raise ValueError(f"{where}invalid YAML: {exc}") from exc
    except (yaml.YAMLError, RecursionError) as exc:
        raise ValueError(f"invalid YAML: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError("expected a YAML mapping")
    return value


def operations(document: dict):
    """Only real operation declarations count, never examples or external references."""
    if "openapi" in document:
        sections = ("paths", "webhooks")
        verbs = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
    elif str(document.get("asyncapi", "")).startswith("2."):
        sections = ("channels",)
        verbs = {"publish", "subscribe"}
    elif str(document.get("asyncapi", "")).startswith("3."):
        items = document.get("operations")
        if isinstance(items, dict):
            yield from (name for name, operation in items.items() if isinstance(operation, dict))
        return
    else:
        return
    for section in sections:
        items = document.get(section, {})
        if isinstance(items, dict):
            for item in items.values():
                if not isinstance(item, dict):
                    continue
                for verb, operation in item.items():
                    if verb in verbs and isinstance(operation, dict) and isinstance(operation.get("operationId"), str):
                        yield operation["operationId"]
