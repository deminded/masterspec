"""Exercise a packaged extension in disposable git projects.

Agent-authored prose, the reviewer's semantic judgment and the owner's approval
are fixture inputs. Init, workflow gates, scope, telemetry, layout, OE and the
example program's acceptance test execute from their normal command-line entry
points. A local feature merge represents the hosting service's merged PR. The
fixture performs the sync writes, certifies in the release branch and opens its
successor to check rollover while preserving the old release's committed tree.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_extension


FN = "01-requirements/02-functions/fn-credits.md"
TC = "01-requirements/08-test-cases/tc-acc-credits.md"
OLD = "AC-01. Return the supplied balance."
NEW = "AC-01. Return zero for a negative balance and preserve a non-negative balance."
OLD_EXPECTED = "   **Ожидаемый результат:** Отображается баланс -2. -> fn-credits#AC-01"
NEW_EXPECTED = "   **Ожидаемый результат:** Отображается баланс 0. -> fn-credits#AC-01"
PLAN_CHECKS = {
    "B1": ["A1, fn-credits#AC-01, tc-acc-credits#zero", "Запросить баланс -2", "Отображён 0", "блокер"],
    "R1": ["A2, fn-credits#AC-01, tc-acc-credits#nonnegative", "Запросить балансы 0 и 2",
           "Отображены соответственно 0 и 2", "блокер"],
}
PLAN_ROWS = "\n".join(f"| {name} | {basis} | {action} | {expected} | {level.capitalize()} |"
                      for name, (basis, action, expected, level) in PLAN_CHECKS.items())
BASIS = "Smoke fixture owner approves this change and its declared AC-01."
PY = sys.executable


def write(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents, encoding="utf-8", newline="\n")


def replace(path, old, new):
    contents = path.read_text(encoding="utf-8")
    expect(contents.count(old) == 1, f"Expected one occurrence of {old} in {path}")
    write(path, contents.replace(old, new))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def now():
    return datetime.now(timezone.utc)


def utc(instant):
    return instant.isoformat().replace("+00:00", "Z")


def expect(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(project, *args, expected=0):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8",
               DO_NOT_TRACK="1", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    result = subprocess.run(list(args), cwd=project, env=env, capture_output=True,
                            encoding="utf-8", timeout=90)
    if result.returncode != expected:
        raise RuntimeError(f"{args}: expected exit {expected}, got {result.returncode}\n"
                           f"{result.stdout}\n{result.stderr}")
    return result


def review_report(start, end, baseline, checked_input):
    day = end.date().isoformat()
    return f"""---
type: verify-report
factory: billing
scope: change
checked_input: "{checked_input}"
preset: core
last_verified: {day}
verified_revision: {baseline}
started_at: {utc(start)}
finished_at: {utc(end)}
---
# Smoke semantic review fixture

- cascade_ready: yes
- by_severity: blocker=0; major=0; minor=0
- last_verified: {day}
- verification_age_days: 0
- oldest_element_last_verified: {day}
- oldest_element_age_days: 0
- stale_after_days: N/A — no threshold in fixture
- stale_elements: N/A — no threshold in fixture
- wall_time_seconds: {(end - start).total_seconds():.6f}
- agent_calls: 0
- input_tokens: N/A — scripted fixture
- output_tokens: N/A — scripted fixture
- cached_input_tokens: 0
- estimated_cost: N/A — scripted fixture
- cost_basis: N/A — scripted fixture
- axis_runs_total: 1
- axis_runs_machine: 1
- machine_axes_percent: 100.00

The packaged change scope checker verified the declared target. The semantic
review verdict is supplied by the scenario for testing the workflow.

## Находки изменения
| Элемент и находка | Происхождение | Серьёзность | До | После / основание |
|---|---|---|---|---|
"""


def change_doc(name):
    # This marker scopes the normative delta; the package metadata selects the code route.
    return f"""# Change: {name}
> **Статус**: Черновик
> **Область**: spec-only

## 1. Мотивация
Credit balances shown to the caller must be non-negative.

## 2. Затронутые артефакты
### 2.1. MODIFIED
| # | Тип | Slug | Путь | Описание |
|---|---|---|---|---|
| 1 | function | fn-credits | `{FN}` | Update AC-01 |
| 2 | test-acceptance | tc-acc-credits | `{TC}` | Check the lower bound |

### 2.2. ADDED
Нет изменений.

### 2.3. REMOVED
Нет изменений.

## 3. Словарь
Нет изменений.

## 4. MODIFIED
### 4.1. Lower bound
**Файл**: `{FN}`
**Раздел**: `## Acceptance`
**Тип правки**: modify-bullet
ДО:
```
{OLD}
```
ПОСЛЕ:
```
{NEW}
```

### 4.2. Negative balance
**Файл**: `{TC}`
**Раздел**: `## Шаги выполнения`
**Тип правки**: modify-bullet
ДО:
```
{OLD_EXPECTED}
```
ПОСЛЕ:
```
{NEW_EXPECTED}
```

## 5. ADDED
Нет изменений.

## 6. REMOVED
Нет изменений.

## 7. Влияние
Display balance for negative credit inputs.

