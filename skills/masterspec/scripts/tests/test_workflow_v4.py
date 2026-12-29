"""Exercise the same CLI and validators used by the v4 skills."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "workflow.py"


def module(name, path):
    spec = spec_from_file_location(name, path)
    result = module_from_spec(spec)
    sys.modules[name] = result
    spec.loader.exec_module(result)
    return result


flow = module("masterspec_v4_workflow", SCRIPT)
telemetry = module("workflow_telemetry_fixture", Path(__file__).with_name("test_check_verify_report.py"))


TARGET = "01-requirements/02-functions/fn-send.md"
PLAN = """# Проверка доставки
## Условия и данные
Сообщение принято к отправке.
## Проверки
| ID | Основание | Тест-кейс | Условия и действие | Ожидаемый результат | Обязательность |
|---|---|---|---|---|---|
| D1 | fn-send | нет: разовая сверка | Передать сообщение | Получено подтверждение доставки | Блокер |
## Восстановление
Снять отметку о проверке.
"""
def plan_for(basis, case="нет: разовая сверка"):
    return PLAN.replace("fn-send", basis).replace("нет: разовая сверка", case)


ORIGINAL = ("---\ntype: function\nslug: fn-send\ncriticality: low\n---\n# Send\n"
            "- **Внешний инициатор/канал:** N/A — internal-only\nOE: N/A — internal-only\n"
            "## Delivery\nPending\n")


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.fixture()

    def fixture(self, nested=False, *, open_release=True):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        repository = Path(temp.name) / "project"
        self.root = repository / "tenant" if nested else repository
        self.specs = self.root / "openspec" / "specs"
        self.changes = self.specs.parent / "changes"
        self.change = self.changes / "send"
        self.changes.mkdir(parents=True)
        self.specs.mkdir()
        subprocess.run(["git", "init", "-q", str(repository)], check=True)
        self.write(self.specs.parent / "config.yml", "schema: masterspec-v4\n")
        self.write(self.specs.parent / "schemas" / "masterspec-v4" / "schema.yaml", "name: masterspec-v4\n")
        self.write(self.specs / TARGET, ORIGINAL)
        passport = self.specs / "01-requirements/01-system/as-demo.md"
        self.write(passport, "---\ntype: passport-as\nslug: as-demo\n---\n# System\n## Delivery\nPending\n")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "core.autocrlf", "false")
        self.commit("baseline")
        if not open_release:
            return
        flow.release.start(self.root, "one")
        self.commit("release")
        flow.release.feature(self.root, "send")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], stderr=subprocess.DEVNULL,
                                       text=True, encoding="utf-8").strip()

    def commit(self, message):
        self.git("add", "-A", "--", ".", ":(exclude)**/.mspx.lock", ":(exclude)**/.mspx-sync.lock")
        self.git("commit", "--allow-empty", "-qm", message)
        return self.git("rev-parse", "HEAD")


    def write(self, path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def cli(self, verb, *args, ok=True, name=None):
        out, err = StringIO(), StringIO()
        with redirect_stderr(err), redirect_stdout(out):
            code = flow.main(["--root", str(self.root), verb, name or self.change.name, *args])
        self.assertEqual(code, 0 if ok else 1, err.getvalue() + out.getvalue())
        return json.loads(out.getvalue() if ok else err.getvalue())

    def staged(self, route="spec-only", *args, outcome="Sent"):
        self.assertEqual(self.cli("new", "--route", route, *args)["next"], "proposal")
        self.write(self.change / "proposal.md", "# Why\nDeliver messages.\n")
        self.assertEqual(self.cli("status")["next"], "change")
        target = TARGET
        self.write(self.change / "change.md", f"""# Change: {self.change.name}
