"""Index committed MasterSpec markers and check new tests against published steps."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tokenize

from norm_coverage import check_step
from release_flow import git, kernel, require


def _head(root):
    head = git(root, "rev-parse", "--verify", "--quiet", "HEAD", allow_failure=True)
    if not head.returncode:
        return head.stdout.decode().strip()
    # A newly registered external repository can still be on its unborn branch.
    algorithm = git(root, "rev-parse", "--show-object-format").stdout.decode().strip()
    return hashlib.new(algorithm, b"tree 0\0").hexdigest()


def capture_bases(project, code_roots, release_base, previous=None):
    """Anchor a monorepo and its selected gitlinks at the release fork, other roots at onboarding."""
    local = kernel().repo_root(project)
    bases = {}
    for name in code_roots:
        root = (project / name).resolve()
        if root == local:
            bases[name] = release_base
            continue
        if root.is_relative_to(local):
            entry = git(local, "--literal-pathspecs", "ls-tree", "-z", release_base, "--",
                        root.relative_to(local).as_posix()).stdout
            if entry.startswith(b"160000 "):
                bases[name] = entry.split(b"\t", 1)[0].split()[2].decode()
                continue
        bases[name] = (previous or {}).get(name) or _head(root)
    return bases


# Ignore braces and fake test declarations in comments, raw/interpreted strings and rune literals.
GO_LITERAL = re.compile(r"""//[^\n]*|/\*[\s\S]*?\*/|`[^`]*`|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'""")
GO_FUNC = re.compile(r"\bfunc\s+(?:\(([^()]+)\)\s*)?(Test\w*)\s*\(([^()]*)\)\s*\{")
BRACE = re.compile("[{}]")
MARKER = re.compile(r"\s*//\s*mspx:(tc|unit-only)\b(.*)")
OTHER = ("*.kt", "*.kts", "*.java", "*.py", "*.js", "*.ts", "*.tsx", "*.cs", "*.rs", "*.scala",
         "*.jsx", "*.mjs", "*.cjs", "*.rb", "*.php", "*.swift", "*.cpp", "*.cc", "*.c", "*.sh", "*.ps1")
COMMENT = re.compile(r"\s*(?://|#)\s*mspx:tc\b(.*)")


def _go_tests(source):
    """Compare each test function or suite method, including its subtests."""
    source = source.replace("\r\n", "\n")
    masked = GO_LITERAL.sub(lambda m: " " * len(m[0]), source)
    tests = {}
    for fn in GO_FUNC.finditer(masked):
        receiver, name, args = fn.groups()
        if name[4:5].islower() or (name == "TestMain" and re.search(r"\bM\b", args)):
            continue
        if receiver and receiver.strip():
            # Two suites can implement the same test name in one file.
            name = receiver.split()[-1].lstrip("*") + "." + name
        depth = 1
        for token in BRACE.finditer(masked, fn.end()):
            depth += 1 if token[0] == "{" else -1
            if depth == 0:
                break
        else:
            raise ValueError(f"{name}: unterminated Go test body")
        markers = []
        line = source.rfind("\n", 0, fn.start())
        while line >= 0:
            start = source.rfind("\n", 0, line)
            comment = source[start + 1:line].strip()
            if not comment.startswith("//"):
                break
            if match := MARKER.fullmatch(comment):
                markers.append((match[1], match[2].strip()))
            line = start
        tests[name] = (source[fn.start():token.end()], markers)
    return tests


def _classify(location, markers, errors, links):
    if not markers:
        errors.append(f"{location}: missing // mspx:tc <tc-slug>#<step-id> or // mspx:unit-only <reason>")
    for kind, value in markers:
        if kind == "tc":
            links.append((location, value))
        elif len(markers) != 1 or len(re.findall(r"[^\W\d_]+", value)) < 2 or re.search(
                r"(?i)\b(todo|tbd|fixme|n/a|unit[ -]only)\b", value):
            errors.append(f"{location}: mspx:unit-only requires a specific reason and cannot accompany a TC")