## 8. Критерии приёмки
- [ ] A1. Negative balances display as zero.
- [ ] A2. Existing non-negative balances remain unchanged.
"""


def make_corpus(project, route, passport):
    root = project / "openspec/specs"
    if route == "implementation":
        write(project / ".gitignore", "/openspec/changes/**/.work/\n")
    write(root / "00-masterspec-index.md", f"# Billing\n\n[fn-credits]({FN})\n[tc-acc-credits]({TC})\n")
    passport_type = "passport-as" if route == "spec-only" else "automated-system"
    write(root / passport, f"---\ntype: {passport_type}\nslug: as-billing\n---\n# Billing\n")
    write(root / FN, "---\ntype: function\nslug: fn-credits\n"
          f"provenance:\n- docs:openspec/specs/{passport}#billing\n"
          "- docs:openspec/specs/00-masterspec-index.md#billing\ncriticality: low\n---\n"
          "- **Внешний инициатор/канал:** N/A — internal-only\nOE: N/A — internal-only\n"
          f"\n## Acceptance\n{OLD}\n")
    write(root / TC, "---\ntype: test-acceptance\nslug: tc-acc-credits\ncriticality: low\n"
          "factory: billing\nstatus: actual\n---\n"
          "# Отображение баланса\n\n## Проверяет\n- Функция: -> fn-credits\n- AC: AC-01\n"
          "\n## Классификация\n- scope: function\n- objectives: [functional]\n- path: happy\n"
          "\n## Шаги выполнения\n"
          "1. **Действие:** Запросите баланс. <!-- step:zero -->\n"
          "   **Тестовые данные:** Баланс -2.\n"
          f"{OLD_EXPECTED}\n\n"
          "2. **Действие:** Запросите баланс для каждого значения. <!-- step:nonnegative -->\n"
          "   **Тестовые данные:** Баланс 0 и 2.\n"
          "   **Ожидаемый результат:** Отображаются 0 и 2 соответственно. -> fn-credits#AC-01\n")
    if route == "implementation":
        write(project / "credits.py", "def balance(value):\n    return value\n")
        write(project / "test_credits.py", """import json
import unittest
from credits import balance


class Acceptance(unittest.TestCase):
    def test_ac01(self):
        for value, expected in [(-2, 0), (0, 0), (2, 2)]:
            with self.subTest(value=value):
                actual = balance(value)
                print("test_ac01", json.dumps([value, actual]))
                self.assertEqual(actual, expected)
""")
    run(project, "git", "init", "-q")
    run(project, "git", "config", "core.autocrlf", "false")
    run(project, "git", "config", "user.name", "Smoke Fixture")
    run(project, "git", "config", "user.email", "fixture@localhost")
    return commit(project, "Baseline for packaged MasterSpec smoke")


def commit(project, message):
    run(project, "git", "add", "--all", "--", ".", ":(exclude)**/.mspx.lock", ":(exclude)**/.mspx-sync.lock",
        ":(exclude)openspec/changes/**/.work/**")
    run(project, "git", "commit", "-qm", message)
    return run(project, "git", "rev-parse", "HEAD").stdout.strip()


def fixture_plan(installed):
    """Populate the shipped template, including its real header and divider."""
    template = installed / "skills/test-plan/templates/test-plan.md"
    text = template.read_text(encoding="utf-8-sig").partition("## Вопросы")[0]
    for pattern, value in (
        (r"^# .*", "# Баланс после корректировки"),
        (r"^### <.+>$", "### Нижняя граница"),
        (r"^(## Условия и данные\s*\n)<.+>$", r"\1Баланс клиента равен -2, 0 или 2."),
        (r"^\|(?:[ \t]*<[^|>\n]+>[ \t]*\|){5}$", PLAN_ROWS),
        (r"^(## Восстановление\s*\n)<.+>$", r"\1Чтение не изменяет баланс."),
    ):
        text, count = re.subn(pattern, value, text, flags=re.M)
        expect(count == 1, f"Cannot fill {template.name}: expected one {pattern}")
    return text


def check_fixture_plan(scripts, path, *examples):
    """Compare only checks registered by the installed parser, including every field."""
    result = run(scripts, PY, "-B", "-c", """
import json, sys
from pathlib import Path
from change_test_plan import parse
checks = parse(Path(sys.argv[1]).read_text(encoding="utf-8-sig"))
for example in sys.argv[2:]:
    parse(Path(example).read_text(encoding="utf-8-sig"))
print(json.dumps({key: [", ".join(c.basis), c.action, c.expected, c.level] for key, c in checks.items()}))
""", path, *examples)
    registered = json.loads(result.stdout)
    expect(registered.keys() == PLAN_CHECKS.keys(), f"Expected checks B1 and R1, got {list(registered)}")
    for name, fields in PLAN_CHECKS.items():
        expect(registered[name] == fields, f"{name}: registered check differs from smoke scenario: {registered[name]}")


def check_publication(root, passport):
    """Compare every published target to independent, hand-written golden files."""
    golden = Path(__file__).parent / "fixtures/credits-published"
    expected_paths = {FN, TC, "00-masterspec-index.md", passport}
    actual_paths = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    expect(actual_paths == expected_paths, f"Unexpected publication paths: {sorted(actual_paths ^ expected_paths)}")
    for name in sorted(expected_paths):
        expected = (golden / name).read_bytes().replace(b"\r\n", b"\n")
        # The two fixture routes have different, predetermined passport paths.
        if name == FN:
            expected = expected.replace(b"{passport}", passport.encode())
        actual = (root / name).read_bytes().replace(b"\r\n", b"\n")
        expect(actual == expected, f"Unexpected published document: {name}")


def spec_evidence(project, change, scripts):
    """Compare the published example with the reviewed checks before writing any PASS."""
    root = project / "openspec/specs"
    # Read the anchored steps with the packaged parser, not a local checkout.
    result = run(scripts, PY, "-B", "-c", """