> **Статус**: Черновик
> **Область**: spec-only
## 2. Затронутые артефакты
### 2.1. MODIFIED
| # | Тип | Slug | Путь | Описание |
|---|---|---|---|---|
| 1 | function | fn-send | `{target}` | Уточнить |
### 2.2. ADDED
| # | Тип | Slug | Путь | Описание |
|---|---|---|---|---|
### 2.3. REMOVED
| # | Тип | Slug | Путь | Описание |
|---|---|---|---|---|
## 4. MODIFIED — diff-блоки
### 4.1. change
**Файл**: `{target}`
**Раздел**: `## Delivery`
**Тип правки**: replace-section
ПОСЛЕ:
```
{outcome}
```
## 5. ADDED
Нет изменений.
""")
        self.assertEqual(self.cli("status")["next"], "test-plan")

    def write_route(self, *slugs):
        route_input = self.cli("status")["route_run"]["input"]
        ts = "20261217T1020Z"
        count = len(list(self.change.glob(f"route-run-{ts}*.md")))
        suffix = f"-{count + 1}" if count else ""
        path = self.change / f"route-run-{ts}{suffix}.md"
        rows = "".join(f"| {slug} | исполнение | 0 | — | 1 |\n" for slug in slugs or ("fn-send",))
        self.write(path, f'---\ntype: route-run\nflow: change\nts: {ts}\nroute_input: "{route_input}"\n---\n'
                   "## По элементам\n| Элемент (slug) | Узел | Дозапросы | Оси с дефектами | Итераций |\n"
                   "|---|---|---|---|---|\n" + rows)
        return path

    def start_review(self, basis="fn-send", case="нет: разовая сверка"):
        self.write(self.change / "test-plan.md", plan_for(basis, case))
        self.assertEqual(self.cli("record", "test-plan")["checks"]["test_plan"], "pass")
        return self.cli("begin", "review")

    def write_review(self, ready="yes"):
        checked_input = self.cli("status")["report_inputs"]["review"]
        table = ("## Находки изменения\n"
                 "| Элемент и находка | Происхождение | Серьёзность | До | После / основание |\n"
                 "|---|---|---|---|---|\n")
        if ready == "no":
            table += "| fn-send, incomplete AC | introduced | blocker | AC observable | New outcome has no oracle |\n"
        report = telemetry.report().replace("scope: spec", f'scope: change\nchecked_input: "{checked_input}"')
        self.write(self.change / "verify-report.md", report
                   + f"\n- cascade_ready: {ready}\n- by_severity: blocker={int(ready == 'no')}; major=0; minor=0\n"
                   + table)

    def approved(self, *slugs, basis="fn-send"):
        self.write_route(*slugs)
        self.start_review(basis)
        self.write_review()
        self.assertEqual(self.cli("record", "review")["next"], "approval")
        self.cli("record", "approve", ok=False)
        return self.cli("record", "approve", "--basis", "Owner confirmed delivery")

    def set_status(self, status):
        path = self.change / "change.md"
        lines = path.read_text(encoding="utf-8").splitlines()
        lines[1] = "> **Статус**: " + status
        self.write(path, "\n".join(lines) + "\n")

    def planned(self, route="spec-only", *, slugs=(), basis="fn-send"):
        state = self.approved(*slugs, basis=basis)
        if route == "implementation":
            self.assertEqual(state["next"], "design")
            self.write(self.change / "design.md", "Design")
            self.cli("record", "design")
        self.write(self.change / "tasks.md", "## 1. Plan\n- [ ] Delivery TP:D1\n")
        self.assertEqual(self.cli("record", "tasks")["next"], "feature-pr")

    def legacy_planned(self, review_format):
        """Recreate a planned spec-only change from before test-plan.md."""
        self.planned()
        (self.change / "test-plan.md").unlink()
        self.write(self.change / "tasks.md", "## 1. Plan\n- [ ] Delivery\n")
        engine = flow.Workflow(self.root, self.change.name)
        engine.load()
        old = engine.state
        old.pop("test-plan")
        old["review_format"] = review_format
        if review_format == 2:
            # Test baselines were introduced with routed reviews (format 3).
            old.pop("test_bases")
            meta = engine.read_meta()
            meta.pop("mspx_test_bases", None)
            self.write(engine.meta, flow.yaml.safe_dump(meta))
        engine.inputs()
        rr = flow.key(engine.review_input, engine.report_hash("review"))
        old["approve"]["inputs"] = old["review"]["inputs"] = rr
        old["tasks"]["inputs"] = flow.key(rr, engine.plan_roots(), None, engine.tasks_hash)
        flow.write_json(engine.state_file, old)

    def integrate(self):
        self.commit("feature plan")
        self.git("switch", "release/one")
        self.git("merge", "--no-ff", "feature/one/send", "-m", "Integrate reviewed feature")
        self.assertEqual(self.cli("status")["next"], "release-plan")
        flow.release.plan_release(self.root, ["send"], [], [])
        self.cli("gate", "sync", ok=False)  # uncommitted integration plan
        self.baseline = self.commit("order changes")
        self.assertEqual(self.cli("status")["next"], "sync")

    def publish(self, check_stray=False, expected="commit-sync", result="Sent"):
        self.cli("gate", "sync")
        self.assertEqual(self.cli("status")["next"], "recover-sync")
        self.cli("gate", "sync", ok=False)
        target = self.specs / TARGET
        old = flow.file_hash(target)
        self.write(target, ORIGINAL.replace("Pending", result))
        self.write(self.change / "apply-report.md", "Applied delivery\ncertification: pending")
        journal = {"baseline_sha": self.git("rev-parse", "HEAD"), "targets": [
            {"path": TARGET, "before_sha256": old, "after_sha256": flow.file_hash(target)}]}
        self.write(self.change / "apply-transaction.json", json.dumps(journal))
        self.write(self.specs / ".work" / "run" / "report.txt", "scratch does not publish")
        if check_stray:
            stray = self.specs / "01-requirements/extra.md"
            self.write(stray, "stray")
            self.assertIn("Unjournaled", self.cli("record", "sync", ok=False)["error"])
            self.cli("abort-sync", ok=False)
            stray.unlink()
        state = self.cli("record", "sync")
        self.assertEqual(state["next"], expected)
        self.assertIsNone(state["coverage"])
        self.cli("gate", "verify", ok=False)
        shutil.rmtree(self.specs / ".work")
        self.commit("publish change")

    def run_red(self, *, register=True, product="send.txt"):
        folder = self.change / "red"
        self.write(folder / "probe.py", f"""from pathlib import Path

TARGETS = {{"TP:D1"}}
def up(run_id): pass
def check(run_id, tp, row):
    product = Path({product!r})
    return "Sent", product.read_text() if product.exists() else "Pending"
