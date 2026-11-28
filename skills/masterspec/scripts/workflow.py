"""Project-local state and revision gates for the MasterSpec 4 GigaCode skills."""

from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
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

import yaml


SCHEMA = "masterspec-v4"
ROUTES = ("spec-only", "implementation")
REPORT = {"review": "verify-report.md", "verify": "implementation-verification.md",
          "sync": "apply-report.md", "design": "design.md", "tasks": "tasks.md"}
SCRIPTS = Path(__file__).resolve().parent
scope_module = spec_from_file_location("mspx_scope", SCRIPTS / "check-change-scope.py")
scope = module_from_spec(scope_module)
scope_module.loader.exec_module(scope)
CHANGE_STATUS = re.compile(r"(?m)^>[ \t]*\*\*Статус\*\*:[^\n]*$".encode())
NUMBERED = re.compile(r"^##\s+\d+\.\s")
CHECKBOX = re.compile(r"^\s*[-*]\s+\[([ xX])\]\s+\S")


class Blocked(ValueError):
    pass


def ensure(value, message):
    if not value:
        raise Blocked(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def key(*parts):
    return digest(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode())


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
    active, progress_only, checks, plan = False, False, [], []
    for line in optional(path).decode("utf-8-sig").splitlines():
        if line.startswith("## "):
            active = bool(NUMBERED.match(line))
            progress_only = line.strip() in ("## Статус выполнения", "## Лог изменений")
        if progress_only or line.startswith("> **Статус**:"):
            continue
        if active:
            match = CHECKBOX.match(line)
            if match:
                checks.append(match[1].lower() == "x")
                line = line[:match.start(1)] + " " + line[match.end(1):]
        plan.append(line)
    return key(plan), checks


def git_output(root, *args):
    proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    ensure(proc.returncode == 0, proc.stderr.decode(errors="replace").strip() or "git failed")
    return proc.stdout


def git_root(root):
    ensure(Path(os.fsdecode(git_output(root, "rev-parse", "--show-toplevel")).strip()).resolve() == root,
           f"Implementation verification requires a Git working tree root: {root}")


def dirty_specs(root):
    prefix = os.fsdecode(git_output(root, "rev-parse", "--show-prefix")).rstrip("\r\n") + "openspec/specs/"
    changed = git_output(root, "status", "--porcelain", "-z", "--untracked-files=all", "--no-renames",
                         "--", "openspec/specs")
    return {os.fsdecode(row[3:]).removeprefix(prefix) for row in changed.split(b"\0") if row}


def code_revision(root, project, selected):
    git_root(root)
    exclusions = [":(exclude)openspec/**", ":(exclude).work/**"] if root == project else []
    paths = git_output(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard",
                       "--", ".", *exclusions).split(b"\0")
    result = []
    for raw in sorted(set(filter(None, paths))):
        item = child(root, *Path(os.fsdecode(raw)).parts)
        if item.is_dir():
            ensure(item in selected, f"Include nested Git working tree with --code-root: {item}")
            result.append((os.fsdecode(raw), "separate working tree"))
            continue
        result.append((os.fsdecode(raw), file_hash(item) if item.is_file() else None))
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
        self.state = {}

    def read_meta(self):
        data = yaml.safe_load(optional(self.meta).decode("utf-8-sig")) or {}
        ensure(isinstance(data, dict), "Invalid change metadata")
        return data

    def normalize_roots(self, values):
        roots = set()
        for value in values:
            path = (self.root / value).resolve(strict=True)
            git_root(path)
            try:
                portable = os.path.relpath(path, self.root)
            except ValueError:  # Separate Windows drives.
                portable = str(path)
            roots.add(Path(portable).as_posix())
        return sorted(roots)

    def new(self, route, code_roots=None):
        ensure(not code_roots or route == "implementation", "Only implementation uses code roots")
        roots = self.normalize_roots(code_roots) if code_roots else None
        config = child(self.root, "openspec", "config.yaml")
        if not config.exists():
            config = child(self.root, "openspec", "config.yml")
        data = yaml.safe_load(optional(config)) or {}
        ensure(isinstance(data, dict) and data.get("schema") == SCHEMA, "Run /mspx-init first")
        ensure(child(self.root, "openspec", "schemas", SCHEMA, "schema.yaml").is_file(),
               "Missing project schema; run /mspx-init")
        if self.change.exists():
            meta = self.read_meta()
            ensure(meta.get("schema") == SCHEMA and meta.get("mspx_route", "spec-only") == route,
                   "Existing change has different schema or route")
            result = self.status()
            ensure(roots is None or roots == result.get("code_roots"), "Different code roots; use code-roots")
            return result
        self.change.mkdir()
        try:
            metadata = {"schema": SCHEMA, "mspx_route": route}
            if roots:
                metadata["mspx_code_roots"] = roots
            self.meta.write_text(yaml.safe_dump(metadata, sort_keys=False), encoding="utf-8")
        except BaseException:
            if not self.meta.exists():
                self.change.rmdir()
            raise
        return self.status()

    def load(self):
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
            self.state = {"version": 1}
        self.code_roots = self.state.get("code_roots", meta.get("mspx_code_roots", ["."]))
        ensure(isinstance(self.code_roots, list) and self.code_roots and
               all(isinstance(p, str) and p for p in self.code_roots), "Invalid code roots")

    def configure_roots(self, values):
        ensure(self.route == "implementation" and "sync_ticket" not in self.state and
               "sync" not in self.state, "Only an active implementation change accepts code roots")
        self.code_roots = self.normalize_roots(values)
        self.state["code_roots"] = self.code_roots
        self.code = None

    def inputs(self):
        change = child(self.change, "change.md")
        canonical = optional(change)
        self.has_change = bool(canonical.strip())
        self.change_text = canonical.decode("utf-8-sig")
        header = re.split(r"(?m)^##\s", self.change_text, maxsplit=1)[0]
        statuses = re.findall(r"(?m)^>[ \t]*\*\*Статус\*\*:[ \t]*([^\r\n]+)", header)
        self.lifecycle = statuses[0].strip() if len(statuses) == 1 else None
        # Lifecycle metadata changes while the approved requirement body stays the same.
        canonical = CHANGE_STATUS.sub(b"", canonical, count=1)
        canonical = re.sub(rb"\A(---\r?\n)(.*?)(\r?\n---(?:\r?\n|$))",
                           lambda m: m[1] + re.sub(rb"(?m)^status:.*$", b"", m[2]) + m[3],
                           canonical, count=1, flags=re.S)
        proposal = optional(child(self.change, "proposal.md"))
        self.has_proposal = bool(proposal.strip())
        staged = [(p.relative_to(self.change).as_posix(), file_hash(p))
                  for p in files(child(self.change, "new"))]
        evidence = [(p, digest(v)) for p in ("import-map.json", "source-inventory.json", "import-review.md")
                    if (v := optional(child(self.change, p)))]
        self.delta = key(self.route, digest(canonical), digest(proposal), staged, evidence)
        self.master_files = {p.relative_to(self.specs).as_posix(): file_hash(p)
                             for name in ("00-masterspec-index.md", "00-glossary.md", "01-requirements",
                                          "02-specifications", "04-decisions")
                             for p in files(child(self.specs, name))}
        self.master = key(self.master_files)
        self.review_input = key(self.delta, self.master)
        self.design_hash, self.tasks_hash, self.checkboxes = None, None, []
        if self.route == "implementation":
            self.design_hash = digest(optional(child(self.change, "design.md")))
            self.tasks_hash, self.checkboxes = tasks_info(child(self.change, "tasks.md"))
        self.code = None

    def stamp(self, event, fingerprint, verdict="pass", **kwargs):
        self.state[event] = dict(inputs=fingerprint, verdict=verdict,
                                 at=datetime.now(timezone.utc).isoformat(), **kwargs)

    def result(self, event, fingerprint):
        item = self.state.get(event)
        if not item:
            return "missing"
        if item["inputs"] != fingerprint:
            return "stale"
        return item["verdict"]

    def report_hash(self, event):
        return digest(optional(child(self.change, REPORT[event])))

    def sync_evidence(self):
        return key(self.lifecycle, self.report_hash("sync"),
                   digest(optional(child(self.change, "apply-transaction.json"))))

    def operations(self):
        lines = scope.markdown_lines(self.change_text)
        return {p.as_posix(): kind for number, kind in (("2.1", "modify"), ("2.2", "add"), ("2.3", "remove"))
                for _, _, p in scope.declarations(lines, number)}

    def possible_targets(self, declared):
        """Include companions, the regenerated index and the certificate passport."""
        allowed = declared | {"00-masterspec-index.md"} | {
            name for name in self.master_files if re.fullmatch(r"01-requirements/01-system/as-[^/]+\.md", name)}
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

    def receipt(self, ticket, prior, verdict):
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
        original = prior["before"] if prior else ticket["files"]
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
            if verdict == "pass" and name in declared:
                kind = operations[name]
                ensure(old != new and (old is None) == (kind == "add") and (new is None) == (kind == "remove"),
                       f"Unfulfilled {kind} operation: {name}")
            before[name] = old
            # The generated index and the certificate-only passport are shared by all changes.
            passport = re.fullmatch(r"01-requirements/01-system/as-[^/]+\.md", name)
            if name in declared or (not passport and name != "00-masterspec-index.md"):
                tracked[name] = new
        ensure(declared <= before.keys(), "Transaction must cover the declared scope")
        ensure(before.keys() <= set(ticket["allowed"]),
               "Unexpected target outside declared scope, companions, index or passport")
        changed = {name for name in ticket["files"].keys() | self.master_files.keys()
                   if ticket["files"].get(name) != self.master_files.get(name)}
        changed.update(dirty_specs(self.root) - set(ticket["dirty"]))
        ensure(changed <= before.keys(), f"Unjournaled factory edits: {sorted(changed - before.keys())}")
        if prior:
            ensure(before == prior["before"] and sha == prior["baseline_sha"], "Transaction baseline changed")
        cert = re.findall(r"(?im)^certification:[ \t]*(full|partial|none)[ \t]*\r?$",
                          optional(child(self.change, REPORT["sync"])).decode("utf-8-sig"))
        ensure(len(cert) == 1 and cert[0].lower() in (("full",) if verdict == "pass" else ("partial", "none")),
               "Certification report does not match sync verdict")
        return sha, before, tracked

    def checks(self):
        rr = key(self.review_input, self.report_hash("review"))
        review = self.result("review", rr)
        approve = self.result("approve", rr)
        design = self.result("design", key(rr, self.code_roots, self.design_hash))
        tasks = self.result("tasks", key(rr, self.code_roots, self.design_hash, self.tasks_hash))
        return dict(review=review, approval=approve, design=design, tasks=tasks)

    def code_fingerprint(self):
        if self.code is None:
            selected = {p: (self.root / p).resolve(strict=True) for p in self.code_roots}
            self.code = key([(name, code_revision(path, self.root, selected.values()))
                             for name, path in selected.items()])
        return self.code

    def verify_input(self):
        return key(self.review_input, self.report_hash("review"), self.design_hash, self.tasks_hash,
                   self.checkboxes, self.code_fingerprint())

    def sync_subject(self, recorded_code=None):
        evidence = [self.delta, self.report_hash("review")]
        if self.route == "implementation":
            evidence.extend([self.code_roots, self.design_hash, self.tasks_hash, self.checkboxes,
                             recorded_code or self.code_fingerprint(), self.report_hash("verify")])
        return key(*evidence)

    def snapshot(self):
        checks = self.checks()
        checks["verify"] = "missing"
        # A spec-only operation must never read implementation files.
        prior = self.state.get("sync")
        if self.route == "implementation" and "verify" in self.state and not prior:
            checks["verify"] = self.result("verify", key(self.verify_input(), self.report_hash("verify")))
        if prior:
            checks = dict(prior["checks"])
            targets = {name: self.master_files.get(name) for name in prior["targets"]}
            checks["sync"] = self.result("sync", key(self.sync_subject(prior["code"]), targets, self.sync_evidence()))
        else:
            checks["sync"] = "missing"
        if "sync_ticket" in self.state:
            next_step = "recover-sync"
        elif "sync" in self.state:
            next_step = {"pass": "archive", "partial": "certify"}.get(checks["sync"], "inspect-sync")
        elif not self.has_proposal:
            next_step = "proposal"
        elif not self.has_change:
            next_step = "change"
        elif checks["review"] != "pass":
            next_step = "review"
        elif self.lifecycle not in ("На согласовании", "Согласовано", "В реализации"):
            next_step = "review"
        elif checks["approval"] != "pass":
            next_step = "approval"
        elif self.route == "implementation" and checks["design"] != "pass":
            next_step = "design"
        elif self.route == "implementation" and checks["tasks"] != "pass":
            next_step = "tasks"
        elif self.route == "implementation" and not (self.checkboxes and all(self.checkboxes)):
            next_step = "apply"
        elif self.route == "implementation" and checks["verify"] != "pass":
            next_step = "verify"
        else:
            next_step = "sync"
        return dict(change=self.name, schema=self.schema, route=self.route, next=next_step, checks=checks,
                    artifacts={"proposal": self.has_proposal, "change": self.has_change},
                    status=self.lifecycle,
                    approval_basis=self.state.get("approve", {}).get("basis"),
                    code_roots=self.code_roots if self.route == "implementation" else [],
                    tasks_complete=sum(self.checkboxes), tasks_total=len(self.checkboxes))

    def status(self):
        self.load()
        if self.schema != SCHEMA:
            message = ("No explicit schema; a native project default is not proof that this is a v4 change; "
                       "use its original workflow" if self.schema is None else
                       "Existing change belongs to another schema; use its original workflow")
            return dict(change=self.name, schema=self.schema, next="use-original-version",
                        message=message)
        self.inputs()
        return self.snapshot()

    def begin(self, event):
        s = self.snapshot()
        if event == "review":
            ensure(self.has_proposal and self.has_change and "sync" not in self.state
                   and "sync_ticket" not in self.state, "A staged change before sync is required")
            self.state["review_ticket"] = self.review_input
        else:
            self.require("verify", s)
            self.state["verify_ticket"] = self.verify_input()
        # Rechecking invalidates the previous result until a new check finishes.
        self.state.pop(event, None)

    def require(self, action, s):
        if action == "certify":
            prior = self.state.get("sync", {})
            ensure("sync_ticket" not in self.state and prior.get("verdict") == "partial"
                   and prior.get("subject") == self.sync_subject()
                   and all(self.master_files.get(p) == h for p, h in prior["targets"].items()),
                   "Certification requires an applied partial change with unchanged inputs")
            return
        allowed = {"plan": ("design", "tasks", "apply", "verify", "sync"),
                   "apply": ("apply", "verify"), "verify": ("verify", "sync"),
                   "sync": ("sync",), "archive": ("archive",)}[action]
        ensure(s["next"] in allowed and (action not in ("plan", "apply", "verify") or
               self.route == "implementation"), f"Cannot {action}: next={s['next']}")

    def gate(self, action):
        s = self.snapshot()
        self.require(action, s)
        if action in ("sync", "certify"):
            self.check_other_transactions()
            declared = set(self.operations())
            dirty = dirty_specs(self.root)
            if action == "sync":
                baseline = git_output(self.root, "rev-parse", "--verify", "HEAD").decode("ascii").strip()
                allowed = self.possible_targets(declared)
                ensure(not (dirty & allowed), "Commit or resolve existing target edits before sync")
                required = {"openspec/specs/" + p for p in allowed if p in self.master_files}
                tracked = {os.fsdecode(p) for p in git_output(self.root, "ls-files", "-z", "--", "openspec/specs").split(b"\0")}
                ensure(required <= tracked, "Existing sync targets must be tracked in the Git baseline")
            else:
                baseline = self.state["sync"]["baseline_sha"]
                allowed = set(self.state["sync"]["before"])
            self.state["sync_ticket"] = {"action": action, "subject": self.sync_subject(), "master": self.master,
                                         "files": self.master_files, "checks": s["checks"],
                                         "baseline_sha": baseline, "status": self.lifecycle,
                                         "allowed": sorted(allowed), "dirty": sorted(dirty)}
        return dict(s, next_action=action)

    def record(self, event, verdict, basis):
        ensure(event in ("review", "verify", "sync") or verdict == "pass", f"Invalid verdict for {event}")
        ensure("sync" not in self.state or event == "sync", "Change already synchronized")
        ensure("sync_ticket" not in self.state or event == "sync", "Pending sync transaction")
        rr = key(self.review_input, self.report_hash("review"))
        s = self.snapshot()
        if event in ("review", "verify"):
            ticket = event + "_ticket"
            expected = self.review_input if event == "review" else self.verify_input()
            ensure(self.state.get(ticket) == expected, "Inputs changed or begin missing; rerun the check")
            report = child(self.change, REPORT[event])
            body = optional(report).decode("utf-8-sig")
            ensure(body.strip() and verdict in ("pass", "fail"), "Report and pass/fail verdict required")
            if event == "review" and verdict == "pass":
                ready = re.findall(r"(?im)^\s*[-*]?\s*cascade_ready:[ \t]*([^\r\n]+)", body)
                ensure([v.strip().lower() for v in ready] == ["yes"], "Expected a single cascade_ready: yes")
                frontmatter = body.split("---", 2)
                fields = yaml.safe_load(frontmatter[1]) if len(frontmatter) == 3 else None
                ensure(isinstance(fields, dict) and not frontmatter[0].strip() and fields.get("scope") == "change",
                       "Review must cover this change")
                for script, args in [("check-verify-report.py", [report]),
                                     ("check-change-scope.py", [self.change, "--factory", self.specs])]:
                    p = subprocess.run([sys.executable, SCRIPTS / script, *args], capture_output=True)
                    ensure(p.returncode == 0, (p.stdout + p.stderr).decode(errors="replace"))
            if event == "verify":
                self.require("verify", s)
                lines = re.findall(r"(?im)^VERDICT:\s*(PASS|FAIL)\s*$", body)
                ensure([v.lower() for v in lines] == [verdict], "Verification report verdict mismatch")
                ensure(verdict != "pass" or re.search(r"(?im)^EVIDENCE:[ \t]*\S", body),
                       "PASS requires a recorded EVIDENCE line")
            self.stamp(event, key(expected, self.report_hash(event)), verdict)
            del self.state[ticket]
        elif event == "approve":
            ensure(s["checks"]["review"] == "pass" and basis.strip(), "Fresh review and human consent basis required")
            ensure(self.lifecycle in ("На согласовании", "Согласовано", "В реализации"),
                   "Change is not ready for approval")
            self.stamp(event, rr, basis=basis.strip())
        elif event in ("design", "tasks"):
            self.require("plan", s)
            ensure(optional(child(self.change, REPORT[event])).strip(), "Missing planning artifact")
            if event == "design":
                self.stamp(event, key(rr, self.code_roots, self.design_hash))
            else:
                ensure(s["checks"]["design"] == "pass" and self.checkboxes, "Current design and numbered tasks required")
                self.stamp(event, key(rr, self.code_roots, self.design_hash, self.tasks_hash))
        elif event == "sync":
            ensure(verdict in ("pass", "partial"), "Sync verdict must be pass or partial")
            ticket = self.state.get("sync_ticket")
            prior = self.state.get("sync", {})
            ensure(ticket and ticket["subject"] == self.sync_subject(), "Missing sync gate or changed sync inputs")
            if prior:
                ensure(ticket["action"] == "certify" and prior.get("subject") == ticket["subject"]
                       and prior.get("verdict") == "partial", "Missing partial certification gate")
            expected = "Реализовано" if verdict == "pass" else "Применено, не сертифицировано"
            ensure(self.lifecycle == expected, f"Expected change status: {expected}")
            ensure(optional(child(self.change, REPORT[event])).strip(), "Missing apply-report.md")
            sha, before, targets = self.receipt(ticket, prior, verdict)
            subject = self.sync_subject()
            checks = prior["checks"] if prior else ticket["checks"]
            self.stamp(event, key(subject, targets, self.sync_evidence()), verdict, subject=subject,
                       baseline_sha=sha, before=before, targets=targets, checks=checks, code=self.code)
            self.state.pop("sync_ticket", None)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    verbs = parser.add_subparsers(dest="verb", required=True)
    for verb in ("new", "status", "begin", "gate", "record", "abort-sync", "code-roots"):
        p = verbs.add_parser(verb)
        p.add_argument("change")
        if verb == "new":
            p.add_argument("--route", choices=ROUTES, default="spec-only")
        if verb in ("new", "code-roots"):
            p.add_argument("--code-root", action="append", required=(verb == "code-roots"))
        if verb == "begin":
            p.add_argument("event", choices=("review", "verify"))
        if verb == "gate":
            p.add_argument("action", choices=("plan", "apply", "verify", "sync", "archive", "certify"))
        if verb == "record":
            p.add_argument("event", choices=(*REPORT, "approve"))
            p.add_argument("--verdict", choices=("pass", "fail", "partial"), default="pass")
            p.add_argument("--basis", default="")
    args = parser.parse_args(argv)
    try:
        flow = Workflow(args.root, args.change)
        if args.verb == "new":
            result = flow.new(args.route, args.code_root)
        elif args.verb == "status":
            result = flow.status()
        else:
            ensure(flow.change.is_dir() and flow.read_meta().get("schema") == SCHEMA,
                   "Unknown change or incompatible schema; run status")
            reserving = args.verb == "gate" and args.action in ("sync", "certify")
            guard = exclusive(flow.change.parent, ".mspx-sync.lock") if reserving else nullcontext()
            with guard, exclusive(flow.change):
                flow.load()
                ensure(flow.schema == SCHEMA, "Change schema changed")
                flow.inputs()
                if args.verb == "begin":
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
                if args.verb != "gate" or reserving:
                    write_json(flow.state_file, flow.state)
        print(json.dumps(result, ensure_ascii=True, indent=2))
        return 0
    except (ValueError, OSError, KeyError, TypeError, yaml.YAMLError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
