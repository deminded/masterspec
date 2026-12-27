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


# Release 5 guards. Each mutation changes one policy or removes one edge,
# and must fail its own test on a clean copy of the complete example.
SCOPE = "test_release_scope.py::ProjectionTest::test_"
SCENARIO = "test_scenario_coverage.py::ScenarioCoverage::test_"
API = "test_operation_codes.py::OpenApiCodes::test_"
UPGRADE = "test_factory_upgrade.py::UpgradeTests::test_"
MUTATIONS += [
    ("5.0-basis", "scenario_coverage.py", [("users[target].add(slug)", "pass")],
     SCOPE + "rule_owners_survive_removal_of_the_last_reference"),
    ("5.0-sequence", "release_scope.py", [("projected=live != before", "projected=False")],
     SCOPE + "second_package_edits_an_unpublished_addition"),
    ("5.0-outcome", "scenario_coverage.py", [('{"unknown-outcome", "duplicate", "restart"}', '{"duplicate", "restart"}')],
     SCOPE + "write_modes_are_independent"),
    ("5.0-duplicate", "scenario_coverage.py", [('{"unknown-outcome", "duplicate", "restart"}', '{"unknown-outcome", "restart"}')],
     SCOPE + "write_modes_are_independent"),
    ("5.0-restart", "scenario_coverage.py", [('{"unknown-outcome", "duplicate", "restart"}', '{"unknown-outcome", "duplicate"}')],
     SCOPE + "write_modes_are_independent"),
    ("5.0-unknown-code", "scenario_coverage.py", [('modes.add("unknown-code")', "pass")],
     SCENARIO + "internal_read_and_reasons"),
    ("5.0-second-call", "scenario_coverage.py", [("for point, required in expected.items():",
                                                 "for point, required in list(expected.items())[:1]:")],
     SCENARIO + "second_call_has_its_own_matrix_and_non_mutating_calls_need_no_write_modes"),
    ("5.0-oe", "scenario_coverage.py", [("(outcomes | facets) - steps.keys()", "outcomes - steps.keys()")],
     SCENARIO + "direct_oe_step_and_unrelated_legacy_debt"),
    ("5.0-transition", "scenario_coverage.py", [("if ref.startswith(slug + \"#\"):", "if False:")],
     SCENARIO + "workflow_transition_disappears_or_loses_last_step"),
    ("5.0-format", "operation_codes.py", [("str(fmt).strip().lower()", "str(fmt).strip()")],
     API + "format_case_does_not_authorize_fictional_operations"),
    ("5.0-enum", "operation_codes.py", [("if not imported and operation not in exceptions:", "if False:")],
     API + "composed_constraints_are_checked_at_the_property_address"),
    ("5.0-pointer", "operation_codes.py", [("if pointer and (imported or operation in exceptions):", "if False:")],
     API + "exact_imported_field_ignores_nested_status_code"),
    ("5.0-urls", "factory_upgrade.py", [("known if URL.fullmatch(value) else items", "text if URL.fullmatch(value) else items")],
     UPGRADE + "exact_repository_url_header_name_and_permissions"),
    ("5.0-machine-link", "factory_upgrade.py", [('if not slugs:', 'if not slugs or not name.endswith(".md"):')],
     UPGRADE + "map_references_in_contract_and_approved_repair"),
    ("5.0-trace", "factory_upgrade.py", [("for i in test_columns:", "for i in ():")],
     UPGRADE + "trace_test_column_cannot_disappear_without_a_marker"),
    ("5.0-drift", "drift.py", [('require(not dirty, "Commit drift settings', 'require(True, "Commit drift settings'),
                               (' or git(root, "ls-tree", "HEAD", "--", "openspec/" + CONFIG)', '')],
     "test_drift.py::DriftTests::test_certify_refuses_a_bypass_with_fresh_reports"),
    ("5.0-recover", "release_scope.py", [('    ensure(not errors, "\\n".join(errors))', "    pass")],
     UPGRADE + "recover_discrepancies_and_stamp_require_actual_migration"),
    ("5.0-ci-filters", "drift.py", [("sorted(set(files) | set(working_files(root, repo, old, diff)))", "files")],
     "test_drift.py::DriftTests::test_ci_filters_cannot_hide_working_code"),
    ("5.0-reopen", "workflow.py", [('self.state["certify"].get("formula") == 5', "False")],
     UPGRADE + "recover_discrepancies_and_stamp_require_actual_migration"),
    ("5.0-stamp", "factory_upgrade.py", [("not tracked and _index_without_map(index) == index", "True")],
     UPGRADE + "recover_discrepancies_and_stamp_require_actual_migration"),
]


def run(scripts, tests, *, mutated=False):
    env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONIOENCODING="utf-8")
    result = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "--tb=short", "--color=no",
                             *("tests/" + test for test in tests)], cwd=scripts, env=env,
                            capture_output=True, encoding="utf-8", timeout=240)
    if result.returncode != int(mutated) or (mutated and "AssertionError" not in result.stdout):
        raise RuntimeError(f"Unexpected result for {tests}, exit {result.returncode}\n{result.stdout}{result.stderr}")
    if mutated:
        return next(line.strip() for line in result.stdout.splitlines() if "AssertionError" in line)
    return result.stdout.strip().splitlines()[-1]


def main():
    with tempfile.TemporaryDirectory() as work:
        skills = Path(work) / "skills"
        shutil.copytree(ROOT / "skills", skills, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
        shutil.copytree(ROOT / "tools/fixtures/oe-run", Path(work) / "tools/fixtures/oe-run",
                        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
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