def down(run_id): pass
""")
        self.cli("begin", "red-tests")
        subprocess.run([sys.executable, "-B", str(folder / "run.py")], cwd=self.root, check=True, capture_output=True)
        if register:
            self.assertEqual(self.cli("record", "red-tests")["next"], "apply")

    def implement(self):
        self.write(self.root / "send.txt", "Sent")
        self.assertEqual(self.cli("green-tests")["checks"]["green_tests"], "pass")

    def write_verification(self, checked_input, verdict, evidence):
        self.write(self.change / "implementation-verification.md",
                   f'---\nchecked_input: "{checked_input}"\n---\nEVIDENCE: {evidence}\nVERDICT: {verdict}\n')

    def verified(self, verdict="na"):
        checked_input = self.cli("begin", "verify")["report_inputs"]["verify"]
        word = {"na": "N/A", "pass": "PASS", "fail": "FAIL"}[verdict]
        self.write_verification(checked_input, word, "Documented observation")
        return self.cli("record", "verify", "--verdict", verdict)

    def certified(self, partial=False):
        self.cli("gate", "certify")
        label = "partial" if partial else "full"
        self.write(self.change / "certification-report.md", f"EVIDENCE: Recorded checks\ncertification: {label}\n")
        return self.cli("record", "certify", "--verdict", "partial" if partial else "pass")

    def test_sync_checks_canonical_index_on_mixed_additions_and_removal(self):
        fn = "01-requirements/02-functions/fn-new.md"
        decision = "01-requirements/02-functions/dr-local.md"
        api = "02-specifications/04-apis/external/api-news.md"
        sidecar = "02-specifications/04-apis/external/api-news.openapi.yaml"
        glossary = "00-glossary.md"
        index = "00-masterspec-index.md"
        artifacts = [
            ("fn", fn, "---\ntype: function\nslug: fn-new\n---\n# New function\n"),
            ("dr", decision, "---\ntype: decision-record\nslug: dr-local\nabout: fn-new\n---\n# Decision\n"),
            ("api", api, "---\ntype: api\nslug: api-news\nscope: external\n"
                         "sidecar: api-news.openapi.yaml\nsidecar_format: openapi-3.1\n---\n# News\n"),
            ("glossary", glossary, "# Glossary\n"),
        ]
        self.cli("new")
        self.write(self.change / "proposal.md", "Publish the reviewed contract.\n")
        lines = ["# Change: send", "> **Статус**: Черновик", "> **Область**: spec-only",
                 "## 2. Затронутые артефакты", "### 2.1. MODIFIED", "Нет изменений.",
                 "### 2.2. ADDED", "| # | Тип | Slug | Путь | Описание |", "|---|---|---|---|---|"]
        for number, (kind, name, content) in enumerate(artifacts, 1):
            path = Path(name)
            lines.append(f"| {number} | {kind} | {path.stem} | {name} | Added |")
            self.write(self.change / "new" / path.name, content)
        contract = "openapi: 3.1.0\ninfo: {title: News, version: '1.0'}\npaths: {}\n"
        self.write(self.change / "new" / Path(sidecar).name, contract)
        lines.extend(["### 2.3. REMOVED", "| # | Тип | Slug | Путь | Описание |",
                      "|---|---|---|---|---|", f"| 1 | fn | fn-send | {TARGET} | Removed |",
                      "## 4. MODIFIED", "Нет изменений.", "## 5. ADDED"])
        lines.extend(f"- `new/{p.name}` — new" for p in (self.change / "new").iterdir())
        self.write(self.change / "change.md", "\n".join(lines) + "\n")
        self.planned(basis="fn-new, fn-send", slugs=("fn-new", "dr-local", "api-news", "00-glossary", "fn-send"))
        self.integrate()
        self.cli("gate", "sync")

        paths = [name for _, name, _ in artifacts] + [sidecar, TARGET, index]
        old = {name: flow.file_hash(self.specs / name) if (self.specs / name).exists() else None
               for name in paths}
        for _, name, content in artifacts:
            self.write(self.specs / name, content)
        (self.specs / TARGET).unlink()
        self.write(self.change / "apply-report.md", "Applied\ncertification: pending\n")
        fn_row = f" - `{fn}` # New function"
        api_row = f" + `{api}` # News (+yaml)"
        doc = (f"## 1. Паспорт\n - `{decision}` # manual note\n## 2. Общие артефакты\n - `{glossary}`\n"
               f"## 3. Требования\n### 3.2. Функции\n{fn_row}\n"
               f"## 4. Спецификации\n### 4.5. Внешние API\n{api_row}\n"
               f"## 5. Кодовая база\n### 5.2. Component maps\n - `{decision}` # Preserved\n"
               f"## 7. Белые пятна\n### 3.2. Предложение\n - `{TARGET}` # Historical reference\n")

        def record(contents, *, ok=False):
            self.write(self.specs / index, contents)
            targets = []
            for name in paths:
                path = self.specs / name
                if path.is_file() or old[name] is not None:
                    targets.append({"path": name, "before_sha256": old[name],
                                    "after_sha256": flow.file_hash(path) if path.is_file() else None})
            self.write(self.change / "apply-transaction.json",
                       json.dumps({"baseline_sha": self.baseline, "targets": targets}))
            return self.cli("record", "sync", ok=ok)

        self.assertIn("Missing published sidecar", record(doc)["error"])
        self.write(self.specs / sidecar, contract)
        for wrong, culprit in [
                (doc.replace(fn_row, f"See `{fn}`").replace(api_row, api_row + " mentions `" + fn + "`"), fn),
                (doc.replace(fn_row, fn_row + f"\n - `{decision}`"), decision),
                (doc.replace(api_row, api_row + f"\n + `{sidecar}`"), sidecar),
                (doc.replace(api_row, f" ? `{api}`"), api),
                (doc.replace("### 4.5.", "### 4.4."), api),
                (doc.replace(f" - `{glossary}`\n", ""), glossary),
                (doc.replace(fn_row, fn_row + f"\n - `{TARGET}`"), TARGET)]:
            with self.subTest(culprit=culprit):
                self.assertIn(culprit, record(wrong)["error"])
        self.assertEqual(record(doc, ok=True)["next"], "commit-sync")

    def test_full_release_and_partial_recertification(self):
        self.staged()
        self.assertEqual(self.cli("status")["status"], "Черновик")
        self.planned()
        self.assertEqual(self.cli("status")["status"], "Согласовано")
        for action in ["sync","apply","verify","archive"]:
            self.cli("gate", action, ok=False)
        self.integrate()
        self.publish(check_stray=True)
        self.assertEqual(self.verified()["next"], "certify")
        self.assertEqual(self.certified(True)["next"], "certify")
        self.cli("gate", "archive", ok=False)
        self.assertEqual(self.certified()["next"], "release-complete")
        self.cli("gate", "archive", ok=False)
        self.commit("certify")
        before = self.git("rev-parse", "release/one")
        flow.release.start(self.root, "two")
        self.assertEqual(self.git("rev-parse", "release/one"), before)
        self.assertFalse(self.change.is_dir())
        self.assertEqual(len(list((self.changes / "archive").glob("*-send"))), 1)
        self.assertIn("Реализовано", self.git("show", "release/one:openspec/changes/send/change.md"))

    def test_review_rejects_an_unchanged_modified_target_before_approval(self):
        self.staged(outcome="Pending")
        self.write_route()
        self.start_review()
        self.write_review()
        error = self.cli("record", "review", ok=False)["error"]
        self.assertIn("MODIFIED target is unchanged", error)
        self.assertEqual(self.cli("status")["next"], "review")

    def test_pass_requires_the_same_reviewed_inputs_even_if_bytes_are_restored(self):
        self.staged()
        target = self.specs / TARGET
        dependency = self.specs / "01-requirements/01-system/as-demo.md"
        self.write(dependency, dependency.read_text(encoding="utf-8") + "-> fn-send\n")
        added = self.change / "new/fn-extra.md"
        self.write(added, ORIGINAL.replace("fn-send", "fn-extra"))
        draft = self.change / "change.md"
        text = draft.read_text(encoding="utf-8").replace(
            "### 2.3.", "| 1 | function | fn-extra | 01-requirements/02-functions/fn-extra.md | Add |\n### 2.3."
        ).replace("Нет изменений.", "- `new/fn-extra.md`")
        self.write(draft, text)
        self.write_route("fn-send", "fn-extra")
        self.start_review("fn-send, fn-extra")
        self.write_review()
        original = flow.checked_review_plan
        for path in (target, added, draft, dependency):
            with self.subTest(path=path):
                data = path.read_bytes()

                def substitute(*args, **kwargs):
                    if path == dependency:
                        path.unlink()
                    else:
                        path.write_bytes(data + b"\n")
                    try:
                        return original(*args, **kwargs)
                    finally:
                        path.write_bytes(data)

                with patch.object(flow, "checked_review_plan", side_effect=substitute):
                    self.assertIn("Inputs changed during review", self.cli("record", "review", ok=False)["error"])
                self.assertEqual(path.read_bytes(), data)
        self.assertEqual(self.cli("record", "review")["next"], "approval")

    def test_review_requires_regular_files_across_the_full_projection(self):
        self.staged()
        self.write_route()
        self.start_review()
        self.write_review()
        dependency = self.specs / "01-requirements/01-system/as-demo.md"
        os.link(dependency, self.root.parent / "other.md")
        self.assertIn("hard-linked", self.cli("record", "review", ok=False)["error"])

    def test_changed_review_inputs_and_contradictory_verdict(self):
        self.staged()
        change = self.change / "change.md"
        change.write_bytes(b"\xef\xbb\xbf" + "---\nstatus: Черновик\n---\n".encode() + change.read_bytes())
        self.start_review()
        self.write_review()
        self.write(self.change / "proposal.md", "Updated intent")
        self.cli("record", "review", ok=False)
        self.start_review()
        self.write_review("yes\n- cascade_ready: no")
        self.cli("record", "review", ok=False)
        self.write_review("no")
        self.assertEqual(self.cli("record", "review", "--verdict", "fail")["status"], "Заблокировано")
        self.approved()
        self.write(self.specs / "00-masterspec-index.md", "Independent reindex")
        self.assertEqual(self.cli("status")["checks"]["approval"], "pass")
        self.write(self.specs / TARGET, ORIGINAL + "changed normative contract")
        state = self.cli("status")
        self.assertEqual(state["checks"]["approval"], "stale")
        self.assertEqual(state["next"], "test-plan")

    def test_external_code_fingerprint_and_reconciliation(self):
        repo = self.root.parent / "service"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        self.write(repo / "main.txt", "first")
        self.staged("implementation", "--code-root", str(repo))
        self.planned("implementation")
        self.integrate()
        self.publish()
        self.assertEqual(self.cli("status")["next"], "red-tests")
        self.cli("gate", "apply", ok=False)
        self.run_red(product="../service/main.txt")
        self.commit("Keep RED for the external service")
        self.assertEqual(self.cli("status")["next"], "apply")
        self.cli("gate", "apply")
        self.cli("begin", "verify", ok=False)
        self.write(self.change / "tasks.md", "## 1. Plan\n- [x] Delivery TP:D1\n")
        self.write(self.root / "../service/main.txt", "Sent")
        self.cli("green-tests")
        checked_input = self.cli("begin", "verify")["report_inputs"]["verify"]
        self.write_verification(checked_input, "N/A", "no")
        self.assertIn("reconciliation applies", self.cli("record", "verify", "--verdict", "na", ok=False)["error"])
        self.write_verification(checked_input, "PASS", "Tested")
        self.write(repo / "result.log", "untracked output")
        self.assertIn("untracked-files", self.cli("record", "verify", ok=False)["error"])
        (repo / "result.log").unlink()
        self.assertEqual(self.cli("record", "verify")["next"], "certify")
        self.cli("gate", "certify")
        self.write(self.change / "certification-report.md", "certification: full\nEVIDENCE: checks\n")
        self.assertIn("Commit the verified source", self.cli("record", "certify", ok=False)["error"])
        subprocess.run(["git", "-C", str(repo), "add", "main.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                        "commit", "-qm", "verified service"], check=True)
        tip = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
        status = self.certified()
        self.assertEqual(status["next"], "release-complete")
        self.assertEqual(status["certified_revisions"][0]["commit"], tip)
        self.commit("certify external implementation")
        self.write(repo / "main.txt", "new development")
        subprocess.run(["git", "-C", str(repo), "add", "main.txt"], check=True)
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                        "commit", "-qm", "unreleased service revision"], check=True)
        self.assertEqual(self.cli("status")["next"], "green-tests")
        self.cli("gate", "archive", ok=False)
        flow.release.start(self.root, "two")
        archived = next((self.changes / "archive").glob("*-send"))
        receipt = json.loads((archived / ".mspx-state.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["certify"]["code_revisions"][0]["commit"], tip)

    def test_nested_project_default_code_root_excludes_planning_tree(self):
        self.fixture(nested=True)
        root = self.root.parent
        self.write(root / "service.py", "revision = 1\n")
        self.git("add", "../service.py")
        self.commit("monorepo")
        self.staged("implementation")
        self.assertEqual(self.cli("status")["code_roots"], [".."])
        self.planned("implementation")
        self.integrate()
        self.publish()
        self.run_red(product="../service.py")
        self.commit("Keep RED in the nested project")
        self.cli("gate", "apply")
        self.write(self.change / "tasks.md", "## 1. Plan\n- [x] Delivery TP:D1\n")
        self.write(self.root / "../service.py", "Sent")
        self.cli("green-tests")
        checked_input = self.cli("begin", "verify")["report_inputs"]["verify"]
        self.write_verification(checked_input, "PASS", "observed")
        self.write(self.changes / ".scratch.txt", "unrelated planning data")
        self.assertEqual(self.cli("record", "verify")["next"], "certify")
        (self.changes / ".scratch.txt").unlink()
        self.git("add", "../service.py")
        self.commit("implement local code")
        self.certified()
        self.commit("certify local code")
        self.write(root / "service.py", "revision = 2\n")
        self.git("add", "../service.py")
        self.commit("unreviewed local change")
        self.assertEqual(self.cli("status")["next"], "green-tests")
        self.assertEqual(len(flow.release.start(self.root, "two")["archived"]), 1)

    def test_two_merged_features_share_target_and_archive_together_in_successor(self):
        self.staged()
        self.planned()
        self.commit("prepare first")
        self.git("switch", "release/one")
        flow.release.feature(self.root, "second")
        self.change = self.changes / "second"
        self.staged(outcome="Confirmed")
        self.planned()
        self.commit("prepare second")
        self.git("switch", "release/one")
        for name in ["send", "second"]:
            self.git("merge", "--no-ff", "feature/one/" + name, "-m", "Integrate " + name)
        order = ["send", "second"]
        with self.assertRaisesRegex(ValueError, "conflict"):
            flow.release.plan_release(self.root, order, ["second:send"], [])
        flow.release.plan_release(self.root, order, ["second:send"], [TARGET+"=Reconcile the second wording after the first"])
        self.commit("record order and resolution")
        self.assertEqual(self.cli("status")["next"], "wait-sync")
        self.change = self.changes / "send"
        self.publish(expected="wait-release-sync")
        self.change = self.changes / "second"
        self.assertEqual(self.cli("status")["next"], "test-plan")
        self.approved()
        self.cli("record", "tasks")
        self.publish(result="Confirmed")
        for name in order:
            self.change = self.changes / name
            self.assertEqual(self.cli("status")["next"], "verify")
            self.verified()
            self.assertEqual(self.certified()["next"], "release-complete")
            self.cli("gate", "archive", ok=False)
        self.commit("certify both")
        published = self.git("rev-parse", "release/one")
        flow.release.start(self.root, "two")
        self.assertEqual(self.git("rev-parse", "release/one"), published)
        for name in order:
            self.assertFalse((self.changes/name).exists())
            self.assertTrue(any((self.changes/"archive").glob("*-"+name)))
            self.assertIn("Реализовано", self.git("show", f"release/one:openspec/changes/{name}/change.md"))

    def publish_passport(self, name):
        self.staged()
        target = self.specs / name
        canon = self.change / "change.md"
        content = canon.read_text(encoding="utf-8").replace(TARGET, name)
        self.write(canon, content.replace("| function | fn-send |", f"| passport-as | {target.stem} |"))
        self.planned(slugs=(target.stem,), basis=target.stem)
        self.integrate()
        self.cli("gate", "sync")
        old = flow.file_hash(target)
        self.write(target, target.read_text(encoding="utf-8").replace("Pending", "Sent"))
        self.write(self.change / "apply-report.md", "certification: pending")
        self.write(self.change / "apply-transaction.json", json.dumps({"baseline_sha": self.baseline,
            "targets":[{"path":name, "before_sha256":old, "after_sha256":flow.file_hash(target)}]}))
        self.cli("record", "sync")
        self.commit("sync passport")
        self.verified()
        self.certified()

    def test_stamp_allows_only_certificate_metadata_of_a_declared_passport(self):
        name = "01-requirements/01-system/as-demo.md"
        target = self.specs / name
        self.publish_passport(name)
        stamped = target.read_text(encoding="utf-8").replace("slug: as-demo", 'slug: as-demo\nmeta_model_version: "3.0"\nupdated: 2026-11-28')
        self.write(target, stamped)
        self.commit("stamp certified release")
        self.assertEqual(self.cli("status")["next"], "release-complete")
        self.write(target, stamped.replace("3.0", "8.0"))
        self.assertEqual(self.cli("status")["next"], "inspect-sync")
        self.write(target, stamped.replace("Sent", "Different meaning"))
        self.assertEqual(self.cli("status")["next"], "inspect-sync")

    def alternate_passport(self, *, prestamped=False, with_neighbors=False):
        self.fixture(open_release=False)
        name = "01-requirements/01-system/asn-factory.md"
        target = self.specs / name
        original = target.with_name("as-demo.md")
        content = original.read_text(encoding="utf-8").replace("as-demo", "asn-factory")
        original.unlink()
        if prestamped:
            content = content.replace("slug:", 'updated: 2026-10-01\nmeta_model_version: "3.0"\nslug:')
        self.write(target, content)
        if with_neighbors:
            self.write(target.with_name("as-other.md"), content.replace("passport-as", "decision-record")
                       .replace("asn-factory", "as-other"))
            self.write(target.parent / "notes" / "as-nested.md", content.replace("asn-factory", "as-nested"))
        self.commit("use the factory passport identifier")
        flow.release.start(self.root, "one")
        self.commit("release")
        flow.release.feature(self.root, "send")
        return name, target

    def test_alternate_passport_stamp_survives_rollover_and_neighbors_remain_normative(self):
        name, target = self.alternate_passport(with_neighbors=True)
        self.publish_passport(name)
        engine = flow.Workflow(self.root, "send")
        engine.status()
        self.assertIn(name, engine.possible_targets(set()))
        self.assertEqual(set(engine.state["sync"]["passports"]), {name})
        self.assertEqual(set(engine.state["certify"]["passports"]), {name})
        unstamped = target.read_text(encoding="utf-8")
        stamped = unstamped.replace("slug:", 'updated: 2026-11-28\nmeta_model_version: "3.0"\nslug:')
        self.write(target, stamped)
        self.commit("stamp factory")
        self.assertEqual(self.cli("status")["next"], "release-complete")
        for invalid in (stamped.replace("3.0", "8.0"), stamped.replace("2026-11-28", '"2026-02-31"'),
                        stamped.replace("Sent", "Revised"),
                        stamped.replace("passport-as", "decision")):
            self.write(target, invalid)
            self.assertEqual(self.cli("status")["next"], "inspect-sync")
        self.write(target, stamped)
        self.assertEqual(engine.possible_targets(set()), {"00-masterspec-index.md", name})
        for neighbor in (target.with_name("as-other.md"), target.parent / "notes" / "as-nested.md"):
            original = neighbor.read_text(encoding="utf-8")
            self.write(neighbor, original.replace("slug:", 'updated: 2026-11-28\nmeta_model_version: "3.0"\nslug:'))
            self.assertEqual(self.cli("status")["checks"]["certify"], "stale")
            self.write(neighbor, original)
        flow.release.start(self.root, "two")
        self.assertTrue(any((self.changes / "archive").glob("*-send")))

    def test_older_raw_only_passport_receipts_verify_before_and_after_a_new_stamp(self):
        name, target = self.alternate_passport(prestamped=True)
        self.publish_passport(name)
        engine = flow.Workflow(self.root, "send")
        engine.status()
        # Recreate the persisted v4 receipts from an already stamped asn-* factory.
        engine.state["sync"]["passports"] = {}
        cert = engine.state["certify"]
        cert["passports"] = {}
        cert["inputs"] = flow.key(engine.verify_input(), engine.report_hash("verify"),
                                  engine.report_hash("certify"), engine.master_files, cert["code_revisions"])
        flow.write_json(engine.state_file, engine.state)
        self.commit("original raw-only certificate")
        self.assertEqual(self.cli("status")["next"], "release-complete")
        stamped = target.read_text(encoding="utf-8").replace("2026-10-01", "2026-11-28")
        self.write(target, stamped)
        self.commit("update factory stamp")
        self.assertEqual(self.cli("status")["next"], "release-complete")
        self.write(target, stamped.replace("3.0", "4.0"))
        self.assertEqual(self.cli("status")["next"], "release-complete")
        self.write(target, stamped.replace("3.0", "5.0"))
        self.assertEqual(self.cli("status")["next"], "inspect-sync")
        self.write(target, stamped.replace("Sent", "Revised"))
        self.assertEqual(self.cli("status")["next"], "inspect-sync")
        self.write(target, stamped)
        self.write(self.specs / TARGET, ORIGINAL.replace("Pending", "Unapproved change"))
        status = self.cli("status")
        self.assertEqual(status["checks"]["certify"], "stale")
        self.assertIn(name, status["reason"])

    def test_passport_types_include_older_factories(self):
        for kind in (b"passport-as", b"as", b"automated-system"):
            base = b"---\ntype: " + kind + b"\n---\n# Passport"
            self.assertEqual(flow.passport_stamp(base), (flow.digest(base), False))

    def test_implicit_passport_in_sync_ticket_cannot_be_changed_or_retyped(self):
        name, target = self.alternate_passport()
        self.staged()
        self.planned()
        self.integrate()
        self.cli("gate", "sync")
        original = target.read_text(encoding="utf-8")
        old = flow.file_hash(target)
        for content in (original.replace("slug:", 'updated: 2026-11-28\nmeta_model_version: "3.0"\nslug:'),
                        original.replace("passport-as", "decision-record")):
            self.write(target, content)
            self.write(self.change / "apply-transaction.json", json.dumps({
                "baseline_sha": self.baseline, "targets": [
                    {"path": name, "before_sha256": old, "after_sha256": flow.file_hash(target)}]}))
            self.assertIn("Declare a passport change", self.cli("record", "sync", ok=False)["error"])

    def test_new_on_release_branch_points_to_feature_command(self):
        self.git("switch", "release/one")
        name = "send-update"
        error = self.cli("new", name=name, ok=False)["error"]
        self.assertRegex(error, rf"/mspx-release feature {name}.*?/mspx-new {name}")
        self.assertFalse((self.changes / name).exists())
        flow.release.feature(self.root, name)
        self.assertEqual(self.cli("new", name=name)["next"], "proposal")

    def test_repeated_new_conflicts_and_legacy(self):
        self.cli("new")
        self.assertEqual(self.cli("new")["next"], "proposal")
        self.cli("new", "--route", "implementation", ok=False)
        self.write(self.change / ".openspec.yaml", "schema: masterspec-v4\n")
        self.assertEqual(self.cli("status")["next"], "use-original-version")
        self.cli("begin", "review", ok=False)
        self.write(self.change / ".openspec.yaml", "schema: spec-driven\n")
        self.assertEqual(self.cli("status")["next"], "use-original-version")
        for name in ("../outside", "archive", "CON", "lpt1", "a\\b", "a:b"):
            with self.subTest(name=name):
                self.cli("new", name=name, ok=False)

    def test_abort_pending_sync_and_stale_new_inputs(self):
        self.staged()
        self.planned()
        self.integrate()
        self.cli("gate", "sync")
        self.assertEqual(self.cli("abort-sync")["next"], "sync")
        self.cli("gate", "sync")
        self.write(self.change / "new" / "extra.md", "Added while merging")
        self.cli("record", "sync", ok=False)
        self.assertEqual(self.cli("abort-sync")["next"], "test-plan")

    def test_partial_cannot_be_upgraded_with_detector_failures(self):
        # The detector must see the same broken requirement as the reviewer.
        # A substitution at sync would already be blocked by the plan itself.
        before = "---\ntype: function\nslug: fn-send\n---\n# Broken requirement\n## Delivery\nPending\n"
        self.fixture(open_release=False)
        self.write(self.specs / TARGET, before)
        self.commit("Existing requirement without an operational envelope")
        flow.release.start(self.root, "one")
        self.commit("Release")
        flow.release.feature(self.root, "send")
        self.staged()
        self.planned()
        self.integrate()
        self.cli("gate", "sync")
        target = self.specs / TARGET
        old = flow.file_hash(target)
        self.write(target, before.replace("Pending", "Sent"))
        self.write(self.change / "apply-report.md", "certification: pending")
        self.write(self.change / "apply-transaction.json", json.dumps({"baseline_sha":self.baseline,
            "targets":[{"path":TARGET,"before_sha256":old,"after_sha256":flow.file_hash(target)}]}))
        self.cli("record", "sync")
        self.commit("publish")
        self.verified()
        self.cli("gate", "certify")
        self.write(self.change / "certification-report.md","certification: full\nEVIDENCE: assertion\n")
        self.assertIn("BLOCKER", self.cli("record","certify", ok=False)["error"])

    def test_review_attempt_preserves_verdict_and_clears_only_header_blockers(self):
        self.staged()
        change = self.change / "change.md"
        # Imported packages also carry status in YAML. Keep the bytes of the authored delta.
        content = ("---\nstatus: Черновик\n---\n" + change.read_text(encoding="utf-8")
                   + "\n## 8. Критерии\n> **Блокеры**: пример цитаты в теле\n")
        change.write_bytes(b"\xef\xbb\xbf" + content.replace("\n", "\r\n").encode())
        self.start_review("fn-send, §8")
        self.write(self.change / "verify-report.md", "unfinished")
        self.cli("record", "review", "--verdict", "fail", ok=False)
        self.write_review("yes")
        self.cli("record", "review", "--verdict", "fail", ok=False)
        self.write_review("no")
        failed = self.cli("record", "review", "--verdict", "fail")
        self.assertEqual(failed["checks"]["review"], "fail")
        self.assertEqual(len(failed["blockers"]), 1)
        self.assertIn("incomplete AC", failed["blockers"][0])
        last = failed["review"]["last_completed"]
        self.assertEqual(last["report_sha256"], flow.file_hash(self.change / "verify-report.md"))
        self.assertIn(f"> **Блокеры**: {failed['blockers'][0]}\r\n".encode(), change.read_bytes())

        self.write_route()
        started = self.start_review("fn-send, §8")
        self.assertEqual(started["status"], "Заблокировано")
        self.assertEqual(started["review"]["last_completed"], last)
        self.assertEqual(started["checks"]["review"], "in-progress")
        self.assertEqual(started["review"]["attempt"], self.cli("begin", "review")["review"]["attempt"])
        self.write(self.change / "verify-report.md", "---\nscope: [\n---\n- cascade_ready: no\n")
        error = self.cli("record", "review", "--verdict", "fail", ok=False)
        self.assertTrue(error["error"])
        self.assertEqual(self.cli("status")["review"], started["review"])
        self.cli("record", "approve", "--basis", "premature", ok=False)
        self.write_review("yes")
        passed = self.cli("record", "review")
        self.assertEqual(passed["status"], "На согласовании")
        self.assertEqual(passed["next"], "approval")
        self.assertIsNone(passed["review"]["attempt"])
        self.assertEqual(passed["review"]["last_completed"]["verdict"], "pass")
        self.assertEqual(passed["blockers"], [])
        journal = json.loads((self.change / ".mspx-state.json").read_text(encoding="utf-8"))
        self.assertEqual(journal["review_history"], [last])
        self.assertEqual(change.read_bytes(), b"\xef\xbb\xbf" + content.replace(
            "Черновик", "На согласовании").replace("\n", "\r\n").encode())
        self.assertEqual(self.cli("status")["checks"]["review"], "pass")

    def test_headline_and_previous_approval_do_not_authorize_open_review(self):
        self.staged()
        self.set_status("Согласовано")
        state = self.cli("status")
        self.assertEqual((state["status"], state["header_status"]), ("Черновик", "Согласовано"))
        self.assertEqual(state["next"], "test-plan")
        self.cli("record", "approve", "--basis", "copied header", ok=False)
        self.approved()
        # Older v4 journals have a single review stamp and no attempt metadata.
        state_file = self.change / ".mspx-state.json"
        journal = json.loads(state_file.read_text(encoding="utf-8"))
        del journal["review_format"]
        del journal["test-plan"]
        (self.change / "test-plan.md").unlink()
        journal["review"] = {key: journal["review"][key] for key in ("at", "inputs", "verdict")}
        self.write(self.change / "verify-report.md", telemetry.report().replace("scope: spec", "scope: change")
                   + "\n- cascade_ready: yes\n")
        legacy = flow.Workflow(self.root, self.change.name)
        legacy.load()
        legacy.state = journal
        legacy.inputs()
        fingerprint = flow.key(legacy.review_input, legacy.report_hash("review"))
        journal["review"]["inputs"] = journal["approve"]["inputs"] = fingerprint
        flow.write_json(state_file, journal)
        self.assertEqual(self.cli("status")["status"], "Согласовано")

        self.cli("begin", "review", ok=False)
        started = self.start_review()
        self.assertEqual(started["status"], "Черновик")
        self.assertEqual(started["review"]["last_completed"], journal["review"])
        self.assertIsNone(started["approval_basis"])
        self.assertEqual(started["checks"]["approval"], "stale")
        self.cli("record", "approve", "--basis", "old approval", ok=False)
        self.write(self.change / "proposal.md", "Changed input")
        stale = self.cli("status")
        self.assertEqual(stale["review"]["attempt"]["state"], "stale")
        self.cli("record", "review", ok=False)
        self.write_route()
        self.start_review()
        self.write_review()
        self.assertEqual(self.cli("record", "review")["next"], "approval")
        self.assertEqual(json.loads(state_file.read_text(encoding="utf-8"))["review_history"], [journal["review"]])

    def test_trail_ignores_blank_artifacts(self):
        self.cli("new")
        for name in ("proposal.md", "change.md"):
            self.write(self.change / name, "  \n\t")
        state = self.cli("status")
        self.assertEqual(state["next"], "proposal")
        self.assertEqual(state["trail"], [])
        self.assertFalse((self.change / ".mspx-state.json").exists())

    def test_trail_rejects_bad_events_and_contradictory_evidence(self):
        self.staged()
        self.start_review()
        self.write_review("no")
        self.cli("record", "review", "--verdict", "fail")
        path = self.change / ".mspx-state.json"
        journal = json.loads(path.read_bytes())
        event = next(e for e in journal["trail"] if e["step"] == "review")
        self.assertEqual(event["verdict"], "fail")
        invalid = [None, {}, [None], [{k: v for k, v in event.items() if k != "verdict"}],
                   [dict(event, step="proposal", source="artifact")],
                   [dict(event, verdict="pass")],  # contradicts the actual review stamp
                   [event, dict(event, verdict="pass")]]
        for field, value in (("step", " "), ("step", []), ("source", "other"), ("source", "artifact"),
                             ("at", "junk"), ("at", "2026-01-01T00:00:00+03:00"), ("verdict", "na"),
                             ("at", "2026-01-01T00:00:00.0000001Z"), ("at", "2026-02-31T12:00:00Z")):
            invalid.append([dict(event, **{field: value})])
        for bad in invalid:
            with self.subTest(trail=bad):
                self.write(path, json.dumps(dict(journal, trail=bad)))
                self.assertIn("Invalid workflow trail", self.cli("status", ok=False)["error"])

    def test_trail_orders_instants_and_deduplicates_equivalent_utc_times(self):
        self.cli("new")
        first = dict(step="verify", source="record", at="2026-01-01T00:00:00Z", verdict="fail")
        second = dict(first, at="2026-01-01T00:00:00.500Z", verdict="pass")
        duplicate = dict(first, at="2026-01-01T00:00:00+00:00")
        path = self.change / ".mspx-state.json"
        self.write(path, json.dumps(dict(version=1, trail=[second, first, duplicate])))
        before = path.read_bytes()
        self.assertEqual([e["verdict"] for e in self.cli("status")["trail"]], ["fail", "pass"])
        self.assertEqual(path.read_bytes(), before)

    def test_trail_keeps_opposite_reviews_on_one_clock_tick(self):
        class Frozen(flow.datetime):
            @classmethod
            def now(cls, tz):
                return cls(2026, 1, 1, tzinfo=tz)

        self.staged()
        with patch.object(flow, "datetime", Frozen):
            self.write_route()
            self.start_review()
            self.write_review()
            self.cli("record", "review")
            self.write_route()
            self.start_review()
            self.write_review("no")
            self.cli("record", "review", "--verdict", "fail")
        state = self.cli("status")
        self.assertEqual(state["checks"]["review"], "fail")
        reviews = [e for e in state["trail"] if e["step"] == "review"]
        self.assertEqual([e["verdict"] for e in reviews], ["pass", "fail"])
        self.assertNotEqual(reviews[0]["at"], reviews[1]["at"])
        self.assertEqual(reviews[1]["at"], state["review"]["last_completed"]["at"])
        with patch.object(flow, "datetime", Frozen):
            self.write_route()
            self.start_review()
            self.write_review()
            self.cli("record", "review")
            self.cli("record", "approve", "--basis", "Owner confirmed delivery")
        state = self.cli("status")
        recorded = [e for e in state["trail"] if e["source"] == "record"]
        self.assertEqual([(e["step"], e["verdict"]) for e in recorded[-2:]],
                         [("review", "pass"), ("approve", "pass")])
        self.assertEqual(len(recorded), len({e["at"] for e in recorded}))
        journal = json.loads((self.change / ".mspx-state.json").read_bytes())
        self.assertEqual(journal["trail"], state["trail"])

    def test_trail_records_observed_artifacts_and_repeated_steps(self):
        self.staged()
        trail = self.cli("status")["trail"]
        observed = {item["step"]: item for item in trail if item["source"] == "artifact"}
        self.assertEqual(set(observed), {"proposal", "change"})
        self.assertTrue(observed["proposal"]["at"] and observed["change"]["at"])
        self.assertFalse([item for item in trail if item["source"] == "record"])
        self.write(self.change / "test-plan.md", plan_for("fn-send"))
        self.assertEqual(self.cli("record", "test-plan")["checks"]["test_plan"], "pass")
        self.write(self.change / "test-plan.md", plan_for("fn-send") + "\n")
        self.cli("record", "test-plan")
        steps = [item for item in self.cli("status")["trail"] if item["step"] == "test-plan"]
        self.assertEqual([item["source"] for item in steps], ["record", "record"])
        self.assertEqual(len({item["at"] for item in steps}), 2)
        journal = json.loads((self.change / ".mspx-state.json").read_text(encoding="utf-8"))
        self.assertEqual(journal["trail"], self.cli("status")["trail"])
        self.assertEqual(sum(1 for item in journal["trail"] if item["step"] == "proposal"), 1)

    def test_trail_keeps_every_review_attempt(self):
        self.staged()
        self.start_review()
        self.write_review("no")
        self.assertEqual(self.cli("record", "review", "--verdict", "fail")["status"], "Заблокировано")
        self.write_route()
        self.start_review()
        self.write_review("yes")
        self.assertEqual(self.cli("record", "review")["next"], "approval")
        reviews = [item for item in self.cli("status")["trail"] if item["step"] == "review"]
        self.assertEqual([item["verdict"] for item in reviews], ["fail", "pass"])
        self.assertEqual(len({item["at"] for item in reviews}), 2)
        journal = json.loads((self.change / ".mspx-state.json").read_text(encoding="utf-8"))
        self.assertEqual([item["verdict"] for item in journal["trail"] if item["step"] == "review"],
                         ["fail", "pass"])

    def test_trail_restores_legacy_attempts_after_checkout_touches_documents(self):
        self.staged()
        self.write_route()
        self.start_review()
        self.write_review("no")
        self.cli("record", "review", "--verdict", "fail")
        self.approved()
        path = self.change / ".mspx-state.json"
        journal = json.loads(path.read_bytes())
        del journal["trail"]
        self.write(path, json.dumps(journal))
        # A clone gives both documents a date later than every recorded step.
        later = datetime.now(timezone.utc).timestamp() + 3600
        for name in ("proposal.md", "change.md"):
            os.utime(self.change / name, (later, later))
        trail = self.cli("status")["trail"]
        self.assertEqual([(e["step"], e.get("verdict")) for e in trail],
                         [("proposal", None), ("change", None), ("review", "fail"), ("test-plan", "pass"),
                          ("review", "pass"), ("approve", "pass")])
        # The next journal write must keep the same order.
        self.write(self.change / "tasks.md", "## 1. Plan\n- [ ] Delivery TP:D1\n")
        self.assertEqual(self.cli("record", "tasks")["trail"][:-1], trail)

    def test_trail_reads_legacy_journal_and_rejects_invalid_trail(self):
        self.staged()
        self.planned()
        state_file = self.change / ".mspx-state.json"
        journal = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertIn("trail", journal)
        del journal["trail"]
        state_file.write_text(json.dumps(journal), encoding="utf-8")
        before = state_file.read_bytes()
        trail = self.cli("status")["trail"]
        self.assertEqual(state_file.read_bytes(), before)
        steps = [item["step"] for item in trail]
        for step in ("proposal", "change", "test-plan", "review", "approve", "tasks"):
            self.assertIn(step, steps)
        journal["trail"] = [{"step": "review"}]
        state_file.write_text(json.dumps(journal), encoding="utf-8")
        self.assertIn("Invalid workflow trail", self.cli("status", ok=False)["error"])

    def test_redirected_change_is_rejected(self):
        target = self.root.parent / "other"
        target.mkdir()
        try:
            os.symlink(target, self.change, target_is_directory=True)
        except OSError as error:
            if os.name != "nt":
                self.skipTest(str(error))
            import _winapi
            _winapi.CreateJunction(str(target), str(self.change))
        self.cli("new", ok=False)
        self.assertEqual(list(target.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