import json, sys
from pathlib import Path
from norm_coverage import actions, clauses, step_fields
fn, tc = map(Path, sys.argv[1:])
steps = [(a.anchors, step_fields(a.block)) for a in actions(tc.read_text(encoding="utf-8-sig"))]
print(json.dumps([clauses("fn-credits", fn.read_bytes(), reject_duplicates=True), steps]))
""", root / FN, root / TC)
    norms, steps = json.loads(result.stdout)
    expect(norms.get("fn-credits#AC-01") == NEW.partition(". ")[2], "Published AC-01 differs from the plan")
    check_fixture_plan(scripts, change / "test-plan.md")
    evidence = []
    for name, anchor, inputs, action in (
        ("B1", "zero", [-2], "Запросите баланс."),
        ("R1", "nonnegative", [0, 2], "Запросите баланс для каждого значения."),
    ):
        selected = [fields for anchors, fields in steps if anchors == [anchor]]
        expect(len(selected) == 1, f"Expected exactly one published step #{anchor}")
        verb, data, expected = selected[0]
        expect(verb == action and data == "Баланс " + " и ".join(map(str, inputs)) + ".",
               f"{name} #{anchor}: unexpected published action or data: {verb} {data}")
        pattern = (r"Отображается баланс (-?\d+)" if len(inputs) == 1 else
                   r"Отображаются (-?\d+) и (-?\d+) соответственно")
        match = re.fullmatch(pattern + r"\. -> fn-credits#AC-01", expected)
        expect(match and list(map(int, match.groups())) == [max(0, i) for i in inputs],
               f"{name} #{anchor}: published outcome disagrees with AC-01: {expected}")
        pairs = ", ".join(f"{i} → {v}" for i, v in zip(inputs, match.groups()))
        evidence.append(f"| {name} | PASS | AC-01 and tc-acc-credits#{anchor}, {pairs} |\n")
    return "".join(evidence)


def acceptance_evidence(result):
    """Only results emitted by executed subtests can populate the report."""
    output = result.stdout + result.stderr
    expected = "FAILED (failures=1)" if result.returncode else "OK"
    expect("test_ac01" in result.stderr and result.stderr.strip().endswith("\n" + expected)
           and "skipped" not in result.stderr,
           f"test_ac01 did not complete as expected: {output}")
    pairs = [json.loads(line.removeprefix("test_ac01 ")) for line in result.stdout.splitlines()
             if line.startswith("test_ac01 ")]
    expect(len(pairs) == 3 and all(isinstance(p, list) and len(p) == 2 and all(type(n) is int for n in p)
                                   for p in pairs) and sorted(v for v, _ in pairs) == [-2, 0, 2],
           f"test_ac01 must execute exactly once for each of -2, 0 and 2: {output}")
    observed = dict(pairs)
    expect(observed[0] == 0 and observed[2] == 2 and (observed[-2] == 0) == (result.returncode == 0),
           f"test_ac01 outcomes disagree with the expected transition: {output}")
    bound = "PASS" if observed[-2] == 0 else "FAIL"
    return (f"| B1 | {bound} | test_ac01, -2 → {observed[-2]} |\n"
            f"| R1 | PASS | test_ac01, 0 → {observed[0]} and 2 → {observed[2]} |\n")


def implementation(project, change, action):
    tasks = change / "tasks.md"
    action("gate", "apply")
    replace(tasks, "[ ]", "[x]")
    action("status", next_step="verify")
    report = change / "implementation-verification.md"
    for verdict, rc in [("fail", 1), ("pass", 0)]:
        if verdict == "pass":
            action("gate", "apply")
            replace(project / "credits.py", "return value", "return max(0, value)")
        action("gate", "verify")
        checked_input = action("begin", "verify")["report_inputs"]["verify"]
        result = run(project, PY, "-B", "-m", "unittest", "-v", "test_credits", expected=rc)
        output = result.stdout + result.stderr
        evidence = acceptance_evidence(result)
        write(report, f'---\nchecked_input: "{checked_input}"\n---\n'
              f"# AC-01 implementation check\nVERDICT: {verdict.upper()}\n\n"
              f"EVIDENCE: test_ac01 checked negative, zero and positive inputs; observed exit {rc}.\n"
              f"Command: python -B -m unittest -v test_credits (project root), exit {rc}\n"
              "## Результаты тест-плана\n| ID | Результат | Свидетельство |\n|---|---|---|\n"
              f"{evidence}"
              f"```text\n{output}\n```\n")
        state = action("record", "verify", "--verdict", verdict)
        expect(state["checks"]["verify"] == verdict, str(state))
        if verdict == "fail":
            action("gate", "certify", blocked=True)
    # A changed production file must invalidate the positive verification.
    original = (project / "credits.py").read_bytes()
    write(project / "credits.py", "def balance(value):\n    return -1\n")
    action("gate", "certify", blocked=True)
    (project / "credits.py").write_bytes(original)
    action("status", next_step="certify")


def publish(project, change, scripts, action, baseline, route):
    root = project / "openspec/specs"
    action("gate", "sync")
    started = now()
    index = root / "00-masterspec-index.md"
    targets = [root / FN, root / TC, index]
    rows = [{"path": p.relative_to(root).as_posix(), "before_sha256": sha(p)}
            for p in targets]
    manifest = {"baseline_sha": baseline, "specs_root": "openspec/specs",
                "approval_basis": BASIS, "started_at": utc(started), "targets": rows}
    transaction = change / "apply-transaction.json"
    write(transaction, json.dumps(manifest, indent=2))
    replace(root / FN, OLD, NEW)
    replace(root / TC, OLD_EXPECTED, NEW_EXPECTED)
    replace(index, f"[fn-credits]({FN})", f"[fn-credits]({FN}) — AC-01 lower bound")
    oe = run(project, PY, scripts / "check-operational-envelope.py", root, "--layer", "req")
    layout = run(project, PY, scripts / "check-layout.py", project, "--check")
    expect("functions=1" in oe.stdout and "misplaced: 0" in layout.stdout, oe.stdout + layout.stdout)
    for path, row in zip(targets, rows):
        row["after_sha256"] = sha(path)
    manifest["completed_at"] = utc(now())
    write(transaction, json.dumps(manifest, indent=2))
    write(change / "apply-report.md", f"# Applied AC-01\n\nBaseline: {baseline}\n\n"
          f"Owner basis: {BASIS}\n\nManifest: apply-transaction.json\n"
          f"req check: {oe.stdout.strip()}\n\nlayout: {layout.stdout.strip()}\n"
          f"fn-credits postcondition: {NEW}\ncertification: pending\n")
    if route == "spec-only":
        replace(change / "tasks.md", "[ ]", "[x]")
    action("record", "sync", "--verdict", "pass", next_step="commit-sync")
    commit(project, "Synchronize bound-credits and its receipt")
    # A changed published target must invalidate the recorded result.
    before = (root / FN).read_bytes()
    replace(root / FN, NEW, OLD)
    action("status", next_step="inspect-sync")
    (root / FN).write_bytes(before)
    expect(NEW in (root / FN).read_text(encoding="utf-8"), "Canonical AC not published")


def exercise_cases(installed, project):
    """Run the shipped plan and migrate a copy of the frozen pre-4.2 import example."""
    kernel = installed / "skills/masterspec"
    examples = kernel / "examples"
    scripts = kernel / "scripts"
    source = installed / "skills/import-from-openspec/examples/code-factory/after"
    shutil.copytree(source, project)
    run(project, "git", "init", "-q")
    run(project, "git", "config", "core.autocrlf", "false")
    run(project, "git", "config", "user.name", "Smoke Fixture")
    run(project, "git", "config", "user.email", "fixture@localhost")
    commit(project, "Before test case migration")
    catalog = [PY, scripts / "case_catalog.py"]
    picks = json.loads(run(project, *catalog, examples / "operational-envelope-factory", "--strict",
                           "--plan", examples / "notification-plan.yaml", "--tag", "ИФТ", "--tag", "ручной",
                           "--tag", "регресс").stdout)
    expect(picks["matched"] == 1 and picks["cases"][0]["variants"][0]["readiness"] == "blocked",
           "A manual IFT variant needs an explicit permit and confirmed restore")
    migrate = [PY, scripts / "release_flow.py", "--root", project, "migrate-cases",
               "--decisions", examples / "pricing-case-decisions.yaml"]
    plan = json.loads(run(project, *migrate).stdout)
    expect(plan["changed"] == 2 and not any(item["issues"] for item in plan["files"]), str(plan))
    payload = run(project, *migrate, "--format", "change").stdout
    expect("## 4. MODIFIED" in payload and "add-section" in payload, "No native change draft")
    expect(not run(project, "git", "status", "--porcelain").stdout, "Preview modified the source")
    run(project, *migrate, "--apply", plan["fingerprint"])
    inventory = json.loads(run(project, *catalog, project / "openspec/specs", "--strict").stdout)
    expect(len(inventory["inventory"]["by_source"]) == 3 and inventory["active"] == 2, str(inventory))
    repeated = json.loads(run(project, *migrate[:-2]).stdout)
    expect(repeated["status"] == "unchanged" and not repeated["needs_review"], "Migration not idempotent")


def prepare_authoring_demo(installed, project):
    """Create a standalone local feature, starting with a pre-release legacy deadline."""
    project.mkdir(parents=True)
    kernel = installed / "skills/masterspec"
    scripts = kernel / "scripts"
    run(project, PY, installed / "skills/init/scripts/init_project.py", "--project", project)
    write(project / ".gitignore", "/request.json\n/.work/\n.mspx.lock\n.mspx-sync.lock\n")
    specs = project / "openspec/specs"
    shutil.copytree(kernel / "examples/evidence-md-v1", specs, dirs_exist_ok=True)
    write(specs / "01-requirements/01-system/as-demo.md", "---\ntype: passport-as\nslug: as-demo\n---\n# Demo\n")
    limit = specs / "01-requirements/03-nfr/nfr-demo.md"
    replace(limit, "evidence: md-v1\n", "")
    replace(limit, "# Срок регистрации причины отказа", "# Нефункциональные требования")
    replace(limit, "## НФТ NFR-AUDIT-01\n\ndeadline_s: 5", "- NFR-AUDIT-01: deadline_s: 5")
    run(project, "git", "init", "-q")
    run(project, "git", "config", "core.autocrlf", "false")
    run(project, "git", "config", "user.name", "Demo")
    run(project, "git", "config", "user.email", "demo@example.invalid")
    commit(project, "Sample before migration")
    edit = [PY, scripts / "evidence_edit.py", "--root", project]
    migrate = [*edit, "migrate", "--slug", "nfr-demo"]
    proposal = json.loads(run(project, *migrate).stdout)
    expect(proposal["changed"] == 1 and "deadline_s: 5" in proposal["files"][0]["diff"], str(proposal))
    run(project, *migrate, "--apply", proposal["fingerprint"])
    expect(json.loads(run(project, *migrate).stdout)["changed"] == 0, "Repeated migration changed the fixture")
    commit(project, "Record deadline with the existing NFR address")
    release = [PY, scripts / "release_flow.py", "--root", project]
    run(project, *release, "start", "one")
    commit(project, "Open demo release")
    run(project, *release, "feature", "audit")
    run(project, PY, scripts / "workflow.py", "--root", project, "new", "audit")
    change = project / "openspec/changes/audit"
    write(change / "proposal.md", "## Why\nСрок аудита отказа требуется изменить с 5 до 8 секунд.\n\n"
          "## What Changes\nУточняется NFR-AUDIT-01 в nfr-demo.\n\n"
          "## Impact\nПересмотру подлежит аудит в tc-int-demo.\n")
    write(change / "change.md", """# Change: audit
