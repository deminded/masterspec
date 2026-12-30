"""Reviewed, release-bound migration of the last legacy factory snapshot."""
from datetime import date
from functools import cache
import json
import os
from pathlib import Path
import posixpath
import re
import tempfile
import stat
from urllib.parse import unquote

from algorithm_basis import check_algorithms, fields, references
from case_yaml import mapping
from change_projection import spec_slice, visible_lines
from evidence_markdown import parser
from norm_coverage import case_path, check_step
from operation_codes import read_codes
import test_links
import workflow as work


INDEX = "00-masterspec-index.md"
OLD = "03-codemap"
URL = re.compile(r"(?:https?://|ssh://|git://|git@)[^\s<>|\x60\]]+")
RELEASE = work.release


def certificate_commit(flow, cert):
    path = flow.state_file.relative_to(flow.root).as_posix()
    rev = work.git_output(flow.root, "--literal-pathspecs", "log", "-1", "--format=%H",
                          "-S" + cert["inputs"], "--", path).decode().strip()
    work.ensure(rev, "Commit the original certificate before migrating")
    return rev


def historical_inputs(flow, cert):
    """Recover the v4 verify argument from committed blobs. Never open a live map."""
    rev = certificate_commit(flow, cert)
    prefix = os.fsdecode(work.git_output(flow.root, "rev-parse", "--show-prefix")).rstrip("\r\n")
    values = {}
    listing = work.git_output(flow.root, "ls-tree", "-r", "--name-only", "-z", rev, "--", "openspec/specs/" + OLD)
    for raw in listing.split(b"\0")[:-1]:
        name = os.fsdecode(raw)
        data = work.git_output(flow.root, "cat-file", "--filters", f"{rev}:{prefix}{name}")
        values[name.removeprefix("openspec/specs/")] = work.digest(data)
    return (values,)


