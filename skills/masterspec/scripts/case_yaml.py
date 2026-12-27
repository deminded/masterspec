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


def operations(document: dict, *, path="api.yaml", snapshot=None):
    """Use the same resolved declarations as the per-operation business code registry."""
    from contract_validation import SnapshotContract

    contract = SnapshotContract(document, path, snapshot)
    if contract.errors:
        raise ValueError("; ".join(contract.errors))
    for name, _ in contract.operations():
        if isinstance(name, str) and name:
            yield name
