"""Time a real change to a deadline and the loss of a last legacy obligation."""
from pathlib import Path
import json
import subprocess
import sys
import time

root = Path(__file__).resolve().parents[3]
scripts = root / "skills/masterspec/scripts"
sys.path.insert(0, str(scripts / "tests"))
import test_change_test_plan as suite

fixtures = suite.fixtures

demo = scripts.parent / "examples/evidence-md-v1"


def measure(c, *, error=None):
    """Include process startup and projection, exclude project creation and read-only checks."""
    times = []

    def snapshot():
        return {p.relative_to(c.root): p.read_bytes() for p in (c.root / "openspec").rglob("*") if p.is_file()}

    before = snapshot()
    for _ in range(5):
        start = time.perf_counter()
        job = subprocess.run([sys.executable, "-B", scripts / "workflow.py", "--root", c.root,
                              "coverage", "send", "--test-plan"], capture_output=True, encoding="utf-8")
        times.append(round(time.perf_counter() - start, 3))
        report = json.loads(job.stderr if job.returncode else job.stdout)
        if error:
            if not job.returncode or error not in report.get("errors", []):
                raise ValueError(f"expected a precise refusal about {error}, received {report.get('errors')}")
        elif job.returncode:
            raise RuntimeError(report.get("errors", report))
        evidence = report["evidence"]
        if error:
            path = "02-specifications/08-test-cases/tc-int-drain.md"
            row = evidence["case_ledger"][path]
            if (row["before"]["steps"]["drain"] != ["fn-send#AC-01", "nfr-queue#NFR-PERF-01"]
                    or row["after"]["steps"]["drain"] != ["fn-send#AC-01"]):
                raise ValueError("unexpected remaining legacy obligations")
        elif len(evidence["observations"]) != 10 or len(evidence["review_required"]) != 4:
            raise ValueError("unexpected review scope")
    after = snapshot()
    if after != before:
        raise ValueError("diagnostics modified the input")
    return dict(seconds=times, median=sorted(times)[2], maximum=max(times),
                extra_files=len(after.keys() - before.keys()), ok=max(times) <= 10,
                review_required=sorted(evidence["review_required"]), errors=report["errors"])


def deadline():
    c = fixtures.WorkflowTest()
    try:
        c.fixture(open_release=False)
        names = ["tc-int-page-red", "tc-int-page-green", "tc-int-page-blue"]
        for path in demo.rglob("*.md"):
            target = path.relative_to(demo).as_posix()
            if path.name.startswith(("fn-", "tc-acc-")):
                continue
            text = path.read_text(encoding="utf-8")
            if path.name == "tc-int-demo.md":
                for i, name in enumerate(names):
                    body = text.replace("tc-int-demo", name).replace("page_size=150", f"page_size={150 + i}").rstrip()
                    body += "\n- reason (зависит от response): Причина ответа совпадает с правилом. -> alg-page#rule-9\n"
                    if i == 2:
                        body += "- trace (зависит от audit): Запись с указанной причиной видна при сверке. -> nfr-demo#NFR-AUDIT-01\n"
                    c.write(c.specs / target.replace("tc-int-demo", name), body)
            else:
                c.write(c.specs / target, text.replace("-> tc-int-demo", ", ".join("-> " + n for n in names)))
        c.commit("Ten observations")
        fixtures.flow.release.start(c.root, "one")
        c.commit("Release")
        fixtures.flow.release.feature(c.root, "send")
        nfr = "01-requirements/03-nfr/nfr-demo.md"
        limit = "nfr-demo#NFR-AUDIT-01"
        fault = "tc-flt-validation/FLT-003"
        c.staged(outcome="deadline_s: 8")
        draft = c.change / "change.md"
        c.write(draft, draft.read_text(encoding="utf-8").replace(fixtures.TARGET, nfr)
                .replace("function | fn-send", "nfr | nfr-demo").replace("## Delivery", "## НФТ NFR-AUDIT-01"))
        route = c.write_route("nfr-demo")
        steps = [n + "#invalid-page" for n in names]
        c.write(route, route.read_text(encoding="utf-8") +
                "\n## Покрытие норм\n" + "".join(f"| {limit} | {step} | Отказ и аудит. | {fault} |\n" for step in steps))
        c.write(c.change / "test-plan.md", fixtures.PLAN.replace("fn-send", ", ".join([limit, *steps, fault])))
        return dict(observations=10, cases=3, changed=4, **measure(c))
    finally:
        c.doCleanups()


def loss():
    test = suite.PlanWorkflowTests()
    try:
        test.setUp()
        test.prepare_drain()
        return dict(cases=1, **measure(test.c, error="nfr-queue#NFR-PERF-01: lost the last test step"))
    finally:
        test.doCleanups()


def main():
    report = dict(command="workflow.py coverage send --test-plan", python=sys.version, budget_seconds=10,
                  deadline=deadline(), last_obligation=loss())
    report["ok"] = report["deadline"]["ok"] and report["last_obligation"]["ok"]
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