> **Статус**: Черновик
> **Область**: spec-only

## 1. Цель
В nfr-demo допустить регистрацию причины на шестой секунде.

## 2. Затронутые артефакты
### 2.1. MODIFIED
Нет изменений.
### 2.2. ADDED
Нет изменений.
### 2.3. REMOVED
Нет изменений.

## 3. Обратная совместимость
Ответ клиенту сохраняется. Изменение касается срока записи причины.

## 4. MODIFIED
Нет изменений.

## 5. ADDED
Нет изменений.

## 6. REMOVED
Нет изменений.

## 7. Влияние на ссылки
Шаг tc-int-demo#invalid-page использует срок nfr-demo#NFR-AUDIT-01.

## 8. Критерии приёмки изменения
- [ ] A1. Регистрация причины того же отказа за 8 секунд удовлетворяет сроку.
- [ ] A2. При регистрации позже 8 секунд срок нарушен.
""")
    commit(project, "Prepare empty audit delta for the structured authoring exercise")
    read = json.loads(run(project, *edit, "read", "audit", "nfr-demo").stdout)
    target = "nfr-demo#NFR-AUDIT-01"
    expect(read["records"] == {target: {"deadline_s": 5}}, "Unexpected initial deadline")
    write(project / "request.json", json.dumps(dict(op="set_deadline", target=target, deadline_s=8,
                                                    base_revision=read["base_revision"]), indent=2))


def exercise_authoring(installed, project):
    prepare_authoring_demo(installed, project)
    change = project / "openspec/changes/audit/change.md"
    source = project / "openspec/specs/01-requirements/03-nfr/nfr-demo.md"
    old, baseline = sha(change), sha(source)
    edit = [PY, installed / "skills/masterspec/scripts/evidence_edit.py", "--root", project]
    args = [*edit, "edit", "audit", "--request", "request.json"]
    preview = json.loads(run(project, *args).stdout)
    audit = "tc-int-demo#invalid-page/audit"
    target = "nfr-demo#NFR-AUDIT-01"
    expect(preview["target"] == target and preview["before"] == {"deadline_s": 5}
           and preview["after"] == {"deadline_s": 8}, f"Expected demo preview 5 -> 8 seconds: {preview}")
    expect(preview["impact"] == {audit: ["sources"]} and sha(change) == old, str(preview))
    apply = [*args, "--apply", preview["fingerprint"]]
    applied = json.loads(run(project, *apply).stdout)
    expect(applied == dict(preview, status="applied"), f"Applied draft differs from preview: {applied}")
    written = sha(change)
    actual = json.loads(run(project, *edit, "read", "audit", "nfr-demo").stdout)
    expect(actual["records"] == {target: {"deadline_s": 8}}
           and actual["base_revision"] == preview["after_revision"]
           and change.read_text(encoding="utf-8").splitlines().count("deadline_s: 8") == 1,
           f"Expected 8 seconds in the installed draft: {actual}")
    repeat = json.loads(run(project, *apply).stdout)
    expect(repeat.get("replay") and repeat["base_revision"] == actual["base_revision"]
           and written == sha(change) != old and sha(source) == baseline, str(repeat))
    expect(run(project, "git", "status", "--porcelain").stdout.splitlines() == [" M openspec/changes/audit/change.md"],
           "Expected only the demo draft in the working tree")
    read = json.loads(run(project, *edit, "read", "audit", "tc-int-demo").stdout)
    write(project / "request.json", json.dumps(dict(op="set_observation", target=audit, depends_on=[],
                                                    base_revision=read["base_revision"])))
    blocked = json.loads(run(project, *args, expected=1).stderr)
    expect(blocked["error"]["code"] == "would_drop" and sha(change) == written, str(blocked))


def exercise(installed, project, route, openspec):
    project.mkdir()
    scripts = installed / "skills/masterspec/scripts"
    init = installed / "skills/init/scripts/init_project.py"
    for status in ("installed", "unchanged"):
        actual = json.loads(run(project, PY, init, "--project", project).stdout)
        expect(actual["status"] == status, str(actual))
    run(project, openspec, "schema", "validate", "masterspec-v4")
    if route == "spec-only":
        passport = "01-requirements/01-system/asn-factory.md"
        branch_prefix = "release-"
    else:
        passport = "01-requirements/01-system/as-billing.md"
        branch_prefix = "release/"
    baseline = make_corpus(project, route, passport)
    if route == "spec-only":
        run(project, "git", "branch", "release-previous")
    release_one = branch_prefix + "one"
    name = "bound-credits"
    change = project / "openspec/changes" / name

    def action(verb, *arguments, next_step=None, blocked=False):
        command = [PY, scripts / "workflow.py", "--root", project, verb, name, *arguments]
        result = run(project, *command, expected=1 if blocked else 0)
        response = json.loads(result.stderr if blocked else result.stdout)
        if blocked:
            expect("error" in response, str(response))
        if next_step is not None:
            expect(response["next"] == next_step, str(response))
        return response

    def release(*args):
        return json.loads(run(project, PY, scripts / "release_flow.py", "--root", project, *args).stdout)

    preflight = release("preflight")
    expect(preflight["compatible"] and not preflight["issues"], str(preflight))
    expect(release("start", "one")["compatibility"] == preflight, "Start must report its preflight")
    commit(project, "Open release one")
    expect(release("feature", name)["pr_base"] == release_one, "Incorrect feature PR base")
    action("new", "--route", route, next_step="proposal")
    status = json.loads(run(project, openspec, "status", "--change", name, "--json").stdout)
    expect(status["schemaName"] == "masterspec-v4", str(status))
    write(change / "proposal.md", "## Why\nBalances must be non-negative.\n\n"
          "## What Changes\nClamp negative credit balances to zero in AC-01.\n\n"
          "## Impact\nDisplay balance for negative credit inputs.\n")
    action("status", next_step="change")
    write(change / "change.md", change_doc(name))
    route_input = action("status", next_step="test-plan")["route_run"]["input"]
    write(change / "route-run-20261217T1020Z.md", f"""---
