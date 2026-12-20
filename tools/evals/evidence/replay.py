"""Replay saved-release scenarios on old and candidate code in disposable repositories.

Run python -B replay.py PATH-TO-EXTENSION.zip --report result.json inside a trusted checkout.
The original c1f0cbf must be available to git archive. Never use an untrusted extension.
"""
from pathlib import Path
import argparse
import hashlib
from io import BytesIO
import json
import os
import subprocess
import sys
import tempfile
import time
import zipfile

BASELINE = "c1f0cbfd065a3a7df675cbff42dc58b5a09e6de9"
R8 = "9b9c77b00ba882def7b925474b0166340ec3c63d"
R11 = "cb7e90046dee4214ae5784e278fa5ffdf76b8d9f"
LIMIT = "nfr-queue#NFR-PERF-01"
AC_RESULT = "Множества совпадают. -> fn-send#AC-01"
NFR_RESULTS = {
    "header": f"\n\n   | Итог | Срок -> {LIMIT} |\n   |---|---|\n   | {AC_RESULT} | |",
    "html-header": (f"\n\n   <table><thead><tr><th>Итог</th><th>Срок -> {LIMIT}</th></tr></thead>"
                    f"<tr><td>{AC_RESULT}</td><td></td></tr></table>"),
    "ordinal": f"\n\n   | № | Итог | Основание |\n   |---|---|---|\n   | 1 | | -> {LIMIT} -> fn-send#AC-01 |",
    "ellipsis": f" {AC_RESULT}\n   … -> {LIMIT}",
    "empty-cell": f"\n\n   | Итог | Срок |\n   |---|---|\n   | {AC_RESULT} | -> {LIMIT} |",
    "empty-html": (f"\n\n   <table><tr><th>Итог</th><th>Срок</th></tr>"
                   f"<tr><td>{AC_RESULT}</td><td> -> {LIMIT}</td></tr></table>"),
    "verdict": f"\n   - {AC_RESULT}\n   - PASS -> {LIMIT}",
    **{name: (f"\n\n   | {title} | Ожидаемый результат | Основание |\n   |---|---|---|\n"
              f"   | {value} | | -> {LIMIT} -> fn-send#AC-01 |")
       for name, title, value in (("test-id", "ID", "T1"), ("action", "Действие", "Запросите расчёт."),
                                  ("metric", "Показатель", "Срок обработки"),
                                  ("count", "Число записей", "43 000"))},
    "duration": (f"\n\n   | № | Итог | Основание |\n   |---|---|---|\n"
                 f"   | 1 | 30 минут | -> {LIMIT} -> fn-send#AC-01 |"),
}
LINK = "tc-int-demo#invalid-page"
FAULT = "tc-flt-validation/FLT-003"
PATH = "02-specifications/08-test-cases/tc-int-demo.md"
EXPECTED = "Отказ 403. -> " + FAULT
MARK = "<!-- step:invalid-page -->"
STEP = f"""## Шаги выполнения
1. **Действие:** Запросить. {MARK}
   **Тестовые данные:** 150
   **Ожидаемый результат:** {EXPECTED}
"""
ARROW = "-> " + FAULT
CASES = {
    "normal": STEP,
    "table": STEP.replace(" " + ARROW, "\n\n   | Код | Основание |\n   |---|---|\n   | 403 | " + ARROW + " |"),
    "post-setext": STEP.replace("\n1.", "\n\nПостусловия\n-----------\n\n1."),
    "reference": STEP.replace(" " + EXPECTED, f'\n\n   [архив]: ./old.md "{EXPECTED} в версии 4.1"'),
    "comment-after-span": STEP.replace(ARROW, f"`один\n   ` <!-- {ARROW} --> `два\n   `"),
    "wrapped-pre": STEP.replace(" " + ARROW, f"\n\n   <div><pre><code>{ARROW} </code></pre></div>"),
    "quoted-deferred": STEP.replace(" Отказ 403.", "\n   > DEFERRED"),
    "inline-html-code": STEP.replace(MARK, f"<code>{MARK}</code>"),
    "hidden-steps": STEP.replace("\n1.", "\n\n<div hidden>\n\n1.") + "\n</div>\n",
    "html-h2": STEP.replace("\n1.", "\n\n<h2>Постусловия</h2>\n\n1."),
    "only-generic": STEP.replace(" Отказ 403.", "\n   - успешно\n   - корректно"),
}


def require(condition, info):
    if not condition:
        raise ValueError(info)


def tree(c):
    return (c.git("rev-parse", "HEAD"), c.git("status", "--porcelain", "--untracked-files=all"),
            {str(p.relative_to(c.root)): hashlib.sha256(p.read_bytes()).hexdigest()
             for p in (c.root / "openspec").rglob("*") if p.is_file()})


