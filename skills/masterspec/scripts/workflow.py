"""Project-local state and revision gates for the MasterSpec 5 GigaCode skills."""

from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import uuid

import yaml


ROUTES = ("spec-only", "implementation")
TRAIL_VERDICTS = {
    "test-plan": ("pass",), "review": ("pass", "fail"), "approve": ("pass",),
    "design": ("pass",), "tasks": ("pass",), "feature-pr": ("pass",),
    "red-tests": ("pass",), "green-tests": ("pass",), "sync": ("pass",),
    "verify": ("pass", "fail", "na"), "certify": ("pass", "partial"),
}
TRAIL_ERROR = "Invalid workflow trail"
PR_STEPS = ("feature-pr", "red-tests", "apply", "green-tests", "wait-merge")
REPORT = {"test-plan": "test-plan.md", "review": "verify-report.md", "verify": "implementation-verification.md",
          "sync": "apply-report.md", "certify": "certification-report.md", "design": "design.md", "tasks": "tasks.md"}
SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
from change_projection import SCOPE as scope, checked_review_plan, declared_review_sidecar, review_files_match
from norm_coverage import NORM_PREFIXES, norm_content, step_dependencies
from route_run import inspect_route
import change_summary
import change_test_plan
import red_tests
import spec_compatibility as compatibility
import test_links
import drift
import release_scope

SCHEMA = scope.PROJECT_SCHEMA
PLAN_FORMAT = 4
COVERAGE = "покрытие есть"
COVERAGE_NOTE = "Качество проверок оценивает рецензент, выполнение не отслеживается."
ROUTED = (3, PLAN_FORMAT)
project_directory = scope.project_directory

# Resolve the module from this installed extension even when invoked via importlib.
release_spec = spec_from_file_location("mspx_release", SCRIPTS / "release_flow.py")
release = module_from_spec(release_spec)
release_spec.loader.exec_module(release)
CHANGE_STATUS = re.compile(r"(?m)^>[ \t]*\*\*Статус\*\*:[^\n]*$".encode())
CHANGE_BLOCKERS = re.compile(r"(?m)^>[ \t]*\*\*Блокеры\*\*:[ \t]*([^\r\n]*)(?:\r?\n|$)".encode())


class Blocked(ValueError):
    pass


def ensure(value, message):
    if not value:
        raise Blocked(message)


def trail_time(at):
    # Accept the kernel's UTC precision without silently truncating distinct events.
    ensure(isinstance(at, str), TRAIL_ERROR)
    match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,6}))?(?:Z|\+00:00)", at)
    ensure(match, TRAIL_ERROR)
    try:
        fraction = (match[2] or "").ljust(6, "0")
        return datetime.fromisoformat(f"{match[1]}.{fraction}+00:00")
    except ValueError:
        raise Blocked(TRAIL_ERROR) from None


def digest(data):
    return hashlib.sha256(data).hexdigest()


def norm_revision(data, *, from_draft=False):
    return digest(norm_content(data, from_draft=from_draft)[0])


def key(*parts):
    return digest(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode())


def bound_report_body(document, event, expected):
    """Read the report's own revision from its leading YAML header."""
    text = document.decode("utf-8-sig")
    header = re.match(r"\A---\r?\n(.*?)^---(?:\r?\n|\Z)", text, re.S | re.M)
    metadata = yaml.compose(header[1], Loader=yaml.SafeLoader) if header else None
    filename = REPORT[event]
    ensure(isinstance(metadata, yaml.MappingNode),
           f"{filename} needs YAML frontmatter with checked_input from begin {event}")
    required = {"checked_input": expected}
    if event == "review":
        required["scope"] = "change"
    for field, value in required.items():
        matches = [(k, v) for k, v in metadata.value if k.value == field]
        ensure(len(matches) == 1, f"{filename} requires exactly one top-level {field}")
        name, node = matches[0]
        ensure(isinstance(node, yaml.ScalarNode) and node.tag == "tag:yaml.org,2002:str"
               and node.start_mark.index > name.end_mark.index and node.value == value,
               f"{filename}: expected {field}: {value} for this {event}; rerun the checks on these inputs")
    return text[header.end():]


