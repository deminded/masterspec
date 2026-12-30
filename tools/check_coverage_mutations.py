"""Show that the acceptance tests detect disabled coverage guards in a disposable copy."""
import argparse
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
DRIFT = "test_drift.py::DriftTests::test_"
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
    ("5.0-pointer", "operation_codes.py", [("if pointer and name != pointer:", "if False:")],
     API + "exact_imported_field_ignores_nested_status_code"),
    ("5.0-urls", "factory_upgrade.py", [("known if URL.fullmatch(value) else items", "text if URL.fullmatch(value) else items")],
     UPGRADE + "exact_repository_url_header_name_and_permissions"),
    ("5.0-machine-link", "factory_upgrade.py", [('if not slugs:', 'if not slugs or not name.endswith(".md"):')],
     UPGRADE + "map_references_in_contract_and_approved_repair"),
    ("5.0-trace", "factory_upgrade.py", [("for i in test_columns:", "for i in ():")],
     UPGRADE + "trace_test_column_cannot_disappear_without_a_marker"),
    ("5.0-drift", "drift.py", [('require(not dirty, "Commit drift settings', 'require(True, "Commit drift settings'),
                               (' or git(root, "ls-tree", "HEAD", "--", "openspec/" + CONFIG)', '')],
     DRIFT + "certify_refuses_a_bypass_with_fresh_reports"),
    ("5.0-recover", "release_scope.py", [('    ensure(not errors, "\\n".join(errors))', "    pass")],
     UPGRADE + "recover_discrepancies_and_stamp_require_actual_migration"),
    ("5.0-ci-filters", "drift.py", [("sorted(set(files) | set(working_files(root, repo, old, diff)))", "files")],
     DRIFT + "ci_filters_cannot_hide_working_code"),
    ("5.0-reopen", "workflow.py", [('self.state["certify"].get("formula") == 5', "False")],
     UPGRADE + "recover_discrepancies_and_stamp_require_actual_migration"),
    ("5.0-fault-step", "scenario_coverage.py",
     [('if not any(step.startswith(case + "#") for step in steps.get(key, ())):', 'if False:')],
     SCENARIO + "fault_requires_direct_result_in_the_named_integration_case"),
    ("5.0-run-revision", "oe_evidence.py", [(' and revisions[row["root"]] == row["revision"]', '')],
     "tools/tests/test_oe_run.py::LabelEvidence::test_run_revision_must_match_each_claim_even_when_code_is_unchanged"),
    ("5.0-old-decisions", "drift.py", [("updated = set(records) if checkpoint else set()", "updated = set()")],
     DRIFT + "old_certificate_replays_committed_decisions_without_cursor"),
    ("5.0-declared-settings", "drift.py", [("require(not (declared or pins or git(root,", "require(not (pins or git(root,")],
     DRIFT + "declared_commits_require_settings_even_after_committed_deletion"),
    ("5.0-recovery-placeholder", "release_scope.py", [("substantive(resolution)", "resolution.strip()")],
     UPGRADE + "recover_discrepancies_and_stamp_require_actual_migration"),
    ("5.0-quoted-notation", "scenario_coverage.py",
     [('notation_of(text) in DIAGRAM_NOTATIONS', 're.search(r"(?m)^notation:.*(workflow|sequence|bpmn)", text)')],
     SCENARIO + "quoted_notation_keeps_diagram_dependencies_in_both_revisions"),
    ("5.0-node-class", "scenario_notation.py", [("(?:{_NODE_CLASS})*", "")],
     SCENARIO + "workflow_classes_cannot_hide_transitions"),
    ("5.0-integration-revision", "drift.py",
     [('git(target, "update-ref", ref, project)',
       'require(resolve(source, ref) == project, "Integration branch moved")\n        git(target, "update-ref", ref, project)')],
     DRIFT + "hotfix_on_main_after_the_certified_release"),
    ("5.0-mermaid-link", "factory_upgrade.py", [('if "mermaid" in text.casefold():', "if False:")],
     UPGRADE + "mermaid_click_blocks_map_removal"),
    ("5.0-map-directory", "factory_upgrade.py",
     [('return target == OLD or target.startswith(OLD + "/")', 'return target.startswith(OLD + "/")')],
     UPGRADE + "directory_url_blocks_map_removal"),
    ("5.0-stamp", "factory_upgrade.py", [("not tracked and _index_without_map(index) == index", "True")],
     UPGRADE + "recover_discrepancies_and_stamp_require_actual_migration"),
]