# Scan committed text without loading test modules or requiring a JS runtime.
_JS_TOKEN = re.compile(
    r"""//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)|"(?:\\[\s\S]|[^"\\\n])*"|'(?:\\[\s\S]|[^'\\\n])*'|[\w$]+|\+\+|--|\S"""
)
_JS_TEMPLATE = re.compile(r"\\[\s\S]|\$\{|`")
_JS_REGEX = re.compile(r"/(?:\\[^\n]|\[(?:\\[^\n]|[^\]\\\n])*\]|[^/\\[\n])+/[A-Za-z]*")
_JS_EXPRESSION = frozenset("return throw case yield await void typeof delete new else do in of instanceof default".split())


def _js_markers(source):
    """Read standalone // comments in JS code, including template expressions."""
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    expressions = []  # Open braces inside each nested template interpolation.
    template = False
    expression_start = True
    control = False
    parens = []
    pos = last = 0
    line = 1
    while match := (_JS_TEMPLATE if template else _JS_TOKEN).search(source, pos):
        token = match[0]
        pos = match.end()
        if template:
            if token == "`":
                template = expression_start = False
            elif token == "${":
                expressions.append(0)
                template = False
                expression_start = True
            continue
        if token.startswith("//"):
            start = match.start()
            marker = MARKER.fullmatch(token)
            if marker and marker[1] == "tc" and not source[source.rfind("\n", 0, start) + 1:start].strip():
                line += source.count("\n", last, start)
                last = start
                yield line, marker[2].strip()
            continue
        if token.startswith("/*"):
            continue
        if token == "`":
            control = False
            template = True
            continue
        # A slash following an operand divides. At the start of an expression
        # consume the whole regex, including escape sequences and character sets.
        if token == "/" and expression_start and (regex := _JS_REGEX.match(source, match.start())):
            pos = regex.end()
            expression_start = False
            continue
        if expressions:
            if token == "{":
                expressions[-1] += 1
            elif token == "}":
                if expressions[-1]:
                    expressions[-1] -= 1
                else:
                    expressions.pop()
                    template = True
        expression_start = token in _JS_EXPRESSION or token in "([{=:;,!?&|+-*/%~^<>"
        # After if (condition) a regex can start the next statement. After
        # a call or parenthesized expression the same slash is division.
        if token == "(":
            parens.append(control)
        elif token == ")" and parens:
            expression_start = parens.pop()
        control = token in ("if", "while", "for", "with")


def _markers(path, source):
    if path.name.endswith("_test.go"):
        for test, (_, markers) in _go_tests(source).items():
            for kind, step in markers:
                if kind == "tc":
                    yield f"{path.as_posix()}::{test}", step
        return
    if path.suffix == ".py":
        # A marker in an example string or docstring is not a test link.
        try:
            for token in tokenize.generate_tokens(io.StringIO(source).readline):
                if token.type == tokenize.COMMENT and (match := COMMENT.fullmatch(token.line.rstrip())):
                    yield f"{path.as_posix()}:{token.start[0]}", match[1].strip()
        except (tokenize.TokenError, IndentationError) as exc:
            raise ValueError(f"{path}: cannot parse test links: {exc}") from exc
        return
    if path.suffix in {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}:
        for number, step in _js_markers(source):
            yield f"{path.as_posix()}:{number}", step
        return
    for number, line in enumerate(source.splitlines(), 1):
        if match := COMMENT.fullmatch(line):
            yield f"{path.as_posix()}:{number}", match[1].strip()