def restore_spec(flow, cert, target):
    """Materialize only normative inputs, at the commit that first stored this receipt."""
    rev = certificate_commit(flow, cert)
    prefix = os.fsdecode(work.git_output(flow.root, "rev-parse", "--show-prefix")).rstrip("\r\n")
    layers = ("00-masterspec-index.md", "00-glossary.md", "01-requirements", "02-specifications", "04-decisions")
    entries = work.git_output(flow.root, "ls-tree", "-r", "-z", rev, "--",
                              *("openspec/specs/" + folder for folder in layers))
    for entry in entries.split(b"\0")[:-1]:
        info, raw = entry.split(b"\t", 1)
        name = os.fsdecode(raw)
        work.ensure(info.startswith(b"100") and name.startswith("openspec/specs/"),
                    f"Invalid historical specification file: {name}")
        path = work.child(target, *Path(name.removeprefix("openspec/specs/")).parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as file:
            file.write(work.git_output(flow.root, "cat-file", "--filters", f"{rev}:{prefix}{name}"))
    return rev


def _header(data, **updates):
    match = re.match(rb"^(?:\xef\xbb\xbf)?---\r?\n(.*?)^---(?:\r?\n|$)", data, re.M | re.S)
    work.ensure(match, "Missing YAML header")
    body = match[1]
    newline = b"\r\n" if b"\r\n" in body else b"\n"
    for field, value in updates.items():
        rule = rb"(?m)^" + field.encode() + rb":[^\r\n]*(?:\r?\n|$)"
        entry = field + ": " + json.dumps(value, ensure_ascii=False)
        if re.search(rule, body):
            body = re.sub(rule, lambda _: entry.encode() + newline, body)
        else:
            body += entry.encode() + newline
    result = data[:match.start(1)] + body + data[match.end(1):]
    work.ensure(all(fields(result).get(k) == v for k, v in updates.items()), "Ambiguous YAML edit")
    return result


def _extend(raw, heading, entries):
    newline = "\r\n" if b"\r\n" in raw else "\n"
    text = raw.decode()
    source = text.splitlines(keepends=True)
    visible = visible_lines(text)[1]
    matches = [i for i, line in enumerate(visible)
               if re.fullmatch(r"##\s+" + re.escape(heading) + r"(?:\s+.*)?", line)]
    work.ensure(len(matches) <= 1, f"Ambiguous migration section: {heading}")
    offset = matches[0] + 1 if matches else len(visible)
    end = next((i for i in range(offset, len(visible)) if re.match(r"^#{1,2}\s", visible[i])), len(visible))
    section = "\n".join(visible[offset:end])
    known = {value.rstrip(".,)") for value in URL.findall(section)}
    items = {line.strip().removeprefix("- ") for line in section.splitlines()}
    lines = ["- " + value for value in entries if value not in (known if URL.fullmatch(value) else items)]
    if not lines:
        return raw
    prefix = "".join(source[:offset])
    if not matches:
        prefix = prefix.rstrip() + newline * 2 + "## " + heading + newline
    elif not prefix.endswith("\n"):
        prefix += newline
    return (prefix + newline.join(lines) + newline + "".join(source[offset:])).encode()


def _api_companions(snapshot):
    for path, data in snapshot.items():
        slug = Path(path).stem
        if not (slug.startswith("api-") and path.endswith(".md")):
            continue
        meta = fields(data)
        machine = meta.get("sidecar") or (meta.get("schema") or {}).get("file")
        if machine:
            yield path, meta, Path(path).with_name(machine).as_posix()


def _dismissed(error, operations):
    """The contract never carried these codes: a gap to fix when the API is next changed."""
    return any(error.startswith(f"{op}: no code at the response root") for op in operations)


def _contracts(snapshot, decisions, report, edits):
    for path, meta, address in _api_companions(snapshot):
        slug = Path(path).stem
        data = snapshot[path]
        raw = snapshot.get(address)
        if not raw:
            report["blockers"].append(f"{slug}: missing contract {address}")
            continue
        choice = decisions.get(slug, {})
        # Only the owner knows whether a nested code is a rejection or, say, a status.
        named = choice.get("fields", {})
        chosen = {op: pointer.removeprefix("#") for op, pointer in named.items() if pointer != "—"}
        registry = read_codes(data.decode("utf-8-sig"), raw, path=address, snapshot=snapshot, chosen=chosen)
        report["blockers"].extend(f"{slug}: {error}" for error in registry.contract_errors)
        enums = {op: {key: sorted(values) for key, values in pointers.items()}
                 for op, pointers in (registry.enums | registry.missing_ids).items() if pointers}
        unassigned = {op: {key: sorted(values) for key, values in pointers.items()}
                      for op, pointers in registry.unassigned.items()}
        authored = meta.get("contract_origin", "authored") == "authored"
        noted = set(unassigned)
        if registry.legacy is None:
            # Migration converts the old line only. A current table stays the owner's to edit.
            report["debt"].extend(f"{slug}: {op} has nested code enums {sorted(pointers)}, "
                                  "name the business code field or use N/A when the API is next changed"
                                  for op, pointers in unassigned.items())
            unassigned = {}
            if not enums:
                continue
        operations = sorted(registry.operations)
        report["contracts"][slug] = dict(operations=operations, enums=enums, authored=authored,
                                         legacy=sorted(registry.legacy) if registry.legacy is not None else None)
        if unassigned:
            report["contracts"][slug]["unassigned_enums"] = unassigned
        if registry.missing_ids:
            missing = sorted(registry.missing_ids)
            report["contracts"][slug]["missing_operation_ids"] = missing
            # A location identifies an old operation for review, never a new registry row.
            if enums or unassigned:
                report["blockers"].append(f"{slug}: assign operationId at {missing} before deciding on enums")
            else:
                report["debt"].append(f"{slug}: assign operation IDs at {missing} when touched")
            continue
        if not operations:
            report["debt"].append(f"{slug}: assign operation IDs when touched")
            continue
        pending = [f"{slug}: {op} has nested code enums {sorted(pointers)}, "
                   "name the business code field in decisions or use —"
                   for op, pointers in unassigned.items() if named.get(op) != "—"]
        if pending:
            report["blockers"].extend(pending)
            continue
        retain = enums and authored and not set(enums) <= set(meta.get("legacy_code_enum", []))
        if retain:
            if sorted(choice.get("keep_enum", [])) != sorted(enums):
                report["blockers"].append(f"{slug}: owner must explicitly retain or remove enums {sorted(enums)}")
                continue
        if registry.legacy is not None:
            codes = choice.get("codes")
            if codes is None and len(operations) == 1:
                codes = {operations[0]: sorted(registry.legacy)}
            if codes is None and not enums and not chosen:
                report["debt"].append(f"{slug}: owner must allocate codes on first affected change")
                continue
            if (not isinstance(codes, dict) or sorted(codes) != operations or
                    not all(isinstance(v, list) and all(isinstance(c, str) for c in v) for v in codes.values())
                    or set().union(*codes.values()) != registry.legacy):
                report["blockers"].append(f"{slug}: assign every old code and operation explicitly")
                continue
            rows = ["| operationId | Коды | Поле enum |", "|---|---|---|"]
            for op in operations:
                pointers = list(enums.get(op, {}))
                field = chosen.get(op) or (pointers[0] if len(pointers) == 1 else "—")
                rows.append(f"| {op} | {', '.join(codes[op]) or 'N/A'} | {field} |")
            newline = "\r\n" if b"\r\n" in data else "\n"
            replacement = newline.join(rows)
            visible = visible_lines(data.decode("utf-8-sig"))[1]
            if not any(re.fullmatch(r"## Business-reject codes[ \t]*", line, re.I) for line in visible):
                replacement = "## Business-reject codes" + newline + replacement
            lines = data.decode().splitlines(keepends=True)
            index = registry.legacy_line - 1
            line = lines[index]
            work.ensure(re.match(r"(?i)^[ \t]*-[ \t]*\*\*Business-reject codes:\*\*", line),
                        f"{slug}: ambiguous legacy registry line")
            lines[index] = replacement + line[len(line.rstrip("\r\n")):]
            data = "".join(lines).encode()
        if retain:
            data = _header(data, legacy_code_enum=sorted(enums))
        issues = read_codes(data.decode("utf-8-sig"), raw, path=address, snapshot=snapshot).errors
        for error in issues:
            report["debt" if _dismissed(error, noted) else "blockers"].append(f"{slug}: {error}")
        if data != snapshot[path]:
            edits[path] = data


def _index_without_map(data, *, keep_line_numbers=False):
    lines = data.splitlines(keepends=True)
    visible = visible_lines(data.decode("utf-8-sig"))[1]
    result = []
    skipping = False
    for i, line in enumerate(lines):
        if re.match(r"^ {0,3}#{1,2}\s", visible[i]):
            skipping = bool(re.match(r"^ {0,3}##\s+5(?:\.|\s|$)", visible[i]))
        if not skipping:
            result.append(line)
        elif keep_line_numbers:
            result.append(b"\n")
    return b"".join(result)


def _map_link_lines(name, text):
    if not name.endswith(".md"):
        return text.splitlines()
    lines = visible_lines(text)[1]
    # Mermaid fences are rendered diagrams, so their links remain live.
    if "mermaid" in text.casefold():
        for token in parser().parse(text):
            if token.type == "fence" and token.info.strip().casefold() == "mermaid":
                for pos, line in enumerate(token.content.splitlines(), token.map[0] + 1):
                    lines[pos] = line.partition("%%")[0]
    return lines


def _map_target(name, address):
    if OLD not in address:
        return False
    path = re.split(r"[?#]", address, maxsplit=1)[0].rstrip(".,")
    # Factory paths are rooted at specs. Resolve relative URLs against the
    # referring artifact in the snapshot without reading the working tree.
    if path.startswith(("/", "openspec/specs/", OLD + "/")) or path == OLD:
        target = posixpath.normpath(path.lstrip("/"))
    else:
        target = posixpath.normpath(posixpath.join("openspec/specs", posixpath.dirname(name), path))
    target = target.removeprefix("openspec/specs/")
    return target == OLD or target.startswith(OLD + "/")


REMOTE_LINK = re.compile(r"(?<![\w./-])(?:[a-zA-Z][\w+.-]*:)?//[^\s\x60<>|\"'()\[\]]+")


def _git_map_url(url):
    return re.search(r"/openspec/specs/03-codemap(?:/|[?#]|$)", unquote(url))


def _git_link_repair(before, after):
    old, new = (value.decode("utf-8-sig") for value in (before, after))
    if REMOTE_LINK.split(old) != REMOTE_LINK.split(new):
        return False
    return all(a == b or _git_map_url(a) for a, b in zip(REMOTE_LINK.findall(old), REMOTE_LINK.findall(new)))


def _references(name, data, removed, *, warnings=None):
    # Slugs must be real map objects, not arbitrary HTTP headers like trace-id.
    slugs = {Path(p).stem for p in removed}
    if not slugs:
        return
    slug = re.compile(r"(?<![\w./-])(?:" + "|".join(map(re.escape, sorted(slugs))) + r")(?:\.md)?(?![\w/-]|\.\w)")
    text = data.decode("utf-8-sig")
    for number, line in enumerate(_map_link_lines(name, text), 1):
        normalized = line.replace("\\", "/")
        if warnings is not None:
            for url in REMOTE_LINK.findall(normalized):
                if _git_map_url(url):
                    warnings.append(f"{name}:{number}: review remote link to the legacy map: {url}")
        local = unquote(REMOTE_LINK.sub("", normalized)).replace("\\", "/")
        addresses = re.findall(r"[^\s\x60<>|\"'()\[\]{},;=]+", local) if OLD in local else ()
        if slug.search(local) or any(_map_target(name, address) for address in addresses):
            yield f"{name}:{number}: {line.strip()}"


TRACE_PATH = re.compile(r"[\w./-]+\.[A-Za-z0-9]+(?=[:#\x60\s,;)\]]|$)")


def _trace_rows(name, text, report):
    test_columns = set()
    lines = text.splitlines()
    for number, line in enumerate(lines, 1):
        cells = [part.strip() for part in line.strip().strip("|").split("|")]
        if "|" not in line:
            test_columns.clear()
        elif number < len(lines) and "|" in lines[number] and all(
                re.fullmatch(r":?-+:?", part.strip()) for part in lines[number].strip().strip("|").split("|")):
            test_columns = {i for i, c in enumerate(cells)
                            if re.fullmatch(r"(?:авто)?тест(?:ы)?|auto(?:mated)? tests?|tests?",
                                            c.strip("*_` "), re.I)}
            continue
        if all(re.fullmatch(r":?-+:?", c) for c in cells):
            continue
        cases = set(re.findall(r"tc-(?:acc|int)-[a-z0-9-]+(?:#[A-Za-z0-9_.-]+)?", line))
        files = set(re.findall(r"[\w./-]*(?:tests?/|test[_-]|[_-]test\.|Test(?:s)?\.|\.(?:spec|test)\.)[\w./-]*", line))
        links = {}
        for i in test_columns:
            if i >= len(cells) or cells[i] in ("", "—", "-", "N/A"):
                continue
            paths = TRACE_PATH.findall(cells[i])
            if not paths and not re.fullmatch(r"(?:->\s*)?\x60?tc-(?:acc|int)-[a-z0-9-]+(?:#[\w.-]+)?\x60?", cells[i]):
                report["blockers"].append(f"{name}:{number}: unresolved test link {cells[i]}")
                links[i] = []
            if paths:
                links[i] = paths
            files.update(paths)
        if cases or files or links:
            yield f"{name}:{number}", cases, sorted(files), set(re.findall(r"fn-[a-z0-9-]+/OE-[A-Z]+", line)), links


def _trace_data(name, raw, report):
    if not Path(name).stem.startswith("trace-") and fields(raw).get("type") != "scenario-trace":
        return {}
    text = raw.decode("utf-8-sig")
    scenarios = set(re.findall(r"(?:->|→)\s*(scn-[a-z0-9-]+)", text))
    return {address: (cases, paths, facets, scenarios, links)
            for address, cases, paths, facets, links in _trace_rows(name, text, report)}


def _map(root, specs, snapshot, decisions, report, edits):
    links, traces = set(), {}
    for path in work.files(work.child(specs, OLD)):
        name = path.relative_to(specs).as_posix()
        work.ensure(path.stat().st_nlink == 1, f"Linked map file: {name}")
        raw = path.read_bytes()
        report["remove"][name] = work.digest(raw)
        if path.suffix != ".md":
            report["blockers"].append(f"Review unexpected file before removal: {name}")
            continue
        text = raw.decode("utf-8-sig")
        if "repo-map" in path.stem or fields(raw).get("type") == "repo-map":
            links.update(item.rstrip(".,)") for item in URL.findall(text))
            for line in text.splitlines():
                if re.search(r"\bURL\s*:", line, re.I) and not URL.search(line):
                    report["blockers"].append(f"{name}: unresolved repository address {line}")
        traces.update(_trace_data(name, raw, report))
        edits[name] = None
    passports = [p for p in snapshot if work.passport_location(p) and work.passport_stamp(snapshot[p])[0]]
    target = decisions.get("passport", passports[0] if len(passports) == 1 else None)
    report.update(repositories=sorted(links), passport=target)
    if links:
        if target not in passports:
            report["blockers"].append("Select one declared system passport")
        else:
            edits[target] = _extend(snapshot[target], "Репозитории", sorted(links))
    index = snapshot.get(INDEX, b"")
    cleaned = _index_without_map(index)
    report["drop_index_section_5"] = index != cleaned
    gaps = decisions.get("unavailable", [])
    work.ensure(isinstance(gaps, list) and set(gaps) <= links, "unavailable must name mapped repository URLs")
    if gaps and not index:
        report["blockers"].append("Missing index for §7 repository gaps")
    cleaned = _extend(cleaned, "7. Белые пятна", [f"Нет доступа к репозиторию {url}" for url in gaps])
    if index != cleaned:
        edits[INDEX] = cleaned
    report["warnings"] = []
    for name, data in snapshot.items():
        # Diagnose the original index before removing §5 or adding repository gaps to §7.
        source = _index_without_map(data, keep_line_numbers=True) if name == INDEX else edits.get(name, data)
        report["blockers"].extend(_references(name, source, report["remove"], warnings=report["warnings"]))
    _check_traces(root, snapshot, decisions, report, traces)


def _check_traces(root, snapshot, decisions, report, traces):
    if traces:
        roots = decisions.get("code_roots") or [os.path.relpath(work.repo_root(root), root)]
        markers = test_links.inventory(root, roots, warnings=report["debt"])
        report["test_links"] = {}
        from scenario_coverage import steps_by_scenario
        direct = steps_by_scenario(snapshot)

        @cache
        def committed_case(path):
            # Ignored files and assume-unchanged edits can survive a clean status.
            result = RELEASE.git(root, "cat-file", "blob", f"HEAD:./openspec/specs/{path}", allow_failure=True)
            return result.stdout if not result.returncode else None

        @cache
        def step_errors(step):
            errors = check_step(snapshot, step)
            if errors:
                return errors
            path = case_path(step.partition("#")[0])
            committed = committed_case(path)
            if committed is None:
                return [f"{step}: commit the untracked test case {path}"]
            if committed != snapshot[path]:
                return [f"HEAD: {issue}" for issue in check_step({path: committed}, step)]
            return []

        def location_matches(location, path):
            filename = re.sub(r"(?:::[^:]*|:\d+)$", "", location.replace("\\", "/"))
            target = Path(path).as_posix()
            return filename == target or any(filename == (Path(name) / target).as_posix() for name in roots)

        for address, (cases, paths, facets, scenarios, links) in traces.items():
            chosen = decisions.get("trace_steps", {}).get(address)
            candidates = {chosen} if chosen else set(markers)
            if not chosen and not cases and not facets:
                candidates.clear()
            for facet in facets:
                linked = {step for slug, steps in direct.items() if not scenarios or slug in scenarios
                          for step in steps.get(facet, ())}
                if linked or not chosen:
                    candidates &= linked
            # Keep test path repairs separate from errors in the target case.
            matched, found = {}, {}
            for step in sorted(candidates):
                if cases and step not in cases and step.partition("#")[0] not in cases:
                    continue
                locations = [loc for loc in markers.get(step, [])
                             if not paths or any(location_matches(loc, p) for p in paths)]
                if not locations:
                    continue
                matched[step] = locations
                if errors := step_errors(step):
                    report["blockers"].extend(f"{address}: {loc}: mspx:tc {error}"
                                              for loc in locations for error in errors)
                else:
                    found[step] = locations
            report["test_links"][address] = dict(cases=sorted(cases), facets=sorted(facets), files=paths, found=found)
            missing = {p for p in paths if not any(location_matches(loc, p) for group in matched.values() for loc in group)}
            broken = [i for i, cell in links.items() if not cell or missing.intersection(cell)]
            if broken:
                report["test_links"][address].update(repair_columns=sorted(broken), missing_files=sorted(missing))
            if (not matched or missing
                    or any(not any(key == case or key.partition("#")[0] == case for key in matched) for case in cases)):
                report["blockers"].append(f"Missing mspx:tc marker for {address} {sorted(cases | facets)} {paths}")


def _algorithms(root, snapshot, decisions, report, edits):
    docs = snapshot.copy()
    for name in RELEASE.changes(root):
        for file in ("design.md", "test-plan.md", "tasks.md", "change.md"):
            docs[f"changes/{name}/{file}"] = work.optional(work.child(root, "openspec", "changes", name, file))
    uses = references(docs)
    for path, data in snapshot.items():
        slug = Path(path).stem
        if not path.endswith(".md") or not slug.startswith("alg-"):
            continue
        rule = bool(re.search(r"rules-|тариф|лимит|приоритет|отказ|регулятор|размер страницы", data.decode(), re.I))
        choice = decisions.get(slug)
        report["algorithms"][slug] = dict(used_by=uses.get(slug, []), possible_business_rule=rule,
                                          basis=fields(data).get("basis"))
        if choice and choice.get("basis") in ("business", "external"):
            edits[path] = _header(data, basis=choice["basis"], basis_ref=choice.get("basis_ref", ""))
        elif choice:
            work.ensure(choice == {"mechanical": True} and not fields(data).get("basis"),
                        f"{slug}: invalid owner decision")
            report["debt"].append(f"{slug}: mechanics retained pending relocation of consumers")
    errors, debt = check_algorithms(snapshot | edits, snapshot)
    report["blockers"].extend(errors)
    report["debt"].extend(debt)


def _repaired_cell(before, after, earlier, current):
    # For a list, leave every working address and all text between paths intact.
    old, new = TRACE_PATH.findall(before), TRACE_PATH.findall(after)
    if len(old) > 1:
        return (len(old) == len(new) == len(set(new)) and TRACE_PATH.split(before) == TRACE_PATH.split(after)
                and all(a == b or a in earlier["missing_files"] for a, b in zip(old, new)))
    link = re.fullmatch(r"\[[^\]]+\]\(([^)]+)\)", after.strip())
    replacement = link[1] if link else after.strip().strip("`")
    return replacement in current["files"]


def _trace_repairs(root, snapshot, decisions, report, name, before, after):
    """Only replace unresolved test cells. Re-run the same check on the release baseline."""
    previous = dict(blockers=[], debt=[])
    traces = _trace_data(name, before, previous)
    if not traces:
        return []
    _check_traces(root, snapshot, decisions, previous, traces)
    old = before.decode("utf-8-sig").splitlines()
    new = after.decode("utf-8-sig").splitlines()
    if len(old) != len(new):
        return []
    repairs = []
    for number, (a, b) in enumerate(zip(old, new), 1):
        if a == b:
            continue
        address = f"{name}:{number}"
        earlier = previous["test_links"].get(address, {})
        current = report.get("test_links", {}).get(address, {})
        if (not earlier.get("repair_columns") or not current.get("found") or current.get("repair_columns")
                or any(earlier[key] != current[key] for key in ("cases", "facets"))):
            return []
        left, right = (line.strip().strip("|").split("|") for line in (a, b))
        if len(left) != len(right):
            return []
        changed = [i for i in range(len(left)) if left[i] != right[i]]
        if not changed or any(i not in earlier["repair_columns"] or
                              not _repaired_cell(left[i], right[i], earlier, current) for i in changed):
            return []
        repairs.append(f"{address}: {a.strip()} -> {b.strip()}")
    return repairs


def _operation_id_repairs(name, baseline, snapshot):
    """Allow only the addition of IDs at the exact published operation locations."""
    locations = set()
    for path, meta, machine in _api_companions(baseline):
        if machine not in baseline:
            continue
        # A supplied replacement for an imported machine also changes its
        # digest. This allows just that field, never an edited source or origin.
        if path == name and meta.get("contract_origin") == "imported" and machine in snapshot:
            original = work.digest(baseline[machine])
            updated = work.digest(snapshot[machine])
            if ((meta.get("contract_source") or {}).get("sha256") == original and original != updated
                    and fields(snapshot[name]).get("contract_source", {}).get("sha256") == updated
                    and baseline[name].replace(original.encode(), updated.encode(), 1) == snapshot[name]):
                return [f"{machine}: contract_source.sha256 {original} -> {updated}"]
            return []
        registry = read_codes(baseline[path].decode("utf-8-sig"), baseline[machine], path=machine, snapshot=baseline)
        for location in registry.missing_ids:
            source, pointer = machine, location
            if not location.startswith("/"):
                relative, _, pointer = location.partition("#")
                source = posixpath.normpath(posixpath.join(posixpath.dirname(machine), unquote(relative)))
            if source == name:
                locations.add(pointer)
    if not locations:
        return []
    try:
        # Retain scalar types so adding an ID cannot silently change the type
        # of an unrelated limit or default elsewhere in the machine file.
        old, new = (mapping(tree[name].decode("utf-8-sig"), typed_contract=True) for tree in (baseline, snapshot))
        repairs = []
        for pointer in sorted(locations):
            a, b = old, new
            for part in pointer.strip("/").split("/"):
                key = part.replace("~1", "/").replace("~0", "~")
                a, b = a[key], b[key]
            if not isinstance(a, dict) or not isinstance(b, dict):
                return []
            value = b.get("operationId")
            if not str(a.get("operationId") or "").strip() and isinstance(value, str) and value.strip():
                a["operationId"] = value
                repairs.append(f"{name}#{pointer}: operationId {value}")
        return repairs if json.dumps(old, sort_keys=True) == json.dumps(new, sort_keys=True) else []
    except (ValueError, KeyError, TypeError, RecursionError):
        return []


def _preparation(root, snapshot, decisions, report):
    data = RELEASE.registry(root)
    if not data or data.get("extension") != 5 or RELEASE.baseline_intact(root, data):
        return
    base = data["base_commit"]
    head = work.git_output(root, "rev-parse", "HEAD").decode().strip()
    if RELEASE.git(root, "merge-base", "--is-ancestor", base, head, allow_failure=True).returncode:
        report["blockers"].append("Restore the release baseline before migration")
        return
    diff = work.git_output(root, "diff", "--relative", "--no-renames", "--name-only", "-z",
                           base, head, "--", "openspec/specs")
    prepared, changed = {}, {}
    for raw in diff.split(b"\0")[:-1]:
        path = os.fsdecode(raw)
        name = path.removeprefix("openspec/specs/")
        old = RELEASE.git(root, "cat-file", "--filters", f"{base}:./{path}", allow_failure=True)
        if old.returncode or (name not in snapshot and name not in report["remove"]):
            report["blockers"].append(f"Unexpected preparation change: {path}")
            continue
        changed[name] = old.stdout
    baseline = snapshot | changed
    for name, old in changed.items():
        path = "openspec/specs/" + name
        if name in report["remove"]:
            after = work.git_output(root, "cat-file", "--filters", f"{head}:./{path}")
            links = _trace_repairs(root, snapshot, decisions, report, name, old, after)
        else:
            after = snapshot[name]
            warnings = []
            links = list(_references(name, old, report["remove"], warnings=warnings))
            if warnings and _git_link_repair(old, after):
                links.extend(warnings)
            if not links:
                links = _operation_id_repairs(name, baseline, snapshot)
        if not links:
            report["blockers"].append(f"Unrelated preparation change: {path}")
        else:
            prepared[name] = dict(before=work.digest(old), after=work.digest(after), links=links)
    report["preparation"] = dict(base=base, head=head, files=prepared)


def preview(root, command, decisions):
    specs = work.project_directory(root, "specs")
    snapshot = spec_slice(specs, review=True)
    report = dict(command=command, blockers=[], debt=[], remove={}, algorithms={}, contracts={})
    edits = {}
    if command == "drop-codemap":
        _map(root, specs, snapshot, decisions, report, edits)
        _preparation(root, snapshot, decisions, report)
        _contracts(snapshot, decisions.get("contracts", {}), report, edits)
    else:
        _algorithms(root, snapshot, decisions.get("algorithms", {}), report, edits)
    edits = {p: v for p, v in edits.items() if v is None or snapshot.get(p) != v}
    report["write"] = {p: work.digest(v) for p, v in edits.items() if v is not None}
    report["fingerprint"] = work.key(report, decisions, {p: work.digest(v) for p, v in snapshot.items()})
    return report, edits


def _replace(path, raw, *, mode=None):
    if raw is None:
        path.unlink()
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(raw)
    try:
        if mode is None and path.exists():
            mode = stat.S_IMODE(path.stat().st_mode)
        if mode is not None:
            os.chmod(tmp.name, mode)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def _finish(root, data, intent, pending):
    report = pending["report"]
    command, approval = report["command"], report["fingerprint"]
    parent, subject = work.git_output(root, "log", "-1", "--format=%P%n%s").decode().splitlines()
    work.ensure(parent == pending["head"] and subject == f"MasterSpec 5: {command} {approval}",
                "Restore the approved migration commit before resuming")
    RELEASE.require_clean(root, "openspec/specs")
    changed = work.git_output(root, "diff", "--relative", "--name-only", "-z", parent, "HEAD",
                              "--", "openspec/specs")
    work.ensure({os.fsdecode(p) for p in changed.split(b"\0") if p} ==
                {"openspec/specs/" + p for p in pending["after"]}, "Unexpected migration paths")
    specs = work.project_directory(root, "specs")
    for name, expected in pending["after"].items():
        path = work.child(specs, *Path(name).parts)
        work.ensure((work.file_hash(path) if path.exists() else None) == expected,
                    f"Unexpected migration result: {name}")
    data.setdefault("archive_base", data["base_commit"])
    data["base_commit"] = work.git_output(root, "rev-parse", "HEAD").decode().strip()
    data.setdefault("upgrades", {})[command] = approval
    work.write_json(work.child(root, "openspec", ".mspx-release.json"), data)
    intent.unlink()
    return dict(report, result="applied", base_commit=data["base_commit"])


def _rollback(root, pending):
    # Restore only our own writes, and only while HEAD still names the old tree.
    specs = work.project_directory(root, "specs")
    restores = {}
    for name, expected in pending["after"].items():
        path = work.child(specs, *Path(name).parts)
        actual = work.file_hash(path) if path.exists() else None
        if actual == pending["before"][name]:
            continue
        work.ensure(actual == expected, f"Preserve and reconcile concurrent edit: {name}")
        blob = f"HEAD:./openspec/specs/{name}"
        raw = work.git_output(root, "cat-file", "--filters", blob)
        if work.digest(raw) != pending["before"][name]:
            raw = work.git_output(root, "cat-file", "blob", blob)
        work.ensure(work.digest(raw) == pending["before"][name], f"Restore original bytes: {name}")
        restores[path] = raw
    for path, raw in restores.items():
        _replace(path, raw, mode=pending.get("modes", {}).get(path.relative_to(specs).as_posix()))


def migrate(root, command, decisions, approval=None):
    data = RELEASE.registry(root)
    if approval is not None:
        directory = Path(os.fsdecode(work.git_output(root, "rev-parse", "--absolute-git-dir")).strip())
        intent = work.child(directory, "mspx-upgrade-pending.json")
        applied = data and data.get("upgrades", {}).get(command) == approval
        if intent.exists():
            pending = json.loads(intent.read_bytes())
            work.ensure(pending["request"] == work.key(str(root), command, decisions, approval)
                        and data and RELEASE.branch_name(root) == data["branch"],
                        "Resume the interrupted migration on its branch with the same decisions and fingerprint")
            if not applied:
                work.ensure(pending["registry"] == data, "Restore the previous release registry")
                if work.git_output(root, "rev-parse", "HEAD").decode().strip() != pending["head"]:
                    return _finish(root, data, intent, pending)
                _rollback(root, pending)
            intent.unlink()
        if applied:
            return dict(command=command, fingerprint=approval, result="already-applied")
    report, edits = preview(root, command, decisions)
    if approval is None:
        return report
    work.ensure(approval == report["fingerprint"], "Stale migration plan. Preview again.")
    work.ensure(not report["blockers"], "\n".join(report["blockers"]))
    work.ensure(data and data.get("extension") == 5 and RELEASE.branch_name(root) == data["branch"]
                and not data.get("plan") and not RELEASE.changes(root),
                "Apply on the newly opened release branch before creating any packages")
    RELEASE.check_rollover(root, data)
    RELEASE.require_clean(root, "openspec")
    work.ensure(RELEASE.baseline_intact(root, data) or (command == "drop-codemap" and
                report.get("preparation", {}).get("head") == work.git_output(root, "rev-parse", "HEAD").decode().strip()),
                "Restore the release baseline")
    if not edits:
        return dict(report, result="unchanged")
    specs = work.project_directory(root, "specs")
    paths = {p: work.child(specs, *Path(p).parts) for p in edits}
    RELEASE.require_tracked(root, *("openspec/specs/" + p for p in paths))
    original = {p: path.read_bytes() for p, path in paths.items()}
    work.ensure(preview(root, command, decisions)[0] == report, "Migration inputs changed")
    pending = dict(request=work.key(str(root), command, decisions, approval), registry=data,
                   head=work.git_output(root, "rev-parse", "HEAD").decode().strip(), report=report,
                   modes={p: stat.S_IMODE(path.stat().st_mode) for p, path in paths.items()},
                   before={p: work.digest(raw) for p, raw in original.items()},
                   after={p: work.digest(raw) if raw is not None else None for p, raw in edits.items()})
    work.write_json(intent, pending)
    written = []
    try:
        for name, path in paths.items():
            work.ensure(path.stat().st_nlink == 1 and path.read_bytes() == original[name], f"Changed file: {name}")
            _replace(path, edits[name])
            written.append(name)
        # Commit only the approved paths. This leaves unrelated staged work alone.
        RELEASE.git(root, "--literal-pathspecs", "commit", "-qm", f"MasterSpec 5: {command} {approval}",
                    "--only", "--", *("openspec/specs/" + p for p in paths))
    except BaseException:
        if work.git_output(root, "rev-parse", "HEAD").decode().strip() != pending["head"]:
            raise
        for name in reversed(written):
            if (paths[name].read_bytes() if paths[name].exists() else None) == edits[name]:
                _replace(paths[name], original[name], mode=pending["modes"][name])
        intent.unlink()
        raise
    if command == "drop-codemap":
        directory = work.child(specs, OLD)
        if directory.is_dir():
            for subdir in sorted(directory.rglob("*"), reverse=True):
                if subdir.is_dir() and not any(subdir.iterdir()):
                    subdir.rmdir()
            if not any(directory.iterdir()):
                directory.rmdir()
    return _finish(root, data, intent, pending)


def require_migrated(root):
    specs = work.project_directory(root, "specs")
    index = work.optional(work.child(specs, INDEX))
    tracked = work.git_output(root, "ls-tree", "-z", "HEAD", "--", "openspec/specs/" + OLD)
    work.ensure(not tracked and _index_without_map(index) == index,
                "Legacy 03-codemap or index §5 remains. Complete drop-codemap before the first feature.")


def stamp(root):
    data = RELEASE.registry(root)
    order = ((data or {}).get("plan") or {}).get("order")
    work.ensure(order and RELEASE.branch_name(root) == data["branch"] and set(order) == set(RELEASE.changes(root)),
                "Stamp only a complete release plan on its owning branch")
    RELEASE.require_clean(root, "openspec/specs")
    require_migrated(root)
    passports = {}
    for name in order:
        flow = work.Workflow(root, name)
        work.ensure(flow.status()["next"] == "release-complete" and flow.state["certify"].get("formula") == 5,
                    f"Complete full certification for {name} before the 4.0 stamp")
        work.drift.check(flow)
        work.release_scope.reconcile(flow, work.release_scope.assessment(flow))
        passports.update(flow.passports)
    work.ensure(passports, "Missing system passport")
    originals = {}
    try:
        for path, (semantic, _) in passports.items():
            file = work.child(flow.specs, *Path(path).parts)
            original = file.read_bytes()
            updated = _header(original, meta_model_version="4.0", updated=date.today().isoformat())
            work.ensure(work.passport_stamp(updated) == (semantic, True), f"Invalid certificate header: {path}")
            if original != updated:
                originals[file] = original
                _replace(file, updated)
        for name in order:
            work.ensure(work.Workflow(root, name).status()["next"] == "release-complete",
                        f"Stamp invalidated {name}")
    except BaseException:
        for file, original in originals.items():
            _replace(file, original)
        raise
    return dict(meta_model_version="4.0", passports=sorted(passports), certified=order)