MUTATIONS += [
    ("review-inputs", "workflow.py", [("review_files_match(self.master_files, before, after)", "True")],
     "test_workflow_v4.py::WorkflowTest::test_pass_requires_the_same_reviewed_inputs_even_if_bytes_are_restored"),
    ("review-noop", "change_projection.py", [("require(planned[name] != baseline[name],", "require(True,")],
     "test_workflow_v4.py::WorkflowTest::test_review_rejects_an_unchanged_modified_target_before_approval"),
    ("api-conditional", "operation_codes.py", [('if "if" in schema:', 'if False:')],
     API + "conditional_enum_is_checked_in_both_branches"),
    ("api-one-of", "operation_codes.py", [("if validator.is_valid(code)", "if True")],
     API + "one_of_excludes_candidates_that_match_two_branches"),
    ("dmn-context", "norm_coverage.py", [("or old_context.get(key) != new_context.get(key)", "")],
     "test_norm_coverage.py::PlanCoverageTests::test_dmn_context_and_rule_edits_are_independent"),
    ("scenario-examples", "scenario_coverage.py", [("body = _link_prose(document)", 'body = "\\n".join(document.lines)')],
     SCENARIO + "inline_call_examples_are_not_dependencies_but_formatted_targets_are"),
    ("js-regex", "test_links.py", [('if token == "/" and expression_start and', 'if False and')],
     "test_test_links.py::TestLinks::test_javascript_inventory_distinguishes_nested_templates_and_regex_literals"),
    ("migration-operation-id", "factory_upgrade.py", [("registry.enums | registry.missing_ids", "registry.enums")],
     UPGRADE + "legacy_missing_id_enumerates_and_requires_a_narrow_repair"),
    ("api-nested-address", "operation_codes.py", [("if identified and not matched and registry.for_operation(operation):", "if False:")],
     API + "declared_codes_need_an_address_when_only_nested_enum_exists"),
    ("api-numeric", "operation_codes.py", [("any(type(v) not in (str, int, float) for v in values)", "not all(isinstance(v, str) for v in values)")],
     API + "imported_numeric_codes_match_their_markdown_text"),
    ("workflow-accessibility", "scenario_notation.py", [(' or (kind == "workflow" and _WORKFLOW_TEXT.match(line))', "")],
     "test_scenario_coverage.py::ScenarioCoverage::test_unsupported_workflow_source_never_swallows_an_edge"),
    ("api-response-body", "operation_codes.py", [("if body in bodies:", "if bodies:")],
     UPGRADE + "success_root_code_does_not_hide_a_nested_reject"),
    ("api-number-spelling", "operation_codes.py", [("values.get(Decimal(code), code)", "code")],
     API + "imported_numeric_codes_match_their_markdown_text"),
    ("migration-neighbour", "factory_upgrade.py", [("_dismissed(error, noted)", "_dismissed(error, unassigned)")],
     UPGRADE + "valid_neighbour_enum_does_not_turn_the_note_into_a_dead_end"),
    ("migration-nested-code", "factory_upgrade.py", [("for op, pointers in unassigned.items())\n", "for op, pointers in ())\n")],
     UPGRADE + "nested_enum_without_any_registry_is_not_skipped"),
    ("migration-trace", "factory_upgrade.py", [("if not traces:", "if True:")],
     UPGRADE + "trace_repair_accepts_only_the_broken_test_cell_and_rechecks_markers"),
    ("migration-trace-step", "factory_upgrade.py", [("errors = check_step(snapshot, step)", "errors = []")],
     UPGRADE + "trace_validates_every_matching_marker_but_ignores_unrelated_tests"),
    ("migration-trace-choice", "factory_upgrade.py", [("if errors := step_errors(step):",
                                                        "if not chosen and (errors := step_errors(step)):")],
     UPGRADE + "trace_steps_cannot_invent_a_step_or_use_an_unmarked_case"),
    ("migration-tracked-case", "factory_upgrade.py", [("committed = committed_case(path)",
                                                       "committed = committed_case(path) or snapshot[path]")],
     UPGRADE + "ignored_case_cannot_replace_the_committed_trace"),
    ("migration-committed-step", "factory_upgrade.py", [("if committed != snapshot[path]:", "if False:")],
     UPGRADE + "local_step_hidden_from_git_cannot_confirm_a_trace"),
    ("migration-case-line", "norm_coverage.py", [("line {index + 1}: unrecognized numbered step",
                                                  "line {index}: unrecognized numbered step")],
     "test_case_migration.py::CaseMigrationTests::test_free_text_steps_report_the_original_line_and_required_shape"),
    ("migration-index-line", "factory_upgrade.py", [("keep_line_numbers=True", "keep_line_numbers=False")],
     UPGRADE + "index_links_keep_source_lines_when_section_five_is_removed"),
    ("migration-url", "factory_upgrade.py", [("if _git_map_url(url):", "if False:")],
     UPGRADE + "git_map_url_is_a_warning_and_can_be_repaired"),
    ("shallow-history", "drift.py", [('ledger_error = str(exc)', 'ledger_error = None')],
     DRIFT + "shallow_history_preserves_the_unchecked_cursor_until_fetch"),
    ("preparation", "workflow.py", [("elif not prior and not self.has_proposal:", "elif not prior and not self.has_proposal and not resume:")],
     "test_feature_apply.py::FeatureApplyTests::test_feature_rechecks_inputs_but_resumes_after_product_edits"),
]