type: route-run
flow: change
ts: 20261217T1020Z
route_input: "{route_input}"
---
## По элементам
| Элемент (slug) | Узел | Дозапросы | Оси с дефектами | Итераций |
|---|---|---|---|---|
| fn-credits | решение | 0 | — | 1 |
| tc-acc-credits | исполнение | 0 | — | 1 |

## Покрытие норм
| Пункт | Шаг | Вход и ожидаемый результат или обоснование |
|---|---|---|
| fn-credits#AC-01 | tc-acc-credits#zero | Баланс -2 → отображается 0 |
""")
    coverage = action("coverage")
    expect(coverage["clauses"] == ["fn-credits#AC-01"] and not coverage["errors"], str(coverage))
    action("begin", "review", blocked=True)
    action("gate", "plan", blocked=True)
    write(change / "test-plan.md", fixture_plan(installed))
    action("coverage", "--test-plan")
    registered = action("record", "test-plan", next_step="review")
    expect(registered["route_run"]["input"] == route_input and
           registered["test_plan"] == {"B1": "блокер", "R1": "блокер"},
           "The change plan must not alter the route or need an environment")
    action("gate", "sync", blocked=True)
    checked_input = action("begin", "review")["report_inputs"]["review"]
    started = now()
    run(project, PY, scripts / "check-change-scope.py", change, "--factory", project / "openspec/specs")
    preview = json.loads(run(project, PY, scripts / "change_projection.py", change).stdout)
    expect(preview["production_apply"] is False and set(preview["changed_files"]) == {FN, TC}, str(preview))
    expect(OLD in (Path(preview["baseline"]) / FN).read_text(encoding="utf-8")
           and NEW in (Path(preview["after"]) / FN).read_text(encoding="utf-8"),
           "Review copies must show the original and the proposed acceptance criterion")
    expect(OLD_EXPECTED in (Path(preview["baseline"]) / TC).read_text(encoding="utf-8")
           and NEW_EXPECTED in (Path(preview["after"]) / TC).read_text(encoding="utf-8"),
           "Review copies must show the updated result of the corresponding test step")
    write(change / "verify-report.md", review_report(started, now(), baseline, checked_input))
    action("record", "review", "--verdict", "pass", next_step="approval")
    action("gate", "sync", blocked=True)
    action("record", "approve", "--basis", BASIS, next_step="tasks" if route == "spec-only" else "design")
    action("gate", "plan")
    if route == "implementation":
        write(change / "design.md", "Use a zero lower bound in credits.balance.\n")
        action("record", "design", next_step="tasks")
    task = ("Apply the AC-01 bound to credits.balance" if route == "implementation" else
            "Publish the AC-01 bound and check the normative function and index")
    write(change / "tasks.md", f"## 1. Billing\n- [ ] 1.1 {task} TP:B1 TP:R1\n")
    action("record", "tasks", next_step="feature-pr")
    action("gate", "sync", blocked=True)
    expect(OLD in (project / "openspec/specs" / FN).read_text(encoding="utf-8"),
           "Feature planning changed normative content")
    commit(project, "Prepare feature PR with plan")
    if route == "spec-only":
        scratch = run(project, "git", "ls-files", "--others", "--exclude-standard", "--",
                      change.relative_to(project) / ".work")
        expect(scratch.stdout.strip(), "Expected an untracked review snapshot before release planning")
    run(project, "git", "switch", release_one)
    run(project, "git", "merge", "--no-ff", f"feature/one/{name}", "-m", "Merge fixture feature PR")
    action("status", next_step="release-plan")
    release("plan", "--order", name)
    baseline = commit(project, "Record sync plan")
    publish(project, change, scripts, action, baseline, route)
    evidence = spec_evidence(project, change, scripts)
    check_publication(project / "openspec/specs", passport)
    if route == "implementation":
        implementation(project, change, action)
        commit(project, "Implement AC-01 and commit its passing acceptance evidence")
    else:
        action("gate", "apply", blocked=True)
        checked_input = action("begin", "verify")["report_inputs"]["verify"]
        write(change / "implementation-verification.md",
              f'---\nchecked_input: "{checked_input}"\n---\n'
              "VERDICT: N/A\nEVIDENCE: Tracked tree contains only the OpenSpec model.\n"
              "## Результаты тест-плана\n| ID | Результат | Свидетельство |\n|---|---|---|\n"
              + evidence)
        action("record", "verify", "--verdict", "na", next_step="certify")
    action("gate", "certify")
    write(change / "certification-report.md",
          "certification: full\nEVIDENCE: Completed release verification, OE and layout checks.\n")
    action("record", "certify", "--verdict", "pass", next_step="release-complete")
    replace(project / "openspec/specs" / passport, "slug: as-billing",
            f'slug: as-billing\nmeta_model_version: "3.0"\nupdated: {now().date().isoformat()}')
    action("status", next_step="release-complete")
    previous_sha = commit(project, "Certify the completed release including verification and code")
    action("gate", "archive", blocked=True)
    expect(change.is_dir(), "Owning release lost its active package")
    moved = release("start", "two")
    expect(moved["branch"] == branch_prefix + "two", str(moved))
    expect(moved["base_commit"] == previous_sha and len(moved["archived"]) == 1, str(moved))
    archive = Path(moved["archived"][0])
    expect(not change.exists() and (archive / "certification-report.md").is_file(), "Archive incomplete")
    expect("tc-acc-credits#zero" in (archive / "test-plan.md").read_text(encoding="utf-8"),
           "Archived change lost the reviewed test plan")
    archive_cmd = [PY, installed / "skills/archive/scripts/archive_change.py", "--project", project, name]
    repeat = json.loads(run(project, *archive_cmd).stdout)
    expect(repeat["result"] == "already-archived" and Path(repeat["archive"]) == archive, str(repeat))
    commit(project, "Open successor and retain archived evidence")
    run(project, "git", "switch", release_one)
    expect(run(project, "git", "rev-parse", "HEAD").stdout.strip() == previous_sha, "Previous release moved")
    expect((change / "certification-report.md").is_file(), "Previous release lost its active package")
    action("status", next_step="release-complete")


def check_fingerprint(package):
    """Compare the full package to the trusted build inputs before extracting any code."""
    root = Path(__file__).resolve().parents[1]
    _, paths = build_extension.inventory(root)
    expected = {name: (mode, hashlib.sha256(data).hexdigest())
                for name, data, mode in build_extension.payload(root, paths)}
    actual = {}
    for entry in package.infolist():
        name = entry.filename
        expect(name not in actual, f"Duplicate file in package fingerprint: {name}")
        actual[name] = (entry.external_attr >> 16, hashlib.sha256(package.read(entry)).hexdigest())
    changed = sorted(name for name in expected.keys() | actual.keys() if expected.get(name) != actual.get(name))
    expect(not changed, f"Package fingerprint differs from this checkout: {', '.join(changed)}")
    manifest = json.dumps(actual, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(manifest).hexdigest()


def check_test_plan_artifacts(package):
    """Check the release contract independently of the source inventory."""
    files = {
        "commands/mspx-test-plan.md": ("`mspx:test-plan`",),
        "skills/test-plan/SKILL.md": ("templates/test-plan.md", "examples/pagination.md", "examples/spec-only.md"),
        "skills/test-plan/templates/test-plan.md": ("## Условия и данные", "## Проверки", "## Восстановление"),
        "skills/test-plan/examples/pagination.md": ("## Проверки",),
        "skills/test-plan/examples/spec-only.md": ("## Проверки",),
        "skills/init/assets/masterspec-v4/templates/test-plan.md": ("/mspx-test-plan",),
        "skills/init/assets/masterspec-v4/schema.yaml": ("id: test-plan", "test-plan.md"),
        "skills/masterspec/references/evidence-md-v1.md": ("evidence: md-v1", "## Факты наблюдений", "elapsed_s="),
        "skills/masterspec/references/evidence-edit.md": ("evidence-edit/v1", "## Миграция", "base_revision"),
        "skills/masterspec/scripts/evidence_profile.py": ("md-v1",),
        "skills/masterspec/scripts/evidence_review.py": ("review_required",),
        "skills/masterspec/scripts/evidence_commands.py": ("evidence-edit/v1", "initialize", "set_observation", "set_deadline"),
        "skills/masterspec/scripts/evidence_edit.py": ("check_projection", "base_revision"),
        "skills/masterspec/scripts/evidence_migration.py": ("case_sections", "norm_sections"),
    }
    # This list belongs to the release contract, not to the candidate archive.
    for path in ("01-requirements/02-functions/fn-list.md", "01-requirements/03-nfr/nfr-demo.md",
                 "01-requirements/08-test-cases/tc-acc-list.md", "02-specifications/02-scenarios/scn-validation.md",
                 "02-specifications/03-algorithms/alg-page.md", "02-specifications/08-test-cases/tc-flt-validation.md",
                 "02-specifications/08-test-cases/tc-int-demo.md"):
        files["skills/masterspec/examples/evidence-md-v1/" + path] = ("slug: " + Path(path).stem,)
    for path, markers in files.items():
        expect(package.namelist().count(path) == 1, f"Missing or duplicate packaged file: {path}")
        body = package.read(path).decode("utf-8-sig")
        expect(all(marker in body for marker in markers), f"Incomplete packaged file: {path}")
        if path == "skills/test-plan/SKILL.md":
            expect(re.search(r"(?m)^name: test-plan\s*$", body), f"Invalid skill name in {path}")


def check_evidence_example(installed):
    """Run the shipped reader and compare its output with the example's fixed contract."""
    kernel = installed / "skills/masterspec"
    result = run(kernel / "scripts", PY, "-B", "-c", r"""
import json, sys
from pathlib import Path
from case_index import read_snapshot
from change_test_plan import Check, check_results
from evidence_review import review
snapshot = read_snapshot(Path(sys.argv[1]))
checks = {key: Check((step,), "блокер", "Запросить список", "Получить отказ")
          for key, step in (("T", "tc-int-demo#invalid-page"), ("A", "tc-acc-list#limit"))}
view = review(snapshot, snapshot, checks, "")
bindings = {key: [item["after"]["refs"], sorted(item["after"]["depends_on"])]
            for key, item in view["observations"].items()}
def probe(value, observation):
    body = f'''## Результаты тест-плана
| ID | Результат | Свидетельство |
|---|---|---|
| T | PASS | Запрос отклонён |
| A | PASS | Клиент видит причину |

## Факты наблюдений
| Проверка | Наблюдение | Источник | Результат | Факт |
|---|---|---|---|---|
| T | tc-int-demo#invalid-page/response | исполнение | PASS | {observation} |
| T | tc-int-demo#invalid-page/audit | исполнение | PASS | Причина записана, elapsed_s={value} |
| A | tc-acc-list#limit/reason | исполнение | PASS | Видна причина отказа |
'''
    try:
        check_results(body, checks, facts=view["facts"], route="implementation")
    except ValueError as exc:
        return next((item for item in ("expected elapsed_s", "actual evidence") if item in str(exc)), str(exc))
    return "accepted"

probes = [probe("5,0", "Отказ 403"), probe("5,9", "Отказ 403"), probe("4", "PASS<br>OK")]
print(json.dumps(dict(errors=view["errors"], facts=view["facts"], bindings=bindings, probes=probes)))
""", kernel / "examples/evidence-md-v1")
    actual = json.loads(result.stdout)
    reason = "tc-acc-list#limit/reason"
    response = "tc-int-demo#invalid-page/response"
    audit = "tc-int-demo#invalid-page/audit"
    limit = "nfr-demo#NFR-AUDIT-01"
    expected = {
        "errors": [],
        "probes": ["accepted", "expected elapsed_s", "actual evidence"],
        "bindings": {reason: [["fn-list#AC-06"], []], response: [["alg-page#rule-9", "tc-flt-validation/FLT-003"], []],
                     audit: [[limit], ["response"]]},
        "facts": {reason: {"checks": ["A"], "deadlines": {}}, response: {"checks": ["T"], "deadlines": {}},
                  audit: {"checks": ["T"], "deadlines": {limit: 5}}},
    }
    expect(actual == expected, f"Unexpected installed md-v1 observations: {actual}")


