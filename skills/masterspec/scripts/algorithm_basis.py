"""Business/external algorithms, their sources and consumers in the normative tree."""
from pathlib import PurePosixPath
import re
from urllib.parse import urlsplit

import yaml

from norm_coverage import clauses, dmn_path, dmn_rules


def fields(raw):
    header = re.match(rb"^(?:\xef\xbb\xbf)?---\r?\n(.*?)^---(?:\r?\n|$)", raw, re.M | re.S)
    values = yaml.safe_load(header[1]) if header else {}
    if values and not isinstance(values, dict):
        raise ValueError("Expected a mapping in the Markdown header")
    return values or {}


def references(snapshot):
    result = {}
    for path, data in snapshot.items():
        if not path.endswith(".md") or path == "00-masterspec-index.md":
            continue
        for line, text in enumerate(data.decode("utf-8-sig").splitlines(), 1):
            for m in re.finditer(r"(?<![\w-])(alg-[a-z0-9][a-z0-9-]*)(#rule-\d+)?\b", text):
                if m[1] != PurePosixPath(path).stem:
                    result.setdefault(m[1], []).append((path, line, m[0]))
    return result


def check_algorithms(snapshot, before=None):
    """Existing unclassified mechanics are debt. Losing a decision is never an upgrade."""
    errors, debt = [], []
    docs = {PurePosixPath(p).stem: p for p in snapshot if p.endswith(".md")}
    consumers = references(snapshot)
    for slug, path in docs.items():
        if not slug.startswith("alg-") or not path.startswith("02-specifications/"):
            continue
        meta = fields(snapshot[path])
        if meta.get("status") == "deprecated":
            continue
        basis, ref = meta.get("basis"), str(meta.get("basis_ref") or "").strip()
        previous = fields((before or {}).get(path, b""))
        if not basis and not ref and not previous.get("basis") and (before is None or path in before):
            debt.append(f"{slug}: owner review pending (alg-review), {len(consumers.get(slug, []))} references")
        else:
            if basis not in ("business", "external"):
                errors.append(f"{slug}: basis must be business or external")
            target, _, point = ref.partition("#")
            if target.startswith(("adr-", "dr-", "rules-")):
                owner = fields(snapshot[docs[target]]) if target in docs else {}
                valid = target in docs and owner.get("status") not in {"deprecated", "superseded", "proposed"}
                if valid and point:
                    valid = bool(clauses(target, snapshot[docs[target]]).get(ref))
                if target.startswith("rules-") and not point:
                    valid = False
            else:
                uri = urlsplit(ref)
                valid = basis == "external" and uri.scheme in ("https", "http") and bool(uri.hostname)
            if not valid:
                errors.append(f"{slug}: unresolved basis_ref {ref!r} (rule, decision or external URL)")
        try:
            rules = dmn_rules(snapshot, path)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if rules is None:
            rules = clauses(slug, snapshot[path])
        machine = dmn_path(snapshot, path)
        changed_algorithm = before is not None and (
            before.get(path) != snapshot[path] or machine and before.get(machine) != snapshot[machine]
        )
        for owner, line, address in consumers.get(slug, []):
            if "#" in address and not rules.get(address):
                message = f"{owner}:{line}: unresolved {address}"
                # Old indirect fault sources are checked against the selected
                # steps by the plan validator, including deliberate retirements.
                direct = PurePosixPath(owner).stem.startswith(("tc-acc-", "tc-int-"))
                changed = before is not None and (before.get(owner) != snapshot[owner] or
                                                   direct and changed_algorithm)
                (errors if basis or ref or changed else debt).append(message)
    for slug in consumers.keys() - docs.keys():
        if before is not None and any(PurePosixPath(path).stem == slug for path in before):
            errors.append(f"{slug}: still referenced by {consumers[slug][0][0]}")
    return errors, debt