def _blobs(root, candidates):
    """Read matching committed blobs in batches, without checking them out or applying filters."""
    for start in range(0, len(candidates), 64):
        batch = candidates[start:start + 64]
        data = subprocess.run(["git", "-C", str(root), "cat-file", "--batch"],
                              input=b"".join(oid + b"\n" for _, oid in batch), capture_output=True)
        require(not data.returncode, os.fsdecode(data.stderr))
        stream = io.BytesIO(data.stdout)
        for path, oid in batch:
            header = stream.readline().split()
            require(len(header) == 3 and header[:2] == [oid, b"blob"], f"{path}: missing Git blob")
            source = stream.read(int(header[2]))
            require(stream.read(1) == b"\n", f"{path}: truncated Git blob")
            try:
                encoding = (tokenize.detect_encoding(io.BytesIO(source).readline)[0]
                            if path.suffix == ".py" else "utf-8-sig")
                yield path, source.decode(encoding)
            except (SyntaxError, UnicodeError, LookupError) as exc:
                raise ValueError(f"{path}: cannot decode test source: {exc}") from exc


def inventory(project, code_roots, *, warnings=None):
    """All explicit links at HEAD, including unchanged tests and materialized pinned submodules."""
    workflow = kernel()
    warnings = [] if warnings is None else warnings
    selected = {name: (project / name).resolve() for name in code_roots}
    links = set()

    def scan(root, prefix, tip, exclusions):
        workflow.git_root(root)
        # Restrict the search to source files. In particular, never scan openspec or .work.
        grep = git(root, "grep", "-l", "-z", "--no-textconv", "-I", "-F", "-e", "mspx:tc",
                   tip, "--", "*_test.go", *OTHER, *exclusions, allow_failure=True)
        require(grep.returncode in (0, 1), os.fsdecode(grep.stderr))
        marked = {os.fsdecode(name.partition(b":")[2]) for name in grep.stdout.split(b"\0") if name}
        candidates = []
        for row in git(root, "ls-tree", "-r", "-z", tip).stdout.split(b"\0")[:-1]:
            header, raw = row.split(b"\t", 1)
            mode, _, oid = header.split()
            name = os.fsdecode(raw)
            if mode == b"160000":
                nested = root / name
                if nested in selected.values() or any(nested.is_relative_to(project / folder)
                                                       for folder in ("openspec", ".work")):
                    continue
                nested = workflow.child(root, *Path(name).parts)
                if not (nested / ".git").exists():
                    warnings.append(f"{nested}: checkout unavailable, test markers not inspected")
                    continue
                scan(nested, prefix / name, oid.decode(), [])
            elif mode.startswith(b"100") and name in marked:
                candidates.append((prefix / name, oid))
        for path, source in _blobs(root, candidates):
            links.update(_markers(path, source))

    for name, root in selected.items():
        scan(root, Path(name), _head(root), workflow.code_pathspec(root, project)[1:])
    result = {}
    for location, step in sorted(links):
        result.setdefault(step, []).append(location)
    return result


def _changes(root, prefix, base, tip, exclusions, selected, warnings, errors, links):
    workflow = kernel()
    args = ("--find-renames", "--ignore-submodules=none", "--no-ext-diff", "--no-textconv")
    raw = git(root, "diff", "--raw", "--no-abbrev", "-z", *args, base, tip, "--", ".", *exclusions).stdout
    entries = iter(raw.split(b"\0")[:-1])
    for header in entries:
        old_mode, mode, old, new, status = header.decode().lstrip(":").split()
        before = os.fsdecode(next(entries))
        name = os.fsdecode(next(entries)) if status.startswith("R") else before
        if mode == "160000":
            child = workflow.child(root, *Path(name).parts)
            if child in selected:
                continue
            if old_mode != "160000" or not (child / ".git").exists():
                warnings.append(f"{child}: changed gitlink without baseline or checkout, tests not checked")
                continue
            workflow.git_root(child)
            _changes(child, prefix / name, old, new, [], selected, warnings, errors, links)
        elif mode.startswith("100") and name.endswith("_test.go"):
            previous = {}
            if old_mode.startswith("100") and before.endswith("_test.go"):
                previous = _go_tests(git(root, "cat-file", "blob", old).stdout.decode("utf-8-sig"))
            current = _go_tests(git(root, "cat-file", "blob", new).stdout.decode("utf-8-sig"))
            for test, definition in current.items():
                if definition != previous.get(test):
                    _classify(f"{(prefix / name).as_posix()}::{test}", definition[1], errors, links)

    # Distinguish new broken links (blockers) from old debt in the full inventory.
    diff = git(root, "-c", "core.quotePath=false", "diff", "--no-color", "--no-prefix", "-U0",
               *args, base, tip, "--", *OTHER, *exclusions).stdout
    location, number = str(prefix), 0
    for line in diff.decode("utf-8", errors="replace").splitlines():
        if line.startswith("+++ "):
            location = (prefix / line[4:].rstrip("\t")).as_posix()
        elif hunk := re.match(r"@@ -[\d,]+ \+(\d+)", line):
            number = int(hunk[1])
        elif line.startswith(("+", " ")):
            if marker := COMMENT.fullmatch(line[1:]):
                links.append((f"{location}:{number}", marker[1].strip()))
            number += 1