def replay(suite, kernel, name):
    scenario = suite.PlanWorkflowTests()
    c = suite.fixtures.WorkflowTest()
    scenario.c = c
    try:
        if name == "last-obligation" or name in NFR_RESULTS:
            scenario.publish_case(*scenario.prepare_drain(proposed_result=NFR_RESULTS.get(name)))
            return check_status(c, kernel, name)
        c.fixture(open_release=False)
        demo = Path(__file__).resolve().parents[3] / "skills/masterspec/examples/evidence-md-v1"
        for path in demo.rglob("*.md"):
            target = path.relative_to(demo).as_posix()
            if target == PATH or target.startswith("01-"):
                continue
            text = path.read_text(encoding="utf-8").replace(" в срок -> nfr-demo", "")
            c.write(c.specs / target, text)
        # A document-level link is enough for the old OE reciprocity check.
        # It never confirms the step. D1 requires the FLT on the result too.
        c.write(c.specs / PATH, "---\ntype: test-integration\nslug: tc-int-demo\nfactory: demo\n"
                "status: draft\ncriticality: high\n---\n# Проверка запроса\n\n"
                f"## Проверяет\n\nОтказ -> {FAULT}\n\n" + CASES[name])
        c.commit("Legacy case")
        suite.flow.release.start(c.root, "one")
        c.commit("Release")
        suite.flow.release.feature(c.root, "send")
        c.staged()
        c.write_route()
        c.start_review(", ".join(("fn-send", LINK, FAULT)))
        c.write_review()
        c.cli("record", "review")
        c.cli("record", "approve", "--basis", "Fixture owner confirmed")
        c.write(c.change / "tasks.md", "## 1. Доставка\n- [ ] Передать TP:D1\n")
        c.cli("record", "tasks")
        c.integrate()
        c.publish()
        return check_status(c, kernel, name)
    finally:
        c.doCleanups()


def check_status(c, kernel, name):
    require(c.verified()["next"] == "certify", name)
    c.commit("Verified on baseline")
    require(c.certified()["next"] == "release-complete", name)
    c.commit("Original full certificate")
    old = c.cli("status")
    require(old["next"] == "release-complete", old)
    before = tree(c)
    run = subprocess.run([sys.executable, "-B", kernel, "--root", c.root, "status", c.change.name],
                         capture_output=True, encoding="utf-8", timeout=90)
    require(run.returncode == 0, (run.stdout, run.stderr))
    actual = json.loads(run.stdout)
    require(before == tree(c), "reading status changed a completed release")
    expected = "release-complete" if name in ("normal", "table", "duration", "count") else "verify"
    checks = actual["checks"]
    require(checks["sync"] == "pass" and actual["next"] == expected, actual)
    if expected == "verify":
        require(all(checks[k] == "stale" for k in ("test_plan", "verify", "certify")), actual)
    if name == "last-obligation":
        require("nfr-queue#NFR-PERF-01: lost the last test step" in actual["reason"], actual)
    if name in NFR_RESULTS and expected == "verify":
        require("observable result" in actual["reason"], actual)
    return dict(previous=old["next"], current=actual["next"], history_unchanged=True,
                checks=checks, reason=actual["reason"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("extension", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--cases", nargs="+", choices=list(CASES), default=list(CASES))
    group.add_argument("--last-obligation", action="store_true", help="replay the R8-1 release on 9b9c77b")
    group.add_argument("--nfr-results", action="store_true", help="replay R11-2 releases on cb7e900")
    args = parser.parse_args()
    start = time.perf_counter()
    os.environ.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
                      GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    root = Path(__file__).resolve().parents[3]
    baseline = R8 if args.last_obligation else R11 if args.nfr_results else BASELINE
    names = ["last-obligation"] if args.last_obligation else NFR_RESULTS if args.nfr_results else args.cases
    report = dict(baseline=baseline, sha256=hashlib.sha256(args.extension.read_bytes()).hexdigest(), cases={})
    with tempfile.TemporaryDirectory(prefix="mspx-transition-") as tmp:
        temp = Path(tmp)
        old = subprocess.check_output(["git", "archive", "--format=zip", baseline], cwd=root)
        with zipfile.ZipFile(BytesIO(old)) as z:
            z.extractall(temp / "old")
        with zipfile.ZipFile(args.extension) as z:
            z.extractall(temp / "candidate")
        kernel = temp / "candidate/skills/masterspec/scripts/workflow.py"
        scripts = temp / "old/skills/masterspec/scripts"
        if args.last_obligation or args.nfr_results:
            # Supply only the new fixture driver, leaving all baseline
            # production code and its validators untouched.
            driver = "tests/test_change_test_plan.py"
            (scripts / driver).write_bytes((root / "skills/masterspec/scripts" / driver).read_bytes())
        sys.path.insert(0, str(scripts / "tests"))
        import test_change_test_plan as suite
        require(Path(suite.flow.__file__).resolve().is_relative_to(scripts), "unexpected baseline")
        for name in names:
            try:
                result = replay(suite, kernel, name)
            except Exception as exc:
                result = dict(error=str(exc))
            print(name, result.get("current", result.get("error", "")[:600]), flush=True)
            report["cases"][name] = result
            report["seconds"] = round(time.perf_counter() - start, 2)
            args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return int(any("error" in result for result in report["cases"].values()))


if __name__ == "__main__":
    sys.exit(main())
