"""Show that the acceptance tests detect disabled coverage guards in a disposable copy."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
ROW = "test_plan_rows.py::PlanRowsTest::test_"
MUTATIONS = [
    ("1", "norm_coverage.py", [("token.findall(value)", "token.findall(value.partition(' ')[0])")],
     ROW + "hierarchical_number_requires_the_norm_itself"),
    ("2", "norm_coverage.py", [("required.update(keys or prior | current)", "required.update(keys)")],
     ROW + "scope_edit_requires_every_norm_in_the_document"),
    ("3", "change_test_plan.py", [('if c.level != "наблюдение" for ref in c.basis', 'for ref in c.basis')],
     ROW + "observation_alone_cannot_cover_a_norm"),
    ("4a", "norm_coverage.py", [('_step_result(index.data, link, plan=index.plan)', '""')],
     ROW + "each_step_must_exist_and_remain_active"),
    ("4b", "norm_coverage.py", [('meta.get("status") == "deprecated" or ', '')],
     ROW + "each_step_must_exist_and_remain_active"),
    ("5a", "change_test_plan.py", [("all(STEP.fullmatch(v) for v in steps)", "True")],
     ROW + "missing_case_requires_a_reason_and_exposes_the_debt"),
    ("5b", "change_test_plan.py", [("reason not in EMPTY", "True")],
     ROW + "missing_case_requires_a_reason_and_exposes_the_debt"),
    ("6", "workflow.py", [("key(route_input, self.route_identity, self.plan_sources)",
                             "key(route_input, self.route_identity)")],
     "test_change_test_plan.py::PlanWorkflowTests::test_review_binds_the_revision_of_each_norm_in_the_plan"),
]


def run(scripts, tests, *, mutated=False):
    env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONIOENCODING="utf-8")
    result = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "--tb=short", "--color=no",
                             *("tests/" + test for test in tests)], cwd=scripts, env=env,
                            capture_output=True, encoding="utf-8", timeout=90)
    if result.returncode != int(mutated) or (mutated and "AssertionError" not in result.stdout):
        raise RuntimeError(f"Unexpected result for {tests}, exit {result.returncode}\n{result.stdout}{result.stderr}")
    if mutated:
        return next(line.strip() for line in result.stdout.splitlines() if "AssertionError" in line)
    return result.stdout.strip().splitlines()[-1]


def main():
    with tempfile.TemporaryDirectory() as work:
        skills = Path(work) / "skills"
        shutil.copytree(ROOT / "skills", skills, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
        scripts = skills / "masterspec" / "scripts"
        tests = list(dict.fromkeys(test for _, _, _, test in MUTATIONS))
        print("Baseline:", run(scripts, tests))
        for number, filename, replacements, test in MUTATIONS:
            path = scripts / filename
            source = mutant = path.read_text(encoding="utf-8")
            for old, new in replacements:
                if mutant.count(old) != 1:
                    raise RuntimeError(f"{number}: expected one occurrence of {old!r} in {filename}")
                mutant = mutant.replace(old, new)
            path.write_text(mutant, encoding="utf-8")
            print(f"{number} detected by {test}: {run(scripts, [test], mutated=True)}")
            path.write_text(source, encoding="utf-8")


if __name__ == "__main__":
    main()