def check_installed_examples(installed, temp):
    examples = installed / "skills/test-plan/examples"
    filled = temp / "test-plan.md"
    write(filled, fixture_plan(installed))
    check_fixture_plan(installed / "skills/masterspec/scripts", filled,
                       examples / "pagination.md", examples / "spec-only.md")
    check_evidence_example(installed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path, help="packaged MasterSpec 4 extension")
    args = parser.parse_args()
    openspec = shutil.which("openspec")
    if not openspec:
        parser.error("OpenSpec CLI must be on PATH (tested with 1.13.2)")
    with tempfile.TemporaryDirectory(prefix="mspx-smoke-") as temp:
        temp = Path(temp)
        installed = temp / "extension"
        with ZipFile(args.zip) as package:
            check_test_plan_artifacts(package)
            fingerprint = check_fingerprint(package)
            print(f"PASS package fingerprint SHA256={fingerprint}", flush=True)
            package.extractall(installed)
        check_installed_examples(installed, temp)
        print("PASS md-v1: installed acceptance, response and dependent audit with a 5 s deadline", flush=True)
        exercise_authoring(installed, temp / "authoring")
        print("PASS structured authoring: migration, preview, draft write, replay and retained dependency", flush=True)
        exercise_cases(installed, temp / "migration")
        print("PASS cases: plan filters, legacy preview, change export, direct migration and strict coverage", flush=True)
        for route in ("spec-only", "implementation"):
            exercise(installed, temp / route, route, openspec)
            print(f"PASS {route}: packaged init, test-plan, review, feature planning, release merge, sync, verification, certification and successor rollover",
                  flush=True)
    print("Implementation acceptance test: FAIL before code change, PASS after; stale gates blocked.")
    print("Fixture inputs: agent-authored documents, semantic review verdict and owner's consent. "
          "The script uses a local merge in place of the PR host and performs the documented sync writes.")


if __name__ == "__main__":
    main()