def check(project, code_roots, bases, *, warnings=None, tests_by_step=None):
    """Return blockers for verify PASS. A warning identifies uninspected, unselected dependencies."""
    workflow = kernel()
    warnings = [] if warnings is None else warnings
    require(isinstance(bases, dict) and set(code_roots) == set(bases), "Missing test bases for code roots")
    selected = {name: (project / name).resolve() for name in code_roots}
    errors, links = [], []
    for name, root in selected.items():
        workflow.git_root(root)
        base = bases[name]
        require(isinstance(base, str) and re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", base),
                f"Invalid test base for {name}")
        exclusions = workflow.code_pathspec(root, project)[1:]
        # A later commit of identical working bytes need not invalidate the verify fingerprint.
        dirty = git(root, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all",
                    "--", "*_test.go", *OTHER, *exclusions).stdout
        for row in dirty.split(b"\0")[:-1]:
            path = workflow.child(root, *Path(os.fsdecode(row[3:])).parts)
            if path.name.endswith("_test.go") or (path.is_file() and b"mspx:tc" in path.read_bytes()):
                errors.append(f"{path}: commit test changes before checking test links")
        # Unselected child revisions enter the workflow fingerprint from the index. A staged
        # gitlink must not be certified using a test diff against the previous committed pin.
        staged = git(root, "diff", "--cached", "--raw", "-z", "--no-renames", "--ignore-submodules=none",
                     "--", ".", *exclusions).stdout
        entries = iter(staged.split(b"\0")[:-1])
        for header in entries:
            path = root / os.fsdecode(next(entries))
            if header.split()[1] == b"160000" and path not in selected.values():
                errors.append(f"{path}: commit the submodule pin before checking test links")
        _changes(root, Path(name), base, _head(root), exclusions, selected.values(), warnings, errors, links)
    markers = inventory(project, code_roots, warnings=warnings)
    if markers:
        specs = workflow.child(project, "openspec", "specs")
        after = {p.relative_to(specs).as_posix(): p.read_bytes()
                 for layer in ("01-requirements", "02-specifications")
                 for p in workflow.files(workflow.child(specs, layer, "08-test-cases"))
                 if p.suffix == ".md"}
        changed = set(links)
        for link, locations in markers.items():
            issues = check_step(after, link)
            for location in locations:
                target = errors if (location, link) in changed else warnings
                target.extend(f"{location}: {issue}" for issue in issues)
            if not issues and tests_by_step is not None:
                tests_by_step[link] = locations
    return errors


def main(argv=None):
    workflow = kernel()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("change")
    args = parser.parse_args(argv)
    warnings, tests_by_step = [], {}
    try:
        flow = workflow.Workflow(args.root, args.change)
        flow.load()
        require(flow.schema == workflow.SCHEMA, "Expected a MasterSpec 4 project")
        errors = check(flow.root, flow.code_roots, flow.test_bases, warnings=warnings, tests_by_step=tests_by_step)
    except (OSError, ValueError) as exc:
        errors = [str(exc)]
    print(json.dumps({"errors": errors, "warnings": warnings, "tests_by_step": tests_by_step}, ensure_ascii=False))
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