def plain(path):
    """Reject redirected inputs, including directory junctions on Windows."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return path
    ensure(not stat.S_ISLNK(info.st_mode) and
           not (getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)),
           f"Redirected path: {path}")
    ensure(stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode), f"Special file: {path}")
    return path


def child(base, *parts):
    path = base
    for part in parts:
        ensure(part not in ("", ".", "..") and Path(part).name == part, f"Invalid path segment: {part}")
        path = plain(path / part)
    return path


def files(path):
    plain(path)
    if not path.exists():
        return
    if path.is_dir():
        for item in sorted(path.iterdir()):
            yield from files(item)
    else:
        yield path


def file_hash(path):
    return digest(plain(path).read_bytes())


def index_sections():
    """Read the type/section assignments from the same registry used for reindex."""
    canonical = (SCRIPTS.parent / "references/index-canonical.md").read_text(encoding="utf-8")
    sections = {("glossary", None): "2"}
    for number, types in re.findall(r"^\| ([34]\.\d+|6) \| [^|]+ \| ([^|]+) \|$", canonical, re.M):
        api_scope = re.search(r"`scope: (internal|external)`", types)
        for kind in re.findall(r"`([a-z][a-z0-9-]*)`", types):
            sections[(kind, api_scope[1] if api_scope else None)] = number
    ensure(("function", None) in sections, "Cannot read artifact sections from index-canonical.md")
    return sections


def index_rows(document):
    """Only generated artifact rows count. Passport, gaps and prose can mention any path."""
    rows = {}
    chapter = section = None
    for line in scope.markdown_lines(document):
        if re.match(r"^#{1,2}\s", line):
            header = re.match(r"^##\s+([2346])\.(?:\s|$)", line)
            chapter = section = header[1] if header else None
        elif chapter and re.match(r"^###\s", line):
            header = re.match(rf"^###\s+({chapter}\.\d+)\.(?:\s|$)", line)
            section = header[1] if header else chapter
        row = re.fullmatch(r"\s*([+?-])\s+`([^`]+)`(?:\s+#.*)?\s*", line)
        if section and row:
            rows.setdefault(row[2], []).append((section, row[1]))
    return rows


def optional(path):
    plain(path)
    return path.read_bytes() if path.exists() else b""


def write_json(path, data):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     delete=False, prefix=".mspx-write-") as f:
        tmp = Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def exclusive(directory, name=".mspx.lock"):
    # Lock the persistent lockfile's first byte. OS releases locks on process exit.
    path = child(directory, name)
    ensure(not path.exists() or path.stat().st_nlink == 1, "Refusing multiply linked lock file")
    with path.open("a+b") as f:
        if os.name == "nt":
            import msvcrt
            if not path.stat().st_size:
                f.write(b"0")
                f.flush()
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def tasks_info(path):
    data = optional(path)
    try:
        return task_snapshot(data.decode("utf-8-sig"))
    except ValueError as exc:
        # A broken old task list must become stale, not disable status or
        # re-planning. Never fingerprint unreadable bytes as an empty plan.
        return key("invalid tasks.md", digest(data)), change_test_plan.TaskDocument([], [], set(), str(exc))


def task_snapshot(text):
    doc = change_test_plan.task_document(text)
    return key(doc.lines), doc


def published_task_hash(root, change, journal, current, matches):
    """Some receipts normalized checkboxes in code or kept literal marks below H3–H6.

    Recover that hash only from the committed sync baseline, only for the same
    normalized tasks and only when it exactly matches the existing receipt.
    Progress and TP links always come from the current parser.
    """
    receipt = journal.get("sync") or journal.get("sync_ticket")
    if not receipt or journal.get("review_format") != PLAN_FORMAT or matches(current):
        return current
    sha = receipt.get("baseline_sha", "")
    if not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", sha):
        return current
    try:
        path = (change / "tasks.md").relative_to(root).as_posix()
        text = git_output(root, "cat-file", "blob", f"{sha}:./{path}").decode("utf-8-sig")
        if task_snapshot(text)[0] == current:
            for raw in (False, True):
                old = change_test_plan.task_document(text, raw_subgroup_marks=raw, legacy_blocks=True)
                previous = key(old.lines)
                if matches(previous):
                    return previous
    except ValueError:
        pass  # An unavailable or malformed baseline cannot validate a different hash.
    return current


def git_output(root, *args):
    proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    ensure(proc.returncode == 0, proc.stderr.decode(errors="replace").strip() or "git failed")
    return proc.stdout


class MissingSyncBaseline(ValueError):
    """The commit needed to replay a published change is unavailable."""


def sync_baseline(root, receipt, path, prefix):
    sha = receipt["baseline_sha"]
    ensure(re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", sha), "Invalid sync baseline revision")
    spec = f"{sha}:{prefix}openspec/specs/{path}"
    expected = receipt["before"][path]
    try:
        data = git_output(root, "cat-file", "--filters", spec)
    except ValueError:
        # A missing path in an available commit is a different error. Drift
        # can replay this in a temporary Git repository using alternates.
        if release.git(root, "cat-file", "-e", sha + "^{commit}", allow_failure=True).returncode:
            raise MissingSyncBaseline(f"Missing sync baseline {sha}. Fetch full history (fetch-depth: 0)") from None
        raise
    if digest(data) == expected:
        return data
    # A different checkout may have normalized the original line endings.
    blob = git_output(root, "cat-file", "blob", spec)
    lf = blob.replace(b"\r\n", b"\n")
    for candidate in (blob, lf, lf.replace(b"\n", b"\r\n")):
        if digest(candidate) == expected:
            return candidate
    raise Blocked(f"Cannot reproduce sync baseline for {path}")


def repo_root(path):
    return Path(os.fsdecode(git_output(path, "rev-parse", "--show-toplevel")).strip()).resolve()


def git_root(root):
    ensure(root.is_dir(), f"Selected code root is missing; restore or initialize its Git checkout: {root}")
    ensure(repo_root(root) == root,
           f"Selected code root must be a Git working tree root; restore or initialize its checkout: {root}")


def dirty_specs(root):
    prefix = os.fsdecode(git_output(root, "rev-parse", "--show-prefix")).rstrip("\r\n") + "openspec/specs/"
    changed = git_output(root, "status", "--porcelain", "-z", "--untracked-files=all", "--no-renames",
                         "--", "openspec/specs")
    paths = {os.fsdecode(row[3:]).removeprefix(prefix) for row in changed.split(b"\0") if row}
    return {name for name in paths if not name.startswith(".work/")}


def passport_location(name):
    return bool(re.fullmatch(r"01-requirements/01-system/[^/]+\.md", name))


def passport_stamp(content, *, legacy=False):
    """Separate the two certificate metadata fields from the reviewed passport content."""
    header = re.match(rb"\A((?:\xef\xbb\xbf)?---\r?\n)(.*?)(^---(?:\r?\n|$))", content, re.M | re.S)
    if not header:
        return None, False
    body = header[2]
    try:
        fields = yaml.load(body, Loader=yaml.BaseLoader)
    except yaml.YAMLError:
        return None, False
    if not isinstance(fields, dict) or (not legacy and
                                        fields.get("type") not in ("passport-as", "as", "automated-system")):
        return None, False
    mask = rb"(?m)^(?:updated|meta_model_version):[^\r\n]*(?:\r?\n|$)"
    semantic = digest(content[:header.start(2)] + re.sub(mask, b"", body) + content[header.end(2):])
    valid = (len(re.findall(rb"(?m)^updated:", body)) == len(re.findall(rb"(?m)^meta_model_version:", body)) == 1
             and str(fields.get("meta_model_version")) in {"3.0", "4.0"} and
             re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(fields.get("updated"))) is not None)
    if valid:
        try:
            datetime.fromisoformat(str(fields["updated"]))
        except ValueError:
            valid = False
    return semantic, valid


def code_pathspec(root, project):
    exclusions = []
    if project.is_relative_to(root):
        prefix = project.relative_to(root)
        for folder in ("openspec", ".work"):
            exclusions.append(":(top,exclude,literal)" + (prefix / folder).as_posix())
    return [".", *exclusions]


def indexed_entry(record):
    header, raw = record.split(b"\t", 1)
    _, mode, oid, stage = header.split()
    name = os.fsdecode(raw)
    ensure(stage == b"0", f"Resolve the conflicted Git entry before verification: {name}")
    return name, mode, oid


def code_files(root, project, *, executables=None):
    """Map each code path to its gitlink commit or None for an ordinary file."""
    git_root(root)
    listing = git_output(root, "ls-files", "-z", "-t", "--stage", "--others", "--exclude-standard",
                         "--", *code_pathspec(root, project))
    entries = {}
    for record in listing.split(b"\0")[:-1]:
        if record.startswith(b"? "):
            entries[os.fsdecode(record[2:])] = None
            continue
        name, mode, oid = indexed_entry(record)
        if executables is not None and mode == b"100755":
            executables.add(name)
        entries[name] = oid.decode("ascii") if mode == b"160000" else None
    return entries


def indexed_gitlink(parent, name):
    listing = git_output(parent, "--literal-pathspecs", "ls-files", "-z", "--stage", "--", name)
    for record in listing.split(b"\0")[:-1]:
        header, raw = record.split(b"\t", 1)
        mode, oid, stage = header.split()
        if mode == b"160000" and os.fsdecode(raw) == name:
            ensure(stage == b"0", f"Resolve the conflicted submodule entry before verification: {name}")
            return oid.decode("ascii")
    return None


def enclosing_gitlink(root, project):
    # The Git root containing the factory records the workflow's own commits.
    # Its code fingerprint deliberately excludes those history-only changes.
    if project.is_relative_to(root):
        return None
    raw = git_output(root, "rev-parse", "--show-superproject-working-tree").rstrip(b"\r\n")
    if not raw:
        return None
    parent = Path(os.fsdecode(raw)).resolve()
    name = root.relative_to(parent).as_posix()
    return parent, name, indexed_gitlink(parent, name)


def source_hash(path, *, indexed_executable=False):
    # POSIX must catch a local chmod. Windows checkouts only retain +x in Git.
    content = file_hash(path)
    executable = path.stat().st_mode & stat.S_IXUSR if os.name == "posix" else indexed_executable
    return key(content, "+x") if executable else content


def code_revision(root, project, selected, *, historical=False, with_modes=False):
    executables = set()
    entries = code_files(root, project, executables=executables if with_modes and os.name != "posix" else None)
    result = []
    materialized = set()
    for name, oid in sorted(entries.items()):
        item = child(root, *Path(name).parts)
        if oid is not None:
            if not historical and item not in selected and item.exists():
                ensure(item.is_dir(), f"Expected a Git checkout or empty directory for submodule: {item}")
                if any(item.iterdir()):
                    # Git status can ignore arbitrary files below an uninitialized gitlink.
                    ensure((item / ".git").exists(), f"Nonempty submodule path has no Git checkout: {item}")
                    git_root(item)
                    materialized.add(name)
            result.append((name, "gitlink", oid))
        elif item.is_dir():
            ensure(item in selected, f"Include nested Git working tree with --code-root: {item}")
            result.append((name, "separate working tree"))
        elif not item.is_file():
            result.append((name, None))
        else:
            content = source_hash(item, indexed_executable=name in executables) if with_modes else file_hash(item)
            result.append((name, content))
    if materialized:
        # Check all populated unselected checkouts in one call, overriding local ignore settings.
        changed = git_output(root, "diff-files", "-z", "--name-only", "--ignore-submodules=none",
                             "--", *code_pathspec(root, project))
        drift = materialized.intersection(os.fsdecode(raw) for raw in changed.split(b"\0")[:-1])
        ensure(not drift, f"Submodule checkout differs from its pin in {root}: {', '.join(sorted(drift))}; "
               "restore the pinned checkout or select its working tree with --code-root during preparation")
    link = enclosing_gitlink(root, project)
    if link:
        head = git_output(root, "rev-parse", "--verify", "HEAD").decode("ascii").strip()
        return key(result, "gitlink", link[2], head)
    return key(result)


class Workflow:
    def __init__(self, root, name):
        self.root = root.resolve(strict=True)
        ensure(re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", name)
               and name not in {"archive", "con", "prn", "aux", "nul"}
               and not re.fullmatch(r"(?:com|lpt)[1-9]", name), "Invalid change name")
        self.name = name
        self.change = child(self.root, "openspec", "changes", name)
        self.specs = child(self.root, "openspec", "specs")
        self.meta = child(self.change, ".openspec.yaml")
        self.state_file = child(self.change, ".mspx-state.json")
        self.route = None  # Code roots can be inspected before loading a package.
        self.state = {}
        self.passports = {}

    def read_meta(self):
        data = yaml.safe_load(optional(self.meta).decode("utf-8-sig")) or {}
        ensure(isinstance(data, dict), "Invalid change metadata")
        return data

    def normalize_roots(self, values):
        roots = set()
        for value in values:
            path = (self.root / value).resolve()
            git_root(path)
            try:
                portable = os.path.relpath(path, self.root)
            except ValueError:  # Separate Windows drives.
                portable = str(path)
            roots.add(Path(portable).as_posix())
        return sorted(roots)

    def new(self, route, code_roots=None):
        release.require_current(release.registry(self.root))
        branch = release.context(self.root, self.name, {})
        ensure(branch["role"] == "feature",
               f"Switch to the feature branch for {self.name}, or create it from its release branch with "
               f"/mspx-release feature {self.name}. Then retry /mspx-new {self.name} with the original arguments")
        roots = self.normalize_roots(code_roots or [repo_root(self.root)])
        scope.require_project_schema(self.root)
        if self.change.exists():
            meta = self.read_meta()
            ensure(meta.get("schema") == SCHEMA and meta.get("mspx_route", "spec-only") == route,
                   "Existing change has different schema or route")
            result = self.status(preparation=True)
            ensure(not code_roots or roots == result.get("code_roots"), "Different code roots; use code-roots")
            return result
        project_directory(self.root, "specs").mkdir(exist_ok=True)
        project_directory(self.root, "changes").mkdir(exist_ok=True)
        self.change.mkdir()
        try:
            metadata = {"schema": SCHEMA, "mspx_route": route, "mspx_release": branch["release"],
                        "mspx_feature_branch": branch["feature_branch"], "mspx_review_format": PLAN_FORMAT}
            if roots:
                metadata["mspx_code_roots"] = roots
                metadata["mspx_test_bases"] = test_links.capture_bases(self.root, roots, branch["base_commit"])
            self.meta.write_text(yaml.safe_dump(metadata, sort_keys=False), encoding="utf-8")
        except BaseException:
            if not self.meta.exists():
                self.change.rmdir()
            raise
        return self.status()

    def load(self, *, preparing_plan=False):
        self.preparing_plan = preparing_plan
        ensure(self.change.is_dir(), f"Unknown change: {self.name}")
        meta = self.read_meta()
        self.schema = meta.get("schema")
        self.route = meta.get("mspx_route", "spec-only")
        if self.schema != SCHEMA:
            return
        ensure(self.route in ROUTES, "Unknown mspx_route in .openspec.yaml")
        if self.state_file.exists():
            self.state = json.loads(self.state_file.read_text(encoding="utf-8"))
            ensure(isinstance(self.state, dict) and self.state.get("version") == 1, "Invalid workflow state")
        else:
            # 4.1 created .openspec.yaml before it created a journal. Keep those
            # drafts on the same route as an existing format-3 review.
            version = meta.get("mspx_review_format", 3 if meta.get("mspx_test_bases") else PLAN_FORMAT)
            self.state = {"version": 1, "review_format": version}
        self.saved_trail = self.state.get("trail")
        if meta.get("mspx_release"):
            self.branch = release.context(self.root, self.name, meta, inspect_plan=not preparing_plan)
        else:
            self.branch = {
                "role": "unassigned", "release": None, "owner": None, "order": [], "plan_ready": False,
                "reason": "Legacy package has no release owner; finish with its original workflow or prepare a new feature package"}
        self.code_roots = self.state.get("code_roots", meta.get("mspx_code_roots", ["."]))
        ensure(isinstance(self.code_roots, list) and self.code_roots and
               all(isinstance(p, str) and p for p in self.code_roots), "Invalid code roots")
        self.test_bases = self.state.get("test_bases", meta.get("mspx_test_bases"))
        if self.state.get("review_format") in ROUTED and ("review" in self.state or "review_ticket" in self.state):
            ensure(self.test_bases is not None, "Missing test baselines for this review. Restore the workflow journal")
        if self.test_bases is not None:
            ensure(isinstance(self.test_bases, dict) and set(self.test_bases) == set(self.code_roots)
                   and all(isinstance(v, str) and re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", v)
                           for v in self.test_bases.values()), "Invalid code test baselines")

    def configure_roots(self, values):
        ensure(self.branch["role"] in ("feature", "release") and "sync_ticket" not in self.state and
               "sync" not in self.state, "Configure code roots during preparation")
        self.code_roots = self.normalize_roots(values)
        self.state["code_roots"] = self.code_roots
        self.test_bases = test_links.capture_bases(self.root, self.code_roots, self.branch["base_commit"],
                                                   previous=self.test_bases)
        self.state["test_bases"] = self.test_bases
        self.code = None

    def inputs(self, *, strict=True):
        change = child(self.change, "change.md")
        canonical = optional(change)
        self.draft_hashes = {"change.md": digest(canonical)}
        self.has_change = bool(canonical.strip())
        self.change_text = canonical.decode("utf-8-sig")
        header = re.split(rb"(?m)^##\s", canonical, maxsplit=1)[0]
        statuses = re.findall(r"(?m)^>[ \t]*\*\*Статус\*\*:[ \t]*([^\r\n]+)", header.decode("utf-8-sig"))
        self.lifecycle = statuses[0].strip() if len(statuses) == 1 else None
        self.header_blockers = [value.decode().strip() for value in CHANGE_BLOCKERS.findall(header)]
        # Existing tickets, approvals and published receipts retain their original fingerprints.
        self.review_change_text = self.change_text
        if self.state.get("review_format") in (2, *ROUTED) and self.header_blockers:
            canonical = CHANGE_BLOCKERS.sub(b"", header) + canonical[len(header):]
            self.review_change_text = canonical.decode("utf-8-sig")
        # Lifecycle metadata changes while the approved requirement body stays the same.
        canonical = CHANGE_STATUS.sub(b"", canonical, count=1)
        canonical = re.sub(rb"\A((?:\xef\xbb\xbf)?---\r?\n)(.*?)(\r?\n---(?:\r?\n|$))",
                           lambda m: m[1] + re.sub(rb"(?m)^status:.*$", b"", m[2]) + m[3],
                           canonical, count=1, flags=re.S)
        proposal = optional(child(self.change, "proposal.md"))
        self.has_proposal = bool(proposal.strip())
        # Preserve evidence before a transition replaces or clears old stamps.
        self.state["trail"] = self.trail()
        staged = [(p.relative_to(self.change).as_posix(), file_hash(p))
                  for p in files(child(self.change, "new"))]
        evidence = [(p, digest(v)) for p in ("import-map.json", "source-inventory.json", "import-review.md")
                    if (v := optional(child(self.change, p)))]
        self.draft_hashes.update(staged)
        self.draft_hashes.update((p, h) for p, h in evidence if p != "import-review.md")
        self.delta = key(self.route, digest(canonical), digest(proposal), staged, evidence)
        self.master_files, self.passports = {}, {}
        for folder in ("00-masterspec-index.md", "00-glossary.md", "01-requirements", "02-specifications", "04-decisions"):
            for path in files(child(self.specs, folder)):
                name = path.relative_to(self.specs).as_posix()
                content = plain(path).read_bytes()
                self.master_files[name] = digest(content)
                if passport_location(name):
                    semantic, stamped = passport_stamp(content)
                    if semantic:
                        self.passports[name] = (semantic, stamped)
        self.dependency_warnings = []
        self.dependency_blockers = []
        # A route precedes the test plan. Editing checks must never force a new
        # cascade, but review and approval bind both artifacts and their sources.
        review_sources = self.review_dependencies()
        route_input = key(self.delta, review_sources)
        # A new contract's companion is implicit in §2.2. Its destination must
        # stay free, even though no existing owner can link to it yet.
        self.summary_sidecars = {}
        staged_paths = dict(staged)
        for target in review_sources:
            owner = Path(target)
            if owner.suffix == ".md" and f"new/{owner.name}" in staged_paths:
                sidecar = declared_review_sidecar(child(self.change, "new", owner.name).read_bytes())
                if sidecar:
                    path = owner.with_name(sidecar).as_posix()
                    self.summary_sidecars[path] = self.master_files.get(path)
        self.summary_base = key(route_input, self.master_files.get("00-glossary.md"), self.summary_sidecars)
        self.route_run, self.route_text = inspect_route(self.change, self.change_text, route_input)
        self.route_identity = (self.route_run["file"], self.route_run["sha256"])
        self.review_input = route_input
        self.uses_test_plan = self.state.get("review_format") == PLAN_FORMAT
        plan = optional(child(self.change, REPORT["test-plan"])) if self.uses_test_plan else b""
        self.test_plan_text = plan.decode("utf-8-sig")
        self.test_plan_hash = digest(plan)
        self.plan_sources = {}
        self.published_checks = None
        self.plan_debt = []
        if self.state.get("review_format") in ROUTED:
            self.plan_sources = self.check_dependencies()
            self.review_input = key(route_input, self.route_identity, self.plan_sources)
            if self.uses_test_plan:
                self.review_input = key(self.review_input, self.test_plan_hash)
        # A reserved or published sync is checked against its transaction and receipts.
        # Its base-relative additions/removals may already be partially materialized.
        if self.state.get("sync_ticket") or self.state.get("sync"):
            self.dependency_blockers = []
        if strict and self.dependency_blockers:
            raise Blocked("Resolve incompatible review inputs:\n" + "\n".join(self.dependency_blockers))
        # A previous iteration's design/tasks cannot be prerequisites for
        # computing coverage or registering its replacement test plan.
        self.design_hash, self.tasks_hash, self.tasks = None, None, None
        if not self.preparing_plan:
            if self.route == "implementation":
                self.design_hash = digest(optional(child(self.change, "design.md")))
            self.tasks_hash, self.tasks = tasks_info(child(self.change, "tasks.md"))
            if self.tasks.error:
                self.dependency_warnings.append(f"tasks.md: {self.tasks.error}")
            elif self.uses_test_plan:
                def matches(task_hash):
                    subject = self.sync_subject(task_hash)
                    if sync := self.state.get("sync"):
                        return sync["inputs"] == key(subject, sync["audit"])
                    return self.state["sync_ticket"]["subject"] == subject
                self.tasks_hash = published_task_hash(self.root, self.change, self.state, self.tasks_hash, matches)
        self.checkboxes = self.tasks.checked if self.tasks else []
        self.code = None
        self.revisions = None

    def check_dependencies(self):
        """Bind reused steps and regression sources to review without changing the route."""
        paths = {}
        for path in self.master_files:
            paths.setdefault(Path(path).stem, []).append(path)
        documents = {}

        def include(slugs):
            for slug in slugs:
                for path in paths.get(slug, ()):
                    if path not in documents:
                        documents[path] = (self.specs / path).read_bytes()

        include(re.findall(r"\btc-(?:acc|int|flt)-[a-z0-9-]+", self.route_text))
        if self.uses_test_plan:
            include(re.findall(r"\b(?:[a-z]+|00)-[a-z0-9-]+", self.test_plan_text))
        include({slug for raw in documents.values()
                 for slug in re.findall(r"\btc-flt-[a-z0-9-]+(?=/FLT-)", raw.decode("utf-8-sig", errors="replace"))})
        if self.uses_test_plan:
            include(step_dependencies(self.route_text + "\n" + self.test_plan_text, documents))
        sources = {path: self.master_files[path] for path in documents}
        if self.uses_test_plan:
            for path, raw in documents.items():
                if sidecar := declared_review_sidecar(raw):
                    companion = Path(path).with_name(sidecar).as_posix()
                    if companion in self.master_files:
                        sources[companion] = self.master_files[companion]
        return sources

    def review_dependencies(self):
        """Pin declared targets, companions, and normative documents linked to their scope."""
        try:
            targets = set(self.operations())
            # An explicitly modified machine file belongs to its Markdown companion.
            machine_owners = {Path(n).with_name(Path(n).name.split(".", 1)[0] + ".md").as_posix()
                              for n in targets if not n.endswith(".md")}
            # Earlier review tickets did not hash the owner of a machine-only delta.
            affected = targets.copy()
            if self.state.get("review_format") in (2, *ROUTED):
                affected.update(machine_owners)
            targets.update(machine_owners)
        except ValueError:
            # Staged work may still be a draft; record review validates complete declarations.
            return self.master_files
        documents = {Path(name).stem: name for name in self.master_files if name.endswith(".md")}
        links = re.compile(r"(?:->|→)\s*\x60?([a-z][a-z0-9-]+)")
        # Keep scanning for ASCII links in damaged Markdown. Its UTF-8 error is
        # attached to that file by inventory(), then blocked if the change depends on it.
        refs = {name: set(links.findall((self.specs / name).read_text(encoding="utf-8-sig", errors="replace")))
                for name in documents.values() if name != "00-masterspec-index.md"}
        seeds = {Path(name).stem for name in affected}
        affected.update(name for name, dependencies in refs.items() if seeds & dependencies)
        staged = self.review_change_text + "\n" + "\n".join(
            p.read_text(encoding="utf-8-sig") for p in files(child(self.change, "new")) if p.suffix == ".md")
        affected.update(documents[slug] for slug in links.findall(staged) if slug in documents)
        pending = list(affected)
        while pending:
            for slug in refs.get(pending.pop(), ()):
                if slug in documents and documents[slug] not in affected:
                    affected.add(documents[slug])
                    pending.append(documents[slug])
        selected = {n for n in affected | targets if n.endswith(".md") and n in self.master_files}
        folders = {Path(n).parent for n in selected}
        local_docs = [n for n in self.master_files if n.endswith(".md") and Path(n).parent in folders]
        machines, issues, unreadable = compatibility.inventory(release.kernel(), self.specs, local_docs)
        for name in sorted(selected):
            if name in machines:
                affected.add(machines[name])
            if name in issues:
                messages = self.dependency_blockers if name in targets or name in unreadable else self.dependency_warnings
                messages.extend(f"{name}: {reason}" for reason in issues[name])
        return {name: self.master_files.get(name) for name in affected}

    def set_lifecycle(self, status, *, blockers=None):
        """Record authored lifecycle transitions without touching the reviewed body."""
        path = child(self.change, "change.md")
        content = path.read_bytes()
        header = re.split(rb"(?m)^##\s", content, maxsplit=1)[0]
        current = header
        label = status.encode()
        if blockers is not None:
            current = CHANGE_BLOCKERS.sub(b"", current)
            if blockers:
                newline = b"\r\n" if b"\r\n" in current else b"\n"
                label += newline + ("> **Блокеры**: " + "; ".join(blockers)).encode()
            self.header_blockers = blockers
        changed, count = re.subn(rb"(?m)^(>[ \t]*\*\*"+ "Статус".encode()
                                + rb"\*\*:[ \t]*)[^\r\n]*",
                                lambda m: m[1] + label, current, count=1)
        ensure(count == 1 and self.lifecycle, "Expected a unique change status header")
        result = changed + content[len(header):]
        # Native import also carries a YAML status.
        result = re.sub(rb"\A((?:\xef\xbb\xbf)?---\r?\n)(.*?)(\r?\n---(?:\r?\n|$))",
                        lambda m: m[1] + re.sub(rb"(?m)^(status:[ \t]*)[^\r\n]+",
                            lambda h: h[1] + status.encode(), m[2]) + m[3], result, count=1, flags=re.S)
        if content != result:
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
                temp = Path(out.name)
                out.write(result)
            try:
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
        self.lifecycle = status

    def trail(self):
        """Project the journal and surviving legacy evidence without writing on status."""
        entries = {}
        observed = set()

        def add(item):
            ensure(isinstance(item, dict), TRAIL_ERROR)
            step, source = item.get("step"), item.get("source")
            moment = trail_time(item.get("at"))
            ensure(isinstance(step, str) and source in ("record", "artifact"), TRAIL_ERROR)
            token = (step, moment, source)
            entry = dict(step=step, at=moment.isoformat(), source=source)
            if source == "record":
                ensure(item.get("verdict") in TRAIL_VERDICTS.get(step, ()), TRAIL_ERROR)
                entry["verdict"] = item["verdict"]
            else:
                ensure(step in ("proposal", "change") and "verdict" not in item, TRAIL_ERROR)
                ensure(step not in observed or token in entries, TRAIL_ERROR)
                observed.add(step)
            # Never let a cached verdict hide a conflicting stamp or review.
            ensure(token not in entries or entries[token] == entry, TRAIL_ERROR)
            entries[token] = entry

        stored = self.state.get("trail", [])
        ensure(isinstance(stored, list), TRAIL_ERROR)
        for item in stored:
            add(item)
        stamps = [("review", item) for item in self.state.get("review_history") or []]
        stamps.extend((step, self.state.get(step)) for step in TRAIL_VERDICTS)
        for step, item in stamps:
            if isinstance(item, dict) and item.get("at"):
                add(dict(step=step, at=item["at"], source="record", verdict=item.get("verdict")))
        for step, present in (("proposal", self.has_proposal), ("change", self.has_change)):
            if present and step not in observed:
                modified = child(self.change, step + ".md").stat().st_mtime
                moment = datetime.fromtimestamp(modified, timezone.utc)
                # Checkout and status rewrites touch mtime; both files precede the first recorded step.
                moment = min([moment, *(at for _, at, source in entries if source == "record")])
                add(dict(step=step, at=moment.isoformat(), source="artifact"))
        return [entries[token] for token in sorted(entries, key=lambda token: (token[1], token[2]))]

    def stamp(self, event, fingerprint, verdict="pass", **kwargs):
        trail = self.state["trail"]
        now = datetime.now(timezone.utc)
        # Order all recorded steps even on coarse clocks. File mtimes are independent.
        previous = next((e for e in reversed(trail) if e["source"] == "record"), None)
        if previous:
            now = max(now, trail_time(previous["at"]) + timedelta(microseconds=1))
        at = now.isoformat()
        self.state[event] = dict(inputs=fingerprint, verdict=verdict, at=at, **kwargs)
        trail.append(dict(step=event, at=at, source="record", verdict=verdict))
        trail.sort(key=lambda item: trail_time(item["at"]))

    def result(self, event, fingerprint):
        item = self.state.get(event)
        if not item:
            return "missing"
        if item["inputs"] != fingerprint:
            return "stale"
        return item["verdict"]

    def report_hash(self, event):
        raw = optional(child(self.change, REPORT[event]))
        if event == "verify" and b"OE-RUN-SHA256:" in raw:
            declared = re.findall(rb"(?m)^OE-RUN-SHA256:[ \t]*([a-f0-9]{64})[ \t]*\r?$", raw)
            actual = digest(optional(child(self.change, "oe-runs.json")).replace(b"\r\n", b"\n"))
            if declared != [actual.encode()]:
                return key(digest(raw), "stale OE run", actual)
        return digest(raw)

    def sync_evidence(self):
        return key(self.report_hash("sync"),
                   digest(optional(child(self.change, "apply-transaction.json"))))

    def operations(self):
        lines = scope.markdown_lines(self.change_text)
        return {p.as_posix(): kind for number, kind in (("2.1", "modify"), ("2.2", "add"), ("2.3", "remove"))
                for _, _, p in scope.declarations(lines, number)}

    def possible_targets(self, declared):
        """Include companions, the regenerated index and the certificate passport."""
        allowed = declared | {"00-masterspec-index.md"} | self.passports.keys()
        for name in declared:
            target = Path(name)
            if target.suffix != ".md":
                continue
            for source in (child(self.specs, *target.parts), child(self.change, "new", target.name)):
                if source.is_file():
                    fields = scope.frontmatter(source, optional=True) or {}
                    companion = scope.sidecar(fields, target.stem, removing=True)
                    if companion:
                        allowed.add(target.with_name(companion).as_posix())
        return allowed

    def abort_sync(self):
        ensure(self.branch["role"] == "release", "Recovery belongs to the owning release branch")
        ticket = self.state.get("sync_ticket")
        ensure(ticket and self.lifecycle == ticket["status"], "Restore the change status before aborting sync")
        original = ticket["files"]
        names = set(ticket["allowed"])
        journal_path = child(self.change, "apply-transaction.json")
        if journal_path.is_file():
            journal = json.loads(journal_path.read_text(encoding="utf-8-sig"))
            for row in journal.get("targets", []):
                name = row["path"]
                ensure(name == "00-masterspec-index.md" or scope.target_path(name).as_posix() == name,
                       "Invalid transaction target")
                names.add(name)
        ensure(all(original.get(n) == self.master_files.get(n) for n in names),
               "Restore the original affected files before aborting sync")
        del self.state["sync_ticket"]

    def check_other_transactions(self):
        for entry in self.change.parent.iterdir():
            if entry == self.change or entry.name == "archive" or not re.fullmatch(r"[a-z][\da-z-]*", entry.name):
                continue
            info = entry.lstat()
            if (not stat.S_ISDIR(info.st_mode) or
                    getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
                continue
            journal = child(self.change.parent, entry.name, ".mspx-state.json")
            if journal.is_file():
                pending = json.loads(journal.read_text(encoding="utf-8")).get("sync_ticket")
                ensure(not pending, f"Unfinished sync in {entry.name}; finish or recover it before syncing")

    def check_index_delta(self, operations):
        """Check post-sync membership of added/removed artifacts without rechecking the pre-sync scope."""
        if all(operation == "modify" for operation in operations.values()):
            return
        rows = index_rows(optional(child(self.specs, "00-masterspec-index.md")).decode("utf-8-sig"))
        sections = index_sections()
        aliases, _ = scope.routing_types()
        for name, operation in operations.items():
            if operation == "modify":
                continue
            if operation == "remove":
                ensure(name not in rows, f"Removed artifact still has an index row: {name}")
                continue
            expected = sections[("glossary", None)]
            if name != "00-glossary.md":
                path = Path(name)
                staged = scope.frontmatter(child(self.change, "new", path.name))
                published = scope.frontmatter(child(self.specs, *path.parts))
                ensure(staged == published, f"Published scope metadata differs from approved addition: {name}")
                kind = aliases[staged["type"]]
                if kind == "decision-record":
                    ensure(name not in rows, f"Local decision must not have a standalone index row: {name}")
                    continue
                expected = sections.get((kind, staged.get("scope") if kind == "api" else None))
                machine = scope.sidecar(staged, path.stem)
                if machine:
                    target = path.with_name(machine).as_posix()
                    ensure(target in self.master_files, f"Missing published sidecar: {target}")
                    ensure(target not in rows, f"Sidecar must be indexed through its Markdown companion: {target}")
            if expected is not None:
                ensure(rows.get(name) in ([(expected, "+")], [(expected, "-")]),
                       f"Expected one published row in index section {expected}: {name}")

    def receipt(self, ticket):
        """Bind the completed journal to its original inputs and the published target bytes."""
        journal = json.loads(optional(child(self.change, "apply-transaction.json")) or b"null")
        ensure(isinstance(journal, dict), "Missing apply-transaction.json")
        sha = journal.get("baseline_sha", "")
        ensure(isinstance(sha, str) and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", sha),
               "Invalid baseline_sha in transaction")
        ensure(sha == ticket["baseline_sha"], "Transaction baseline differs from the sync gate")
        rows = journal.get("targets")
        ensure(isinstance(rows, list) and rows, "Missing transaction targets")
        operations = self.operations()
        declared = set(operations)
        original = ticket["files"]
        before, tracked = {}, {}
        for row in rows:
            ensure(isinstance(row, dict) and {"path", "before_sha256", "after_sha256"} <= row.keys(),
                   "Each transaction target requires path, before_sha256 and after_sha256")
            name = row["path"]
            if name != "00-masterspec-index.md":
                ensure(isinstance(name, str) and scope.target_path(name).as_posix() == name,
                       "Invalid transaction target")
            ensure(name not in before, "Duplicate transaction target")
            old, new = row["before_sha256"], row["after_sha256"]
            ensure((old is None or isinstance(old, str) and re.fullmatch("[a-f0-9]{64}", old))
                   and old == original.get(name), f"Before hash mismatch: {name}")
            ensure(new == self.master_files.get(name), f"After hash mismatch: {name}")
            ensure(old is not None or new is not None, f"Missing transaction target: {name}")
            if name in declared:
                kind = operations[name]
                ensure(old != new and (old is None) == (kind == "add") and (new is None) == (kind == "remove"),
                       f"Unfulfilled {kind} operation: {name}")
            before[name] = old
            # The release-wide certificate stamp comes after all transactions.
            if name not in declared and passport_location(name):
                ensure(old == new, "Declare a passport change before publishing it")
            elif name in declared or name != "00-masterspec-index.md":
                tracked[name] = new
        ensure(declared <= before.keys(), "Transaction must cover the declared scope")
        ensure(before.keys() <= set(ticket["allowed"]),
               "Unexpected target outside declared scope, companions, index or passport")
        changed = {name for name in ticket["files"].keys() | self.master_files.keys()
                   if ticket["files"].get(name) != self.master_files.get(name)}
        changed.update(dirty_specs(self.root) - set(ticket["dirty"]))
        ensure(changed <= before.keys(), f"Unjournaled factory edits: {sorted(changed - before.keys())}")
        self.check_index_delta(operations)
        cert = re.findall(r"(?im)^certification:[ \t]*(\S+)[ \t]*\r?$",
                          optional(child(self.change, REPORT["sync"])).decode("utf-8-sig"))
        ensure([v.lower() for v in cert] == ["pending"], "Expected certification: pending in apply-report.md")
        return sha, before, tracked

    def plan_result(self):
        if not self.uses_test_plan:
            return "legacy" if self.state.get("review_format") == 3 else "missing"
        result = self.result("test-plan", self.review_input)
        try:
            checks = change_test_plan.parse(self.test_plan_text)
        except ValueError:
            return "stale" if result == "pass" else result
        self.plan_debt = change_test_plan.debt(checks)
        if result == "pass" and self.state["test-plan"].get("checks") != {k: v.level for k, v in checks.items()}:
            return "stale"
        return result

    def checks(self):
        rr = key(self.review_input, self.report_hash("review"))
        review = self.result("review", rr)
        approve = self.result("approve", rr)
        ticket = self.state.get("review_ticket")
        if ticket:
            review = "in-progress" if ticket == self.review_input else "stale"
        elif review == "pass" and (self.header_blockers or self.lifecycle not in
                                   ("На согласовании", "Согласовано", "В реализации")):
            review = "stale"
        elif review == "pass" and self.state.get("review_format") not in ROUTED and (
                approve != "pass" or self.lifecycle not in ("Согласовано", "В реализации")):
            # An old PASS awaiting its first approval must also cover the plan.
            review = "stale"
        plan = self.plan_result()
        if self.uses_test_plan and plan != "pass" and review == "pass":
            review = "stale"
        if approve == "pass" and (review != "pass" or self.lifecycle not in ("Согласовано", "В реализации")):
            approve = "stale"
        design = self.result("design", key(rr, self.plan_roots(), self.design_hash))
        tasks = self.result("tasks", key(rr, self.plan_roots(), self.design_hash, self.tasks_hash))
        if self.uses_test_plan and tasks == "pass" and (
                plan != "pass" or not self.tasks or self.tasks.links != self.state["test-plan"]["checks"].keys()):
            tasks = "stale"
        # Packages older than routed reviews can finish a previously approved plan.
        if not self.uses_test_plan and ("sync" in self.state or "sync_ticket" in self.state
                or (approve == tasks == "pass" and (self.route == "spec-only" or design == "pass"))):
            plan = "legacy"
        return dict(test_plan=plan, review=review, approval=approve, design=design, tasks=tasks)

    def plan_roots(self):
        if self.state.get("review_format") in ROUTED:
            return self.code_roots, self.test_bases
        return self.code_roots

    def needs_red(self):
        # Old, already published packages cannot retroactively test their pre-change code.
        sync = self.state.get("sync")
        return (self.route == "implementation" and self.uses_test_plan
                and (not sync or "red_tests" in sync["checks"]))

    def feature_input(self):
        # The PR identifies a branch. Approval and plan freshness have their own gates.
        return key(self.name, self.branch["owner"], self.branch.get("feature_branch"))

    def red_files(self, *, probes_only=False):
        folder = child(self.change, "red")
        generated = {"run.py", "plan.json", "results.json"}
        executables = set()
        if os.name != "posix" and folder.is_dir():
            listing = git_output(folder, "ls-files", "-z", "-t", "--stage", "--", ".")
            entries = map(indexed_entry, listing.split(b"\0")[:-1])
            executables = {name for name, mode, _ in entries if mode == b"100755"}
        manifest = {}
        for path in files(folder):
            name = path.relative_to(folder).as_posix()
            if name == "README.md" or (probes_only and name in generated):
                continue
            manifest[name] = (file_hash(path) if name in generated else
                              source_hash(path, indexed_executable=name in executables))
        return manifest

    def red_binding(self, manifest, baseline):
        return key(self.name, self.delta, self.test_plan_hash, self.code_roots, manifest, baseline)

    def red_input(self):
        return self.red_binding(self.red_files(probes_only=True), self.code_fingerprint())

    def begin_red(self):
        ensure(self.snapshot()["next"] == "red-tests", "Run red-tests on a prepared implementation package")
        folder = child(self.change, "red")
        ensure(optional(child(folder, "probe.py")).strip(), "Prepare red/probe.py with /mspx-red-tests")
        runner = child(folder, "run.py")
        plan = child(folder, "plan.json")
        results = child(folder, "results.json")
        if not (self.state.get("red_ticket") or self.state.get("red-tests")):
            ensure(not plan.exists() and not results.exists(),
                   "Save existing red/plan.json or red/results.json elsewhere before starting RED")
        checks = change_test_plan.parse(self.test_plan_text)
        data = dict(run_id=uuid.uuid4().hex, checked_input=self.red_input(),
                    checks={"TP:" + tp: row._asdict() for tp, row in checks.items()})
        # The project owns probe.py and its helpers. Only replace our own generated files.
        program = red_tests.runner_bytes()
        if runner.exists():
            ensure(runner.read_bytes() == program, "Save the modified red/run.py elsewhere before regenerating it")
        else:
            with runner.open("xb") as stream:
                stream.write(program)
        write_json(plan, data)
        self.state["red_ticket"] = dict(inputs=data["checked_input"], plan=file_hash(plan), runner=digest(program))

    def record_red(self):
        ticket = self.state.get("red_ticket")
        ensure(ticket and ticket["inputs"] == self.red_input(), "Missing or stale RED attempt. Repeat begin red-tests")
        folder = child(self.change, "red")
        manifest = self.red_files()
        ensure(manifest.get("plan.json") == ticket["plan"] and manifest.get("run.py") == ticket["runner"],
               "Generated RED plan or runner changed. Repeat begin red-tests")
        plan = red_tests.read_json(child(folder, "plan.json"))
        results = red_tests.read_json(child(folder, "results.json"))
        red_tests.validate(plan, results)
        ensure(self.red_files() == manifest, "RED files changed during validation")
        self.stamp("red-tests", self.red_binding(manifest, self.code_fingerprint()),
                   checked_input=plan["checked_input"], run_id=plan["run_id"], baseline=self.code_fingerprint())
        del self.state["red_ticket"]

    def red_status(self):
        if self.state.get("red_ticket"):
            return "in-progress"
        receipt = self.state.get("red-tests")
        if not receipt:
            return "missing"
        current = self.red_binding(self.red_files(), receipt["baseline"])
        if self.result("red-tests", current) != "pass":
            return "stale"
        # Until the first apply the implementation must still be the tested baseline.
        # Subsequent apply calls must be able to resume with product edits in progress.
        if self.state.get("apply_started") != current and receipt["baseline"] != self.code_fingerprint():
            return "stale"
        return "pass"

    def green_input(self):
        # A feature run cannot authorize the release, even with byte-identical code.
        published = self.release_progress()[0] if self.state.get("sync") else {}
        return key(self.branch["role"], [(n, r["inputs"]) for n, r in published.items()],
                   self.state["red-tests"], self.code_fingerprint())

    def run_green(self):
        status = self.snapshot()
        ensure(self.needs_red() and status["next"] in ("green-tests", "wait-merge", "verify")
               and status["checks"].get("red_tests") == "pass",
               f"GREEN requires RED, completed tasks and a ready branch: next={status['next']}")
        # A failed or interrupted retry must not leave the previous success in force.
        previous = self.state.pop("green-tests", None)
        if previous:
            write_json(self.state_file, self.state)
        subject = self.green_input()
        folder = child(self.change, "red")
        baseline = red_tests.read_json(child(folder, "results.json"))
        run = subprocess.run([sys.executable, "-B", str(child(folder, "run.py")), "--green"],
                             cwd=self.root, capture_output=True)
        ensure(run.returncode == 0, "GREEN failed: " + run.stderr.decode("utf-8", "replace").strip()[-2000:])
        result = json.loads(run.stdout)
        run_id = result.get("run_id") if isinstance(result, dict) else None
        ensure(isinstance(run_id, str) and re.fullmatch(r"[a-f0-9]{32}", run_id)
               and run_id not in (baseline["run_id"], (previous or {}).get("run_id")), "Invalid GREEN run_id")
        # Even an early exit(0) must prove every original expectation, including controls.
        checks = {tp: red_tests.measurement(row["target"], row["expected"], row["expected"], green=True)
                  for tp, row in baseline["checks"].items()}
        expected = dict(mode="green", run_id=run_id, checked_input=baseline["checked_input"],
                        up=0, down=0, checks=checks)
        ensure(red_tests.encode(result) == red_tests.encode(expected), "Incomplete or inconsistent GREEN result")
        ensure(self.status()["next"] == "green-tests" and self.green_input() == subject,
               "Inputs changed during GREEN. Repeat green-tests")
        self.stamp("green-tests", subject, run_id=run_id, sha256=key(result))
        return result

    def require_committed_red(self):
        # The release must remain reproducible in a fresh checkout, even with broad ignore rules.
        path = f"openspec/changes/{self.name}/red"
        tracked = git_output(self.root, "ls-tree", "-r", "--name-only", "-z", "HEAD", "--", path)
        expected = {f"{path}/{name}" for name in self.red_files()}
        readme = f"{path}/README.md"
        ensure(expected and expected == set(os.fsdecode(tracked).split("\0")[:-1]) - {readme}
               and not git_output(self.root, "diff", "--name-only", "HEAD", "--", path, f":(exclude,literal){readme}"),
               f"Commit the complete {path}/ including RED evidence; check ignored files")
        journal = git_output(self.root, "show", f"HEAD:./openspec/changes/{self.name}/.mspx-state.json")
        ensure(json.loads(journal).get("red-tests") == self.state["red-tests"], "Commit the RED receipt")

    def code_fingerprint(self):
        if self.code is None:
            selected = {p: (self.root / p).resolve() for p in self.code_roots}
            self.revisions = {name: code_revision(path, self.root, selected.values(), with_modes=self.needs_red())
                              for name, path in selected.items()}
            self.code = key(sorted(self.revisions.items()))
        return self.code

    def committed_code_revisions(self):
        """Include the exact commit behind each reconciled working tree in the certificate."""
        commits = []
        for name in self.code_roots:
            root = (self.root / name).resolve(strict=True)
            dirty = git_output(root, "status", "--porcelain", "-z", "--untracked-files=all", "--no-renames",
                               "--ignore-submodules=none", "--", *code_pathspec(root, self.root))
            ensure(not dirty, f"Commit the verified source and tests in {root} before full certification")
            head = git_output(root, "rev-parse", "--verify", "HEAD").decode("ascii").strip()
            row = {"root": name, "commit": head, "content_sha256": self.revisions[name]}
            link = enclosing_gitlink(root, self.root)
            if link:
                parent, path, pin = link
                staged = git_output(parent, "--literal-pathspecs", "diff", "--cached", "--name-only",
                                    "--ignore-submodules=none", "HEAD", "--", path)
                ensure(head == pin and not staged,
                       f"Commit the verified submodule pin for {path} in {parent} before full certification")
                if parent == repo_root(self.root):
                    row["project_gitlink"] = path
            commits.append(row)
        return commits

    def sync_subject(self, task_hash=None):
        subject = key(self.name, self.branch["owner"], self.delta, self.report_hash("review"),
                      self.code_roots, self.design_hash, task_hash or self.tasks_hash)
        if self.uses_test_plan:
            subject = key(subject, self.test_plan_hash)
            if bindings := self.state.get("review", {}).get("plan_bindings"):
                subject = key(subject, bindings)
        if self.state.get("review_format") in ROUTED:
            return key(subject, self.route_identity, self.test_bases)
        return subject

    def sync_intact(self):
        sync = self.state.get("sync", {})
        # An older parser may have skipped a visible row at registration.
        # Preserve its original publication, but recheck ALL rows at verify.
        if self.uses_test_plan and (not self.tasks or self.tasks.error or
                self.tasks.links != self.state.get("test-plan", {}).get("checks", {}).keys()):
            return False
        return sync.get("inputs") == key(self.sync_subject(), self.sync_evidence())

    def release_progress(self):
        """Replay ordered overlapping receipts. Only the latest writer's bytes must be live."""
        order = self.branch.get("order", [])
        receipts, published = {}, {}
        complete = True
        for name in order:
            path = child(self.change.parent, name, ".mspx-state.json")
            other = self.state if name == self.name else json.loads(optional(path) or b"{}")
            sync = other.get("sync")
            if not sync:
                complete = False
                continue
            directory = child(self.change.parent, name)
            journal_hash = key(digest(optional(child(directory, REPORT["sync"]))),
                               digest(optional(child(directory, "apply-transaction.json"))))
            if not complete or sync.get("release") != self.branch["owner"] or sync.get("audit") != journal_hash:
                return receipts, False, "Sync receipts disagree with the release plan"
            for target, after in sync["targets"].items():
                if target in published and sync["before"][target] != published[target][0]:
                    return receipts, False, f"Broken chain of release receipts for {target}"
                published[target] = (after, (sync.get("passports") or {}).get(target), name)
            receipts[name] = sync
        for p, (expected, recorded_semantic, owner) in published.items():
            if self.master_files.get(p) == expected:
                continue
            semantic, stamped = self.passports.get(p, (None, False))
            if stamped and expected is not None:
                if semantic == recorded_semantic:
                    continue
                if recorded_semantic is None:
                    # Older releases recorded only a raw after-hash for non-as-* passports.
                    if semantic == expected or any(old.get(p) == expected for old in self.historical_passports(
                            {p}, f"openspec/changes/{owner}/apply-transaction.json", expected)):
                        continue
            return receipts, False, f"Published specification differs from the release receipts: {p}"
        return receipts, complete and bool(receipts), None

    def historical_passports(self, names, receipt_path, fingerprint):
        """Recover candidate raw hashes only for semantically identical, validly stamped passports."""
        revision = git_output(self.root, "--literal-pathspecs", "log", "-1", "--format=%H",
                              "-S" + fingerprint, "--", receipt_path).decode().strip() or "HEAD"
        prefix = os.fsdecode(git_output(self.root, "rev-parse", "--show-prefix")).rstrip("\r\n")
        for ref in (revision, revision + "^"):
            hashes = {}
            for name in names:
                result = subprocess.run(["git", "-C", str(self.root), "cat-file", "--filters",
                                         f"{ref}:{prefix}openspec/specs/{name}"], capture_output=True)
                if result.returncode == 0 and passport_stamp(result.stdout)[0] == self.passports[name][0]:
                    hashes[name] = digest(result.stdout)
            if hashes:
                yield hashes

    def committed_receipt(self, name, receipt):
        prefix = os.fsdecode(git_output(self.root, "rev-parse", "--show-prefix")).strip()
        spec = "HEAD:" + prefix + f"openspec/changes/{name}/.mspx-state.json"
        result = subprocess.run(["git", "-C", str(self.root), "show", spec], capture_output=True)
        if result.returncode or json.loads(result.stdout).get("sync") != receipt:
            return False
        # A commit of state alone does not publish its journal, report and target files.
        prefix = f"openspec/changes/{name}/"
        evidence = [REPORT["sync"], "apply-transaction.json"]
        if receipt.get("checks", {}).get("test_plan") == "pass":
            evidence.append(REPORT["test-plan"])
        for filename in evidence:
            path = prefix + filename
            if not git_output(self.root, "ls-files", "--", path).strip():
                return False
            if git_output(self.root, "diff", "--name-only", "HEAD", "--", path).strip():
                return False
        # A release-wide stamp may follow a package that published the passport.
        # Require the committed passport to have exactly the same normative body.
        for path in dirty_specs(self.root).intersection(receipt["before"]):
            semantic, stamped = self.passports.get(path, (None, False))
            if not stamped:
                return False
            committed = git_output(self.root, "cat-file", "--filters", "HEAD:./openspec/specs/" + path)
            if passport_stamp(committed)[0] != semantic:
                return False
        return True

    def verify_input(self, receipts=None, *, legacy=False):
        if receipts is None:
            receipts = self.release_progress()[0]
        historical = getattr(self, "_historical_inputs", ())
        inputs = key(self.sync_subject(), {n: x["inputs"] for n, x in receipts.items()},
                     self.checkboxes, *historical, self.code_fingerprint())
        if self.test_bases is not None:
            cases = {p: h for p, h in self.master_files.items() if Path(p).name.startswith("tc-")}
            inputs = key(inputs, self.test_bases, cases)
        if self.needs_red():
            inputs = key(inputs, self.state.get("red-tests"), self.state.get("green-tests"))
        if self.uses_test_plan and not legacy:
            # Receipts already pin all published targets. Bind the external
            # owners and machine contracts behind the selected steps as well.
            published = {p for receipt in receipts.values() for p in receipt["targets"]}
            external = {p: self.passports.get(p, (h,))[0] for p, h in self.plan_sources.items()
                        if p not in published and not Path(p).name.startswith("tc-")}
            if external:
                inputs = key(inputs, external)
        return inputs

    def publication_delta(self, receipts):
        """Recover this package's own norms, retirements and cases, including omitted mappings."""
        sync = receipts[self.name]
        before, published = {}, {}
        prefix = os.fsdecode(git_output(self.root, "rev-parse", "--show-prefix")).rstrip("\r\n")

        def baseline(receipt, path):
            return sync_baseline(self.root, receipt, path, prefix)

        order = list(receipts)
        following = order[order.index(self.name) + 1:]
        for path, target in sync["targets"].items():
            if not path.endswith(".md"):
                continue
            # A previous reader could miss an entire owner. Start from the
            # sync journal, never from the route that we are about to check.
            tracked = Path(path).name.startswith(("tc-acc-", "tc-int-", *NORM_PREFIXES))
            if not tracked and (not sync["before"][path] or target is not None):
                continue
            if sync["before"][path]:
                before[path] = baseline(sync, path)
            if target is not None:
                # The next writer's Git baseline is our exact post-sync tree.
                later = next((receipts[n] for n in following if path in receipts[n]["targets"]), None)
                data = baseline(later, path) if later else (self.specs / path).read_bytes()
                ensure(digest(data) == target, f"Cannot reproduce sync publication for {path}")
                published[path] = data
        return before, published

    def check_published_plan(self, receipts=None):
        """Check active references after all syncs, including when replaying an old PASS."""
        if self.published_checks is None:
            checks = change_test_plan.parse(self.test_plan_text)
            before, published = self.publication_delta(receipts or self.release_progress()[0])
            cases = {p for p in before.keys() | published.keys() if Path(p).name.startswith(("tc-acc-", "tc-int-"))}
            paths = self.master_files if cases else self.plan_sources
            live = {p: (self.specs / p).read_bytes() for p in paths}
            errors = change_test_plan.reference_errors(
                checks, self.change_text, before, live, self.route_text, published=published)
            bindings = self.state["review"].get("plan_bindings")
            ensure(bindings, "Missing plan bindings. Review this plan before certification.")
            # Use this package's publication for its own targets and the live
            # revision for dependencies which it did not publish.
            for path, revision in bindings["norms"].items():
                data = published.get(path, live.get(path))
                # Only a published target can have been promoted by sync.
                # The alternative must match the exact reviewed draft.
                if data is None or (norm_revision(data) != revision and
                                    (path not in published or norm_revision(data, from_draft=True) != revision)):
                    errors.append(f"{path}: normative revision differs from review")
            if cases:
                # Check the addresses that this package changed, including a
                # last obligation absent from both its plan and its final steps.
                from case_index import CaseIndex, case_ledger, check_continuity
                rest = {p: raw for p, raw in live.items() if p not in cases}
                previous = CaseIndex(rest | {p: before[p] for p in cases if p in before}, plan=True)
                current = CaseIndex(rest | {p: published[p] for p in cases if p in published}, plan=True)
                errors.extend(check_continuity(previous, current, self.route_text))
                if approved := bindings["cases"]:
                    recovered = case_ledger(previous, current)
                    for path in sorted(recovered.keys() | approved.keys()):
                        if recovered.get(path) != approved.get(path):
                            errors.append(f"{path}: published step bindings differ from review. Reconcile the case.")
                for path in sorted(cases & published.keys()):
                    case = current.case(path)
                    if case.active:
                        errors.extend(f"{case.slug}: {error}" for error in case.errors)
            ensure(not errors, "Published test plan blocked:\n" + "\n".join(errors))
            self.published_checks = checks
        return self.published_checks

    def certification_basis(self, original_passports=None):
        # A later factory-wide stamp may change only version/date in an already certified passport.
        result = dict(self.master_files)
        for name, (semantic, stamped) in self.passports.items():
            if original_passports is None or (name in original_passports and
                                              (original_passports[name] == result[name] or stamped)):
                result[name] = semantic
        # Older receipts could include an as-* document whose type is not a passport.
        # Reproduce that receipt only while the original raw bytes are still present.
        for name in original_passports or {}:
            if name not in self.passports and passport_location(name) and result.get(name) == original_passports[name]:
                semantic, _ = passport_stamp(optional(child(self.specs, *Path(name).parts)), legacy=True)
                if semantic:
                    result[name] = semantic
        return result

    def certification_result(self, vi):
        previous = self.state.get("certify")
        if not previous:
            return "missing", None
        original = previous.get("passports", {})
        basis = self.certification_basis(original)
        reports = (vi, self.report_hash("verify"), self.report_hash("certify"))
        revisions = previous.get("code_revisions", [])

        def matches(files):
            fingerprint = key(*reports, files, revisions)
            if previous.get("drift") is not None:
                fingerprint = key(fingerprint, previous["drift"])
            return fingerprint == previous["inputs"]

        if matches(basis):
            return previous["verdict"], None
        # Before passport type detection, these files entered the certificate as raw bytes.
        # Try the exact pre-stamp bytes, then the passport committed with the original receipt.
        candidates = {p: semantic for p, (semantic, stamped) in self.passports.items()
                      if stamped and p not in original}
        if candidates:
            if matches(basis | candidates):
                return previous["verdict"], None
            state_path = self.state_file.relative_to(self.root).as_posix()
            for hashes in self.historical_passports(candidates, state_path, previous["inputs"]):
                if matches(basis | hashes):
                    return previous["verdict"], None
            return "stale", ("Cannot reproduce the original certificate from its reports, normative files "
                             f"and legacy passport bytes ({', '.join(sorted(candidates))}). "
                             "Inspect the changes and repeat gate certify and record certify.")
        return "stale", "Certification inputs changed. Inspect the reports and normative files, then repeat certification."

    def may_skip_code(self):
        if self.route != "spec-only":
            return False
        source = repo_root(self.root)
        selected = [(self.root / r).resolve() for r in self.code_roots]
        if selected != [source]:
            return False
        return all(oid is None and (Path(name).suffix.lower() in {".md", ".rst", ".txt"}
                                    or Path(name).name.lower() in {".gitignore", ".gitattributes", "license"})
                   for name, oid in code_files(source, self.root).items())

    def ready_for_rollover(self):
        """Validate the preserved release against its recorded external code commits."""
        self.load()
        if self.schema != SCHEMA or self.branch["role"] != "release":
            return False
        cert = self.state.get("certify", {})
        recorded = cert.get("code_revisions", [])
        if cert.get("verdict") != "pass" or [r["root"] for r in recorded] != self.code_roots:
            return False
        local = repo_root(self.root)
        selected = {r["root"]: (self.root / r["root"]).resolve() for r in recorded}
        revisions = {}
        for row in recorded:
            name = row["root"]
            if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", row["commit"]):
                return False
            if not re.fullmatch(r"[0-9a-f]{64}", row["content_sha256"]):
                return False
            if "project_gitlink" in row:
                pin_path = row["project_gitlink"]
                from factory_upgrade import certificate_commit
                rev = certificate_commit(self, cert)
                pin = git_output(local, "--literal-pathspecs", "ls-tree", "-z", rev, "--", pin_path)
                staged = git_output(local, "--literal-pathspecs", "diff", "--cached", "--name-only",
                                    "--ignore-submodules=none", "HEAD", "--", pin_path)
                if (not selected[name].is_relative_to(local) or staged or
                        selected[name].relative_to(local).as_posix() != pin_path or
                        not pin.startswith(b"160000 commit " + row["commit"].encode() + b"\t")):
                    return False
            elif selected[name] != local and selected[name].is_relative_to(local):
                # A pre-gitlink certificate did not bind this child to the owning release's pin.
                if indexed_gitlink(local, selected[name].relative_to(local).as_posix()):
                    return False
            # The original certificate binds the root, Git SHA and checkout hash.
            # A hotfix committed above that SHA belongs to the next release.
            if selected[name] == local:
                if release.git(local, "merge-base", "--is-ancestor", row["commit"], "HEAD",
                               allow_failure=True).returncode:
                    return False
            revisions[name] = row["content_sha256"]
        if "formula" not in cert:
            from factory_upgrade import historical_inputs, restore_spec
            self._historical_inputs = historical_inputs(self, cert)
            with tempfile.TemporaryDirectory(prefix="mspx-certified-") as directory:
                current = self.specs
                try:
                    self.specs = Path(directory)
                    rev = restore_spec(self, cert, self.specs)
                    self.inputs()
                    self.code = key(sorted(revisions.items()))
                    self.preserved = dict(self.snapshot(), certified_at=rev)
                    return self.preserved["next"] == "release-complete"
                finally:
                    self.specs = current
        self.inputs()
        self.code = key(sorted(revisions.items()))
        self.preserved = self.snapshot()
        return self.preserved["next"] == "release-complete"

    def rollover_ready(self):
        # Source branch is immutable to this action. Use committed receipts from the fork;
        # a subsequent code checkout or an intentional later change to a shared target is OK.
        if self.lifecycle != "Реализовано" or self.state.get("certify", {}).get("verdict") != "pass" or not self.sync_intact():
            return False
        base = self.branch["base_commit"]
        relative = f"openspec/changes/{self.name}"
        tracked = git_output(self.root, "ls-tree", "-r", "--name-only", base, "--", relative).splitlines()
        if not any(row.endswith(b"/.mspx-state.json") for row in tracked):
            return False
        if git_output(self.root, "diff", "--name-only", base, "--", relative).strip():
            return False
        extra = git_output(self.root, "ls-files", "--others", "--exclude-standard", "-z", "--", relative)
        local = {relative + "/.mspx.lock", relative + "/.mspx-archive.json"}
        return all(path in local or path.startswith(relative + "/.work/")
                   for path in os.fsdecode(extra).split("\0") if path)

    def effective_status(self, checks):
        if not self.has_change or not self.lifecycle:
            return None
        if "sync" in self.state:
            if checks["certify"] == "pass" and self.lifecycle == "Реализовано":
                return self.lifecycle
            return "Применено, не сертифицировано"
        if checks["review"] == "fail" or self.lifecycle == "Заблокировано":
            return "Заблокировано"
        if checks["review"] == "pass" and self.lifecycle in ("На согласовании", "Согласовано", "В реализации"):
            if checks["approval"] == "pass":
                return "В реализации" if self.lifecycle == "В реализации" else "Согласовано"
            return "На согласовании"
        return "Черновик"

    def summary_sources(self):
        # A later stage must not make unrelated, already written sections stale.
        base = self.summary_base
        cases = key(base, self.review_input)
        deployment = key(base, self.code_roots, self.design_hash, self.tasks_hash)
        questions = key(cases, deployment, self.report_hash("review"), self.state.get("approve", {}).get("basis"))
        return dict(intro=base, behavior=base, diagram=base, comparison=base, artifacts=base,
                    cases=cases, deployment=deployment, questions=questions)

    def summary_status(self):
        try:
            data = optional(child(self.change, "summary.md"))
            receipt = self.state.get("summary", {})
            ensure(isinstance(receipt, dict) and isinstance(receipt.get("sources", {}), dict),
                   "Invalid summary receipt in .mspx-state.json")
        except (Blocked, OSError) as exc:
            return dict(state="invalid", reason=str(exc), token=None, pending=[])
        content = digest(data)
        sources = self.summary_sources()
        saved = receipt.get("sources", {}) if data.strip() else {}
        pending = [field for field in sources if saved.get(field) != sources[field]]
        if not data.strip():
            state = "missing"
        elif receipt.get("sha256") != content:
            state = "edited"
        elif "sync" in self.state or "sync_ticket" in self.state:
            state, pending = "frozen", []
        elif any(field in saved for field in pending):
            state = "stale"
        elif pending or not self.has_change:
            state = "draft"
        else:
            state = "current"
        # The test-plan preflight deliberately omits design/tasks. Only a full
        # snapshot can issue a token for edits to a document spanning all stages.
        token = None if self.preparing_plan else key(sources, content, receipt)
        return dict(state=state, pending=pending, sha256=content, token=token)

    def patch_summary(self, token, patch, reconcile):
        ensure(self.has_proposal or self.has_change, "Prepare proposal.md before starting summary.md")
        ensure(self.branch["role"] in ("feature", "release") and
               "sync" not in self.state and "sync_ticket" not in self.state,
               "Update summary.md in the owning branch before sync")
        status = self.summary_status()
        ensure(status["token"] == token, "Summary or sources changed. Reread status and summary.md")
        ensure(status["state"] != "edited" or reconcile,
               "Reconcile manual changes in summary.md before patching with --reconcile")
        path = child(self.change, "summary.md")
        previous = optional(path)
        ensure(digest(previous) == status["sha256"], "Summary changed during preparation")
        text, fields = change_summary.render(patch, previous.decode("utf-8-sig").replace("\r\n", "\n"),
                                             self.change, self.specs, self.change_text)
        # Re-read the inputs after projecting the change. A patch only vouches for
        # fields its author supplied, even if other sections also need updating.
        self.inputs()
        ensure(self.summary_status()["token"] == token, "Summary or sources changed during preparation")
        content = text.encode("utf-8")
        saved = self.state.get("summary", {}).get("sources", {})
        sources = {k: v for k, v in saved.items() if k in fields}
        current = self.summary_sources()
        sources.update({k: current[k] for k in patch})
        receipt = dict(sources=sources, sha256=digest(content))
        if status["sha256"] != receipt["sha256"]:
            out = tempfile.NamedTemporaryFile(dir=self.change, delete=False, prefix=".mspx-write-")
            temp = Path(out.name)
            try:
                with out:
                    out.write(content)
                ensure(digest(optional(child(self.change, "summary.md"))) == status["sha256"],
                       "Summary changed during preparation")
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)
        if self.state.get("summary") != receipt or self.saved_trail != self.state["trail"]:
            self.state["summary"] = receipt
            write_json(self.state_file, self.state)
        return self.snapshot()

    def summary_body(self, previous):
        status = self.status()
        ensure(status["branch_role"] == "feature" and status["next"] in PR_STEPS,
               "Complete feature planning before preparing the PR")
        summary = status["summary"]
        data = optional(child(self.change, "summary.md"))
        ensure(summary["state"] == "current" and summary["sha256"] == digest(data),
               f"Refresh the pending sections of summary.md with /mspx-continue {self.name} before preparing the PR")
        return dict(body=change_summary.pr_body(self.name, data.decode("utf-8"), previous))

    def snapshot(self, *, preparation=False):
        checks = self.checks()
        checks.update(sync="missing", verify="missing", certify="missing")
        role = self.branch["role"]
        prior = self.state.get("sync")
        reason = self.branch.get("reason", "")
        if prior:
            checks.update(prior.get("checks", {}))
            checks["sync"] = "pass" if self.sync_intact() else "stale"
            if self.uses_test_plan and self.state.get("test-plan", {}).get("sha256") != self.test_plan_hash:
                checks["test_plan"] = "stale"
        summary = self.summary_status()
        red = self.needs_red()
        # A receipt lets preparation skip code reads. The documents that led
        # to it can still be missing or stale, so route those steps first.
        resume = preparation and bool(prior or self.state.get("green-tests") or self.state.get("red-tests"))
        if red and not resume:
            checks["feature_pr"] = self.result("feature-pr", self.feature_input())
            checks["red_tests"] = self.red_status()
            checks["green_tests"] = "missing"
            if self.state.get("green-tests"):
                checks["green_tests"] = (self.result("green-tests", self.green_input())
                                         if checks["red_tests"] == "pass" else "stale")
        if self.dependency_blockers:
            checks.update(review="blocked", approval="blocked")
            step = "resolve-inputs"
            reason = "Resolve incompatible review inputs"
        elif role not in ("feature", "release", "rollover"):
            step = "use-original-version" if role == "unassigned" else "switch-branch"
        elif role == "rollover":
            step = "archive" if self.rollover_ready() else "inspect-sync"
            checks["certify"] = "pass" if step == "archive" else "stale"
        elif "sync_ticket" in self.state:
            step = "recover-sync" if role == "release" else "switch-branch"
        elif not prior and not self.has_proposal:
            step = "proposal"
        elif not prior and not self.has_change:
            step = "change"
        elif not prior and checks["test_plan"] not in ("pass", "legacy"):
            step = "test-plan"
        elif not prior and (checks["review"] != "pass" or self.lifecycle not in
                            ("На согласовании", "Согласовано", "В реализации")):
            step = "review"
        elif not prior and checks["approval"] != "pass":
            step = "approval"
        elif not prior and self.route == "implementation" and checks["design"] != "pass":
            step = "design"
        elif not prior and checks["tasks"] != "pass":
            step = "tasks"
        elif resume:
            return dict(change=self.name, schema=self.schema, route=self.route, next="continue",
                        checks=checks, code_roots=self.code_roots, test_bases=self.test_bases,
                        summary=summary, branch_role=role,
                        reason="Preparation complete. Run /mspx-continue for a full implementation check.")
        elif role == "feature":
            if not red or checks["feature_pr"] != "pass" or summary["state"] != "current":
                step = "feature-pr"
            elif checks["red_tests"] != "pass":
                step = "red-tests"
            elif not all(self.checkboxes) or self.state.get("apply_started") != self.state["red-tests"]["inputs"]:
                step = "apply"
            elif checks["green_tests"] != "pass":
                step = "green-tests"
            else:
                step = "wait-merge"
        elif prior and checks["sync"] == "stale":
            step, reason = "inspect-sync", "Modified package or journal after sync"
            if self.uses_test_plan and self.tasks:
                try:
                    change_test_plan.check_tasks(self.tasks, self.state.get("test-plan", {}).get("checks", {}))
                except ValueError as exc:
                    checks["tasks"] = "stale"
                    reason = str(exc)
        elif not self.branch["plan_ready"] or self.name not in self.branch["order"]:
            step = "release-plan"
        else:
            receipts, complete, issue = self.release_progress()
            if issue:
                step, reason = "inspect-sync", issue
            elif not prior:
                order = self.branch["order"]
                preceding = order[:order.index(self.name)]
                step = "sync" if all(n in receipts for n in preceding) else "wait-sync"
            elif not complete:
                step = "wait-release-sync"
            elif not all(self.committed_receipt(n, receipt) for n, receipt in receipts.items()):
                step = "commit-sync"
            elif red and checks["red_tests"] != "pass":
                step = "red-tests"
            elif self.route == "implementation" and (not self.checkboxes or not all(self.checkboxes)
                    or red and self.state.get("apply_started") != self.state["red-tests"]["inputs"]):
                step = "apply"
            elif red and checks["green_tests"] != "pass":
                step = "green-tests"
            else:
                vi = self.verify_input(receipts)
                # Keep a complete pre-upgrade certificate only if its wider
                # factory fingerprint still proves the same external sources.
                if (self.uses_test_plan and self.state.get("certify", {}).get("verdict") == "pass"
                        and self.state.get("verify", {}).get("checked_input") != vi):
                    older = self.verify_input(receipts, legacy=True)
                    if older != vi and self.certification_result(older)[0] == "pass":
                        vi = older
                checks["verify"] = self.result("verify", key(vi, self.report_hash("verify")))
                checks["certify"], certification_reason = self.certification_result(vi)
                if checks["certify"] == "pass" and self.state["certify"].get("formula") == 5:
                    try:
                        release_scope.reconcile(self)
                    except (ValueError, yaml.YAMLError) as exc:
                        checks["certify"], certification_reason = "stale", str(exc)
                if self.uses_test_plan:
                    try:
                        self.check_published_plan(receipts)
                        if checks["verify"] in ("pass", "na"):
                            report = optional(child(self.change, REPORT["verify"]))
                            bound_report_body(report, "verify", vi)
                    except (ValueError, yaml.YAMLError) as exc:
                        if self.published_checks is None:
                            checks["test_plan"] = "stale"
                        if checks["verify"] in ("pass", "na"):
                            checks["verify"] = "stale"
                        if checks["certify"] != "missing":
                            checks["certify"] = "stale"
                        reason = f"Repeat verification: {exc}"
                if checks["verify"] not in ("pass", "na"):
                    step = "verify"
                    if checks["verify"] == "stale" and not reason:
                        reason = "Verification inputs changed. Repeat verification."
                        if certification_reason:
                            reason += " " + certification_reason
                elif checks["certify"] == "pass" and self.lifecycle == "Реализовано":
                    step = "release-complete"
                else:
                    step = "certify"
                    if certification_reason:
                        reason = certification_reason
        if step == "red-tests" and checks["red_tests"] == "stale":
            reason = "The RED suite, plan or baseline changed. Restore the original evidence or rerun on pre-apply code."
        ticket = self.state.get("review_ticket")
        attempt = ({"state": "in-progress" if ticket == self.review_input else "stale",
                    "started_at": self.state.get("review_started_at"), "inputs": ticket}
                   if ticket else None)
        current = "Заблокировано" if self.dependency_blockers else self.effective_status(checks)
        last_review = self.state.get("review")
        blockers = []
        if current == "Заблокировано":
            blockers = self.header_blockers
            if last_review and last_review["verdict"] == "fail" and last_review.get("blockers"):
                blockers = last_review["blockers"]
        route = self.route_run
        if prior or "sync_ticket" in self.state:
            # After publication the baseline has changed by design. Check the
            # immutable audit via the transaction/receipt instead of re-routing.
            route = dict(file=route["file"], sha256=route["sha256"], state="archived")
        elif self.state.get("review_format") not in ROUTED and checks["review"] == "pass":
            route = dict(file=route["file"], state="legacy")
        plan = self.state.get("test-plan", {}).get("checks", {})
        if self.published_checks is not None:
            plan = {k: v.level for k, v in self.published_checks.items()}
        pr_stage = role == "feature" and step in PR_STEPS
        return dict(change=self.name, schema=self.schema, route=self.route, next=step, checks=checks,
                    summary=summary, pr_ready=pr_stage and summary["state"] == "current",
                    feature_pr=self.state.get("feature-pr", {}).get("basis"),
                    route_run=route, test_bases=self.test_bases, trail=self.state["trail"],
                    artifacts={"proposal": self.has_proposal, "change": self.has_change,
                               "test_plan": bool(self.test_plan_text.strip()), "summary": summary["state"] not in ("missing", "invalid")},
                    test_plan=plan if checks["test_plan"] == "pass" else {},
                    test_plan_debt=self.plan_debt,
                    coverage=(COVERAGE if checks["test_plan"] == checks["review"] == "pass"
                              and not self.dependency_blockers and "sync_ticket" not in self.state
                              and (not prior or self.published_checks is not None) else None),
                    coverage_note=COVERAGE_NOTE if self.uses_test_plan else None,
                    certified_revisions=self.state.get("certify", {}).get("code_revisions", []),
                    status=current, header_status=self.lifecycle,
                    blockers=self.dependency_blockers or blockers,
                    warnings=self.dependency_warnings + self.state.get("verify", {}).get("test_warnings", []),
                    review={"last_completed": last_review, "attempt": attempt},
                    report_inputs={event: self.state[event + "_ticket"] for event in ("review", "verify")
                                   if event + "_ticket" in self.state},
                    release=self.branch["owner"], branch=self.branch.get("branch"),
                    branch_role=role, reason=reason, approval_basis=(
                        self.state.get("approve", {}).get("basis") if checks["approval"] == "pass" else None),
                    code_roots=self.code_roots, tasks_complete=sum(self.checkboxes), tasks_total=len(self.checkboxes))

    def status(self, *, preparation=False):
        self.load()
        if self.schema != SCHEMA:
            return dict(change=self.name, schema=self.schema, next="use-original-version",
                        message="No explicit v4 schema; use the original workflow of this package")
        registry = release.registry(self.root)
        if registry and registry.get("extension") != 5:
            if not preparation and self.state.get("certify", {}).get("verdict") == "pass" and self.ready_for_rollover():
                return dict(self.preserved, drift=drift.cached(self.root))
            return dict(change=self.name, schema=self.schema, next="use-original-version",
                        message="Finish the current release with its original MasterSpec version",
                        drift=drift.cached(self.root))
        self.inputs(strict=False)
        return dict(self.snapshot(preparation=preparation), drift=drift.cached(self.root))

    def use_review_format(self):
        if self.state.get("review_format") not in ROUTED:
            self.state["review_format"] = PLAN_FORMAT
            self.inputs()

    def coverage(self, *, include_test_plan=False):
        """Check the same projected trees at preflight, review and sync."""
        from case_index import CaseIndex, case_ledger, check_changes
        from norm_coverage import check_coverage, coverage_keys
        ensure("sync" not in self.state and "sync_ticket" not in self.state,
               "Check change coverage before synchronization")
        draft, _, before, after = checked_review_plan(self.change, self.specs, expected_change=self.change_text,
                                                      full_snapshot=True)
        ensure({name: digest(data) for name, data in draft.items()} == self.draft_hashes and
               review_files_match(self.master_files, before, after), "Inputs changed during review; begin again")
        completeness = release_scope.assessment(self, before, after)
        errors = self.route_run["errors"].copy() + completeness["errors"]
        warnings = completeness["debt"].copy()
        bindings = {}
        if not self.uses_test_plan:
            errors.extend(check_coverage(before, after, self.route_text))
        else:
            errors.extend(check_changes(before, after, self.route_text, plan=True))
            if include_test_plan:
                try:
                    checks = change_test_plan.parse(self.test_plan_text)
                    errors.extend(change_test_plan.reference_errors(
                        checks, self.change_text, before, after, self.route_text, warnings=warnings))
                except ValueError as exc:
                    errors.append(str(exc))
                if not errors:
                    bindings = {
                        "cases": case_ledger(CaseIndex(before, plan=True), CaseIndex(after, plan=True)),
                        "norms": {p: norm_revision(data) for p, data in after.items()
                                  if p.endswith(".md") and Path(p).name.startswith(NORM_PREFIXES)
                                  and (p in self.plan_sources or before.get(p) != data)},
                    }
        assessed = self.uses_test_plan and include_test_plan
        return dict(route_run=self.route_run, affected_scenarios=completeness["affected"],
                    evidence_scenarios=completeness["evidence_scenarios"],
                    coverage_debt=completeness["debt"], clauses=coverage_keys(before, after, legacy=not self.uses_test_plan),
                    coverage=COVERAGE if assessed and not errors else None,
                    coverage_note=COVERAGE_NOTE if assessed else None, plan_bindings=bindings,
                    warnings=list(dict.fromkeys(warnings)), errors=list(dict.fromkeys(errors)))

    def reviewed_plan(self):
        assessment = self.coverage(include_test_plan=self.uses_test_plan)
        errors = assessment["errors"]
        ensure(not errors, "Change coverage blocked:\n" + "\n".join(errors))
        return assessment["plan_bindings"]

    def begin(self, event):
        if event == "red-tests":
            self.begin_red()
        elif event == "review":
            ensure(self.branch["role"] in ("feature", "release") and self.has_proposal and self.has_change and
                   "sync" not in self.state and "sync_ticket" not in self.state,
                   "Review requires a prepared package in its feature or owning release branch before sync")
            self.use_review_format()
            ensure(self.plan_result() in ("pass", "legacy"),
                   "Prepare the current test-plan.md with /mspx-test-plan before review")
            if self.test_bases is None:
                self.test_bases = test_links.capture_bases(self.root, self.code_roots, self.branch["base_commit"])
            self.state["test_bases"] = self.test_bases
            if self.state.get("review_ticket") != self.review_input or not self.state.get("review_started_at"):
                self.state["review_started_at"] = datetime.now(timezone.utc).isoformat()
            self.state["review_ticket"] = self.review_input
            if self.lifecycle in ("На согласовании", "Согласовано", "В реализации"):
                self.set_lifecycle("Черновик", blockers=[])
        else:
            self.require("verify", self.snapshot())
            self.state["verify_ticket"] = self.verify_input()
            self.state.pop("certify", None)
            if self.lifecycle == "Реализовано":
                self.set_lifecycle("Применено, не сертифицировано")
            self.state.pop(event, None)

    def require(self, action, status):
        allowed = {"plan": ("design", "tasks", "release-plan", *PR_STEPS),
                   "apply": ("apply", "green-tests", "wait-merge", "verify"),
                   "verify": ("verify", "certify", "release-complete"),
                   "sync": ("sync",), "certify": ("certify",), "archive": ("archive",)}
        ensure(status["next"] in allowed[action] and (action != "apply" or self.route == "implementation"),
               f"Cannot {action}: next={status['next']}. {status.get('reason', '')}")
        if action == "plan":
            ensure("sync" not in self.state, "Package already synchronized")
            ensure(status["checks"]["test_plan"] in ("pass", "legacy"), "Run /mspx-test-plan before changing the implementation plan")

    def gate(self, action):
        s = self.snapshot()
        if (action == "certify" and s["next"] == "verify" and self.route == "implementation"
                and self.state.get("verify_ticket") and child(self.change, REPORT["verify"]).is_file()):
            # Surface the current failed report's facet without granting a
            # certificate or consuming the outstanding verification ticket.
            if self.state["verify_ticket"] == self.verify_input():
                self.check_layer("code", release_scope.assessment(self))
        self.require(action, s)
        if action == "apply" and self.needs_red():
            ensure(s["checks"]["red_tests"] == "pass", "Run /mspx-red-tests before apply")
            self.state["apply_started"] = self.state["red-tests"]["inputs"]
            if self.branch["role"] == "feature":
                self.set_lifecycle("В реализации")
            s = self.snapshot()
        if action == "sync":
            self.check_other_transactions()
            if self.uses_test_plan:
                # A preceding publication may have changed what this package
                # projects. Recheck before reserving any writes, even for an
                # approval recorded by an earlier version of this extension.
                ensure(self.reviewed_plan() == self.state["review"].get("plan_bindings", {}),
                       "Plan bindings changed after review. Review the current plan before sync.")
                change_test_plan.check_tasks(self.tasks, change_test_plan.parse(self.test_plan_text))
            baseline = git_output(self.root, "rev-parse", "--verify", "HEAD").decode("ascii").strip()
            receipts = self.release_progress()[0]
            ensure(all(self.committed_receipt(n, r) for n, r in receipts.items()),
                   "Commit the preceding synchronized package and its normative changes first")
            allowed = self.possible_targets(set(self.operations()))
            dirty = dirty_specs(self.root)
            ensure(not (dirty & allowed), "Commit or resolve existing target edits before sync")
            required = {"openspec/specs/" + p for p in allowed if p in self.master_files}
            tracked = {os.fsdecode(p) for p in git_output(self.root, "ls-files", "-z", "--", "openspec/specs").split(b"\0")}
            ensure(required <= tracked, "Existing sync targets must be tracked in the Git baseline")
            self.state["sync_ticket"] = {"subject": self.sync_subject(), "files": self.master_files, "checks": s["checks"],
                                         "baseline_sha": baseline, "status": self.lifecycle,
                                         "allowed": sorted(allowed), "dirty": sorted(dirty)}
        if action in ("verify", "certify"):
            completeness = release_scope.assessment(self)
            s.update(affected_scenarios=completeness["affected"], coverage_debt=completeness["debt"],
                     evidence_scenarios=completeness["evidence_scenarios"])
            ensure(not completeness["errors"], "Release coverage blocked:\n" + "\n".join(completeness["errors"]))
        if action == "certify":
            s["reconciliation_debt"] = release_scope.reconcile(self, completeness)
            s["drift"] = drift.check(self)
            self.state["certify_ticket"] = key(self.verify_input(), self.report_hash("verify"), self.certification_basis())
        return dict(s, next_action=action)

    def check_layer(self, layer, completeness):
        args = [self.specs, "--layer", layer, "--affected", json.dumps(completeness["affected"])]
        if layer == "code":
            args.extend(["--evidence-affected", json.dumps(completeness["evidence_scenarios"])])
            args.extend(["--project", self.root, "--verify-report", child(self.change, REPORT["verify"])])
            args.extend("--code-root=" + root for root in self.code_roots)
        self.validate("check-operational-envelope.py", args)

    def certify(self, verdict):
        ensure(verdict in ("pass", "partial"), "Certification verdict must be pass or partial")
        self.require("certify", self.snapshot())
        vi = self.verify_input()
        ensure(self.state.get("certify_ticket") == key(vi, self.report_hash("verify"), self.certification_basis()), "Open the certification gate again")
        report = optional(child(self.change, REPORT["certify"])).decode("utf-8-sig")
        cert = re.findall(r"(?im)^certification:[ \t]*(full|partial)[ \t]*\r?$", report)
        ensure([s.lower() for s in cert] == ["full" if verdict == "pass" else "partial"]
               and re.search(r"(?im)^EVIDENCE:[ \t]*\S", report), "Certification report needs its matching verdict and EVIDENCE")
        layers = ["req"]
        if self.route == "implementation" or child(self.specs, "02-specifications").is_dir():
            layers.append("spec")
        if self.route == "implementation":
            layers.append("code")
        revisions = []
        if verdict == "pass":
            if self.needs_red():
                self.require_committed_red()
            completeness = release_scope.assessment(self)
            ensure(not completeness["errors"], "Release coverage blocked:\n" + "\n".join(completeness["errors"]))
            for layer in layers:
                self.check_layer(layer, completeness)
            self.inputs()
            vi = self.verify_input()
            ensure(self.state["certify_ticket"] == key(vi, self.report_hash("verify"), self.certification_basis()),
                   "Certification inputs changed during validation")
            revisions = self.committed_code_revisions()
            completeness["reconciliation_debt"] = release_scope.reconcile(self, completeness)
        drift_receipt = drift.certify(self, revisions) if verdict == "pass" else None
        fingerprint = key(vi, self.report_hash("verify"), self.report_hash("certify"), self.certification_basis(), revisions)
        if drift_receipt is not None:
            fingerprint = key(fingerprint, drift_receipt)
        self.set_lifecycle("Реализовано" if verdict == "pass" else "Применено, не сертифицировано")
        self.stamp("certify", fingerprint, verdict, formula=5, layers=layers,
                   drift=drift_receipt, code_revisions=revisions,
                   coverage=completeness if verdict == "pass" else None,
                   passports={p: self.master_files[p] for p in self.passports})
        del self.state["certify_ticket"]

    def validate(self, script, args):
        result = subprocess.run([sys.executable, SCRIPTS / script, *args], capture_output=True,
                                env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        ensure(result.returncode == 0, (result.stdout + result.stderr).decode(errors="replace"))
        return result.stdout.decode("utf-8")

    def record(self, event, verdict, basis):
        # Reject an exhausted clock before changing the lifecycle in change.md.
        limit = datetime.max.replace(tzinfo=timezone.utc).isoformat()
        ensure(all(e["at"] != limit for e in self.state["trail"] if e["source"] == "record"), TRAIL_ERROR)
        ensure(self.branch["role"] in ("feature", "release"), "Switch to the package's feature or owning release branch")
        ensure(event in ("review", "verify", "sync", "certify") or verdict == "pass", f"Invalid verdict for {event}")
        ensure("sync" not in self.state or event in ("red-tests", "verify", "certify"), "Package already synchronized")
        ensure("sync_ticket" not in self.state or event == "sync", "Pending sync transaction")
        rr = key(self.review_input, self.report_hash("review"))
        if event == "test-plan":
            ensure(self.has_proposal and self.has_change, "Prepare proposal.md and change.md before the test plan")
            self.use_review_format()
            ensure(self.uses_test_plan, "A package started on 4.1 keeps its original route without a test plan")
            if self.test_bases is None and ("review" in self.state or "review_ticket" in self.state):
                self.test_bases = test_links.capture_bases(self.root, self.code_roots, self.branch["base_commit"])
                self.state["test_bases"] = self.test_bases
            checks = change_test_plan.parse(self.test_plan_text)
            errors = change_test_plan.route_errors(checks, self.route_text)
            ensure(not errors, "\n".join(errors))
            levels = {name: row.level for name, row in checks.items()}
            if self.result(event, self.review_input) == "pass":
                if self.state[event].get("checks") == levels:
                    # A no-op on an already approved package must report its
                    # real downstream status, not suggest redoing design/tasks.
                    if self.result("approve", rr) == "pass":
                        self.load()
                        self.inputs()
                    return
                # The bytes match, but review and consent covered fewer rows.
                if "review" in self.state:
                    self.state.setdefault("review_history", []).append(self.state.pop("review"))
                for field in ("approve", "review_ticket", "review_started_at"):
                    self.state.pop(field, None)
            self.stamp(event, self.review_input, sha256=self.test_plan_hash, checks=levels)
            return
        s = self.snapshot()
        if event == "feature-pr":
            ensure(s["next"] == "feature-pr" and s["pr_ready"] and self.needs_red() and basis.strip(),
                   "Record the open implementation PR with --basis after refreshing summary.md")
            self.stamp(event, self.feature_input(), basis=basis.strip())
        elif event == "red-tests":
            ensure(s["next"] == "red-tests", "RED requires a prepared implementation package")
            self.record_red()
        elif event in ("review", "verify"):
            ticket = event + "_ticket"
            expected = self.review_input if event == "review" else self.verify_input()
            ensure(self.state.get(ticket) == expected, "Inputs changed or begin missing; inspect git status --porcelain "
                   "--untracked-files=all and direct generated test output outside code roots before retrying")
            ensure(event != "review" or self.state.get("review_format") in ROUTED,
                   "Reopen the legacy review with begin review and check the current inputs")
            ensure(event != "review" or s["checks"]["test_plan"] in ("pass", "legacy"), "Missing or stale test-plan.md")
            report = child(self.change, REPORT[event])
            document = optional(report)
            ensure(document.strip() and (verdict in ("pass", "fail") or event == "verify" and verdict == "na"), "Invalid report verdict")
            body = bound_report_body(document, event, expected)
            report_hash = digest(document)
            if event == "review":
                ready = re.findall(r"(?im)^\s*[-*]?\s*cascade_ready:[ \t]*([^\r\n]+)", body)
                required = "yes" if verdict == "pass" else "no"
                ensure([v.strip().lower() for v in ready] == [required], f"Expected a single cascade_ready: {required}")
                audit = json.loads(self.validate("check-verify-report.py", [report, "--require-findings", "--json"]))
                ensure(audit["report_sha256"] == report_hash, "Review report changed during validation; retry")
                blockers = audit["blockers"]
                bindings = {}
                if verdict == "pass":
                    ensure(not blockers, "Review reports active blockers")
                    bindings = self.reviewed_plan()
                ensure(self.lifecycle in ("Черновик", "Заблокировано", "На согласовании", "Согласовано", "В реализации"),
                       "Invalid pre-sync change status")
                if verdict == "fail" and not blockers:
                    blockers = [" ".join(basis.split()) or "См. verify-report.md (cascade_ready: no)"]
            else:
                self.require("verify", s)
                lines = re.findall(r"(?im)^VERDICT:[ \t]*(PASS|FAIL|N/A)[ \t]*\r?$", body)
                ensure([v.upper() for v in lines] == [{"pass":"PASS", "fail":"FAIL", "na":"N/A"}[verdict]],
                       "Verification report verdict mismatch")
                ensure(verdict == "fail" or re.search(r"(?im)^EVIDENCE:[ \t]*\S", body),
                       "PASS or N/A requires a recorded EVIDENCE line")
                ensure(verdict != "na" or self.may_skip_code(), "Code reconciliation applies; provide checked evidence")
                if self.uses_test_plan and verdict != "fail":
                    self.check_published_plan()
                warnings = []
                if verdict == "pass" and self.route == "implementation":
                    self.check_layer("code", release_scope.assessment(self))
                if verdict == "pass" and self.test_bases is not None:
                    errors = test_links.check(self.root, self.code_roots, self.test_bases, warnings=warnings)
                    ensure(not errors, "Test coverage blocked:\n" + "\n".join(errors))
            self.inputs()
            current = self.review_input if event == "review" else self.verify_input()
            ensure(current == expected, f"Inputs changed during {event}; begin again and repeat the checks")
            ensure(self.report_hash(event) == report_hash, f"{REPORT[event]} changed during validation; retry")
            if event == "review":
                self.set_lifecycle("На согласовании" if verdict == "pass" else "Заблокировано", blockers=blockers)
                self.state.pop("approve", None)
                if "review" in self.state:
                    self.state.setdefault("review_history", []).append(self.state["review"])
                self.stamp(event, key(expected, report_hash), verdict, checked_input=expected,
                           report_sha256=report_hash, blockers=blockers,
                           started_at=self.state.pop("review_started_at", None),
                           **({"plan_bindings": bindings} if bindings else {}))
            else:
                self.state.pop("certify", None)
                self.stamp(event, key(expected, report_hash), verdict, checked_input=expected,
                           report_sha256=report_hash, test_warnings=warnings)
            del self.state[ticket]
        elif event == "approve":
            ensure(s["checks"]["test_plan"] in ("pass", "legacy") and s["checks"]["review"] == "pass" and basis.strip(),
                   "Fresh review of change and test-plan.md and human consent basis required")
            ensure(self.lifecycle in ("На согласовании", "Согласовано", "В реализации"),
                   "Change is not ready for approval")
            self.set_lifecycle("Согласовано")
            self.stamp(event, rr, basis=basis.strip())
        elif event in ("design", "tasks"):
            self.require("plan", s)
            ensure(optional(child(self.change, REPORT[event])).strip(), "Missing planning artifact")
            if event == "design":
                ensure(self.route == "implementation", "Design belongs to implementation packages")
                self.stamp(event, key(rr, self.plan_roots(), self.design_hash))
            else:
                ensure((self.route == "spec-only" or s["checks"]["design"] == "pass") and self.checkboxes, "Current design and numbered tasks required")
                if self.uses_test_plan:
                    change_test_plan.check_tasks(self.tasks, change_test_plan.parse(self.test_plan_text))
                self.stamp(event, key(rr, self.plan_roots(), self.design_hash, self.tasks_hash))
        elif event == "sync":
            ticket = self.state.get("sync_ticket")
            if self.uses_test_plan and ticket:
                change_test_plan.check_tasks(self.tasks, change_test_plan.parse(self.test_plan_text))
            ensure(self.branch["role"] == "release" and self.branch["plan_ready"] and verdict == "pass",
                   "Sync records a complete planned publication on the owning release; certification follows separately")
            ensure(ticket and ticket["subject"] == self.sync_subject(), "Missing sync gate or changed sync inputs")
            sha, before, targets = self.receipt(ticket)
            self.set_lifecycle("Применено, не сертифицировано")
            passports = {p: self.passports[p][0] for p in targets if p in self.passports}
            self.stamp(event, key(self.sync_subject(), self.sync_evidence()), release=self.branch["owner"],
                       baseline_sha=sha, before=before, targets=targets, checks=ticket["checks"],
                       audit=self.sync_evidence(), passports=passports)
            del self.state["sync_ticket"]
        elif event == "certify":
            self.certify(verdict)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    verbs = parser.add_subparsers(dest="verb", required=True)
    for verb in ("new", "status", "summary", "coverage", "begin", "gate", "record",
                 "green-tests", "abort-sync", "code-roots"):
        p = verbs.add_parser(verb)
        if verb == "status":
            p.add_argument("change", nargs="?")
            p.add_argument("--preparation", action="store_true", help="do not inspect the implementation")
        else:
            p.add_argument("change")
        if verb == "new":
            p.add_argument("--route", choices=ROUTES, default="spec-only")
        if verb == "coverage":
            p.add_argument("--test-plan", action="store_true", help="also check the change plan against the projection")
        if verb == "summary":
            action = p.add_mutually_exclusive_group(required=True)
            action.add_argument("--patch", metavar="TOKEN", help="update named Markdown fragments from UTF-8 JSON on stdin")
            p.add_argument("--reconcile", action="store_true", help="manual summary edits have been checked")
            action.add_argument("--pr-body", action="store_true", help="return the current summary as a PR block")
            action.add_argument("--update-pr", action="store_true", help="update the PR description read from stdin")
        if verb in ("new", "code-roots"):
            p.add_argument("--code-root", action="append", required=(verb == "code-roots"))
        if verb == "begin":
            p.add_argument("event", choices=("review", "red-tests", "verify"))
        if verb == "gate":
            p.add_argument("action", choices=("plan", "apply", "verify", "sync", "archive", "certify"))
        if verb == "record":
            p.add_argument("event", choices=(*REPORT, "approve", "feature-pr", "red-tests"))
            p.add_argument("--verdict", choices=("pass", "fail", "partial", "na"), default="pass")
            p.add_argument("--basis", default="")
    drift.add_parser(verbs)
    args = parser.parse_args(argv)
    try:
        if args.verb == "drift":
            return drift.run(args)
        if args.verb == "status" and args.change is None:
            root = args.root.resolve(strict=True)
            print(json.dumps(dict(drift=drift.cached(root), changes=sorted(release.changes(root))),
                             ensure_ascii=True, indent=2))
            return 0
        flow = Workflow(args.root, args.change)
        if args.verb == "new":
            result = flow.new(args.route, args.code_root)
        elif args.verb == "status":
            result = flow.status(preparation=args.preparation)
        elif args.verb == "summary":
            text = "" if args.pr_body else sys.stdin.buffer.read().decode("utf-8-sig")
            if args.patch is None:
                ensure(not args.reconcile, "Use --reconcile with --patch only")
                result = flow.summary_body(text)
            else:
                ensure(flow.change.is_dir(), "Unknown change")
                release.require_current(release.registry(flow.root))
                with exclusive(flow.change):
                    flow.load()
                    ensure(flow.schema == SCHEMA, "Unknown change or incompatible schema")
                    flow.inputs()
                    result = flow.patch_summary(args.patch, json.loads(text), args.reconcile)
        elif args.verb == "coverage":
            flow.load(preparing_plan=True)
            ensure(flow.schema == SCHEMA, "Unknown change or incompatible schema")
            flow.inputs()
            flow.use_review_format()
            result = flow.coverage(include_test_plan=args.test_plan)
            if result["errors"]:
                print(json.dumps(result, ensure_ascii=True, indent=2), file=sys.stderr)
                return 1
        else:
            ensure(flow.change.is_dir() and flow.read_meta().get("schema") == SCHEMA,
                   "Unknown change or incompatible schema; run status")
            release.require_current(release.registry(flow.root))
            reserving = args.verb == "gate" and args.action in ("sync", "certify")
            guard = exclusive(flow.change.parent, ".mspx-sync.lock") if reserving else nullcontext()
            with guard, exclusive(flow.change):
                flow.load(preparing_plan=args.verb == "record" and args.event == "test-plan")
                ensure(flow.schema == SCHEMA, "Change schema changed")
                flow.inputs()
                green_result = None
                if args.verb == "green-tests":
                    green_result = flow.run_green()
                elif args.verb == "begin":
                    flow.begin(args.event)
                elif args.verb == "record":
                    flow.record(args.event, args.verdict, args.basis)
                elif args.verb == "code-roots":
                    flow.configure_roots(args.code_root)
                elif args.verb == "abort-sync":
                    flow.abort_sync()
                if args.verb == "gate":
                    result = flow.gate(args.action)
                else:
                    result = flow.snapshot()
                    if args.verb == "record" and args.event == "certify":
                        result["drift"] = drift.cached(flow.root)
                    if green_result is not None:
                        result["green_result"] = green_result
                if args.verb != "gate" or reserving or (args.action == "apply" and flow.needs_red()):
                    write_json(flow.state_file, flow.state)
        print(json.dumps(result, ensure_ascii=True, indent=2))
        return 0
    except (ValueError, OSError, KeyError, TypeError, yaml.YAMLError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