def run(scripts, tests, *, mutated=False):
    env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTHONIOENCODING="utf-8")
    targets = [("../../../" if test.startswith("tools/") else "tests/") + test for test in tests]
    result = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "--tb=short", "--color=no",
                             *targets], cwd=scripts, env=env, capture_output=True, encoding="utf-8",
                            timeout=240 if mutated else 600)
    if result.returncode != int(mutated) or (mutated and "AssertionError" not in result.stdout):
        raise RuntimeError(f"Unexpected result for {tests}, exit {result.returncode}\n{result.stdout}{result.stderr}")
    if mutated:
        return next(line.strip() for line in result.stdout.splitlines() if "AssertionError" in line)
    return result.stdout.strip().splitlines()[-1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", nargs="+", choices=[m[0] for m in MUTATIONS], metavar="ID",
                        help="Run just the named mutations and their baseline tests")
    args = parser.parse_args()
    selected = [m for m in MUTATIONS if not args.only or m[0] in args.only]
    with tempfile.TemporaryDirectory() as work:
        skills = Path(work) / "skills"
        shutil.copytree(ROOT / "skills", skills, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
        shutil.copytree(ROOT / "tools/fixtures/oe-run", Path(work) / "tools/fixtures/oe-run",
                        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
        tool_tests = Path(work) / "tools/tests"
        tool_tests.mkdir()
        shutil.copyfile(ROOT / "tools/tests/test_oe_run.py", tool_tests / "test_oe_run.py")
        scripts = skills / "masterspec" / "scripts"
        tests = list(dict.fromkeys(test for _, _, _, test in selected))
        print("Baseline:", run(scripts, tests))
        for number, filename, replacements, test in selected:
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
