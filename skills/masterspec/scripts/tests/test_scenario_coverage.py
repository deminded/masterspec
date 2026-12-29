from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from case_index import CaseIndex, read_snapshot
from norm_coverage import clause_changes
from operation_codes import read_codes
from scenario_coverage import affected_scenarios, check_completeness, oe_references, steps_by_scenario
from scenario_notation import parse_scenario

FACTORY = SCRIPTS.parent / "examples/operational-envelope-factory"
SCN = "02-specifications/02-scenarios/scn-send-notification.md"
BPMN = SCN[:-2] + "bpmn"
CASES = "02-specifications/08-test-cases/"
FAULT = CASES + "tc-flt-send-notification.md"
HAPPY = CASES + "tc-int-send-notification.md"
API = "02-specifications/04-apis/external/api-notification-channel.md"
SCENARIO = "scn-send-notification"
TARGET = "api-notification-channel/publishNotification"
FUNCTION = "fn-send-notification"
OLD = "scn-old"
RULES = "01-requirements/04-rules/rules-send.md"


class ScenarioCoverage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.example = read_snapshot(FACTORY)

    def setUp(self):
        self.data = self.example.copy()

    def edit(self, path, old, new):
        text = self.data[path].decode()
        self.assertIn(old, text)
        self.data[path] = text.replace(old, new).encode()

    def problems(self):
        errors, debt = check_completeness(self.data)
        self.assertFalse(debt)
        return "\n".join(errors)

    def add_rows(self, point, modes):
        header, summary = self.data[FAULT].decode().split("## Сводка")
        for mode in modes:
            n = header.count("| FLT-")
            header += (f"| FLT-{n:03} | шаг {point} | {mode} | healthy | История не меняется | "
                       f"-> {SCENARIO} | infeasible — канал атомарно отвергает повторы | — |\n")
        self.data[FAULT] = (header + "\n## Сводка" + summary).encode()

    def test_second_call_has_its_own_matrix_and_non_mutating_calls_need_no_write_modes(self):
        self.edit(SCN, "3. Зафиксировать", f"3. Доставить копию. -> {TARGET} [write]\n4. Зафиксировать")
        self.add_rows("3 → -> " + TARGET, ["unavailable", "tech-error", "restart", "duplicate"])
        self.assertIn("шаг 3 → " + TARGET + " has no mandatory mode unknown-outcome", self.problems())
        self.add_rows("3 → -> " + TARGET, ["unknown-outcome"])
        self.assertFalse(self.problems())
        self.edit(API, "publishNotification | N/A", "publishNotification | DENIED")
        self.add_rows("2 → -> " + TARGET, ["business-reject:DENIED", "unknown-code"])
        errors = self.problems()
        self.assertIn("шаг 3 → " + TARGET + " has no mandatory mode business-reject:DENIED", errors)
        self.assertNotIn("consumeDeliveryReceipt", errors)
        self.add_rows("3 → -> " + TARGET, ["business-reject:DENIED", "unknown-code"])
        self.assertFalse(self.problems())

    def test_internal_read_and_reasons(self):
        self.edit(SCN, "3. Зафиксировать", "3. Получить историю. [internal:history] [read]\n4. Зафиксировать")
        self.add_rows("3 → internal:history", ["unavailable", "tech-error"])
        self.assertFalse(self.problems())
        second = CASES + "tc-flt-history.md"
        self.data[second] = self.data[FAULT].replace(b"tc-flt-send-notification", b"tc-flt-history")
        self.assertIn("expected one fault catalog, found 2", self.problems())
        del self.data[second]
        self.edit(SCN, "[read]", "[read] [codes:CLOSED]")
        self.add_rows("3 → internal:history", ["business-reject:CLOSED"])
        self.assertIn("шаг 3 → internal:history has no mandatory mode unknown-code", self.problems())
        self.add_rows("3 → internal:history", ["unknown-code"])
        self.assertFalse(self.problems())
        self.edit(FAULT, "infeasible — канал атомарно отвергает повторы", "infeasible — ")
        self.assertIn("reason", self.problems())

    def test_direct_oe_step_and_unrelated_legacy_debt(self):
        facet = FUNCTION + "/OE-DELIVERY"
        self.edit(HAPPY, " -> " + facet, "")
        self.data[HAPPY] += ("\n## Связи\n-> " + facet + "\n").encode()
        self.assertIn(facet, self.problems())
        errors, debt = check_completeness(self.data, {OLD})
        self.assertFalse(errors)
        self.assertIn(facet, "\n".join(debt))
        self.assertNotIn(facet, steps_by_scenario(self.data)[SCENARIO])

    def test_oe_template_recognizes_formatted_facet_and_requires_an_assignment(self):
        facet = FUNCTION + "/OE-INPUT"
        text = ("## Реализация контракта живой эксплуатации\n"
                "| Грань требования | Шаг / ветка / ошибка | Владелец механизма | Проверка |\n"
                "|---|---|---|---|\n"
                f"| -> `{facet}` | 2 | этот сценарий | -> tc-int-send-notification |\n")
        self.assertEqual(oe_references(text), {facet})
        for owner in ("этот сценарий", "2"):
            self.assertFalse(oe_references(text.replace(owner, "—")))

    def test_fault_requires_direct_result_in_the_named_integration_case(self):
        ref = "tc-flt-send-notification/FLT-002"
        case = "tc-int-channel-error"
        path = CASES + case + ".md"
        self.assertFalse(self.problems())
        self.edit(path, " -> " + ref, "")
        self.data[path] += f"\n## Связи\n-> {ref}\n".encode()
        failure = f"{ref}: {case} missing direct checking step (O_T6)"
        self.assertIn(failure, self.problems())
        # Even a direct result in a different case cannot discharge this row.
        self.edit(HAPPY, "-> " + FUNCTION + "#AC-02", f"-> {ref} -> {FUNCTION}#AC-02")
        steps = steps_by_scenario(self.data)[SCENARIO][ref]
        self.assertTrue(steps)
        self.assertTrue(all(step.startswith("tc-int-send-notification#") for step in steps))
        self.assertIn(failure, self.problems())

    def test_oe_step_and_owner_reject_placeholders_but_allow_artifact_owners(self):
        title = "Реализация контракта живой эксплуатации"
        facet = FUNCTION + "/OE-LOAD"
        text = (f"## {title}\n| Грань требования | Шаг | Владелец механизма |\n"
                f"|---|---|---|\n| -> {facet} | Шаг 2 | -> lp-send |\n")
        for heading in (title, title + " (OE)"):
            table = text.replace(title, heading)
            with self.subTest(heading=heading):
                self.assertEqual(oe_references(table), {facet})
                for placeholder in ("N/A", "`TODO`", "**TBD**", "—"):
                    self.assertFalse(oe_references(table.replace("Шаг 2", placeholder)))
                    self.assertFalse(oe_references(table.replace("-> lp-send", placeholder)))

    def test_control_and_fault_outcome_source(self):
        probe = "-> scn-send-notification | feasible | -> tc-int-channel-error"
        self.edit(FAULT, probe, "-> nfr-notification#NFR-OBS-01 | feasible | -> tc-int-channel-error")
        self.assertFalse(self.problems())
        self.edit(FAULT, "nfr-notification#NFR-OBS-01", "nfr-notification#NFR-GONE")
        self.assertIn("NFR-GONE", self.problems())
        self.edit(FAULT, "FLT-000", "FLT-777")
        self.assertIn("FLT-000", self.problems())

    def test_affected_uses_both_graphs_and_sidecars(self):
        other = SCN.replace(SCENARIO, OLD)
        self.data[other] = b"-> rules-send"
        self.data[RULES] = b"A"
        after = {**self.data, RULES: b"B"}
        self.assertEqual(affected_scenarios(self.data, after), {OLD})
        del after[RULES]
        self.assertEqual(affected_scenarios(self.data, after), {OLD})
        self.assertEqual(affected_scenarios(self.data, self.data, [RULES]), {OLD})
        self.assertEqual(affected_scenarios(self.data, {**self.data, HAPPY: b""}), {SCENARIO})
        machine = API[:-2] + "asyncapi.yaml"
        self.assertEqual(affected_scenarios(self.data, {**self.data, machine: b"replaced"}), {SCENARIO})

    def test_rule_basis_alone_reaches_consumer_and_its_evidence(self):
        import release_scope

        algorithm = "02-specifications/03-algorithms/alg-retry.md"
        self.data[algorithm] = (b"---\ntype: algorithm\nslug: alg-retry\nstatus: actual\nbasis: business\n"
                                b"basis_ref: rules-send#R-1\nform: procedural\n---\n")
        self.data[RULES] = b"---\ntype: rules\nstatus: actual\n---\nR-1: Retry in 10 minutes.\n"
        self.data[SCN] += b"\n-> alg-retry\n"
        self.edit(FAULT, "| restart |", "| skipped |")
        after = self.data | {RULES: self.data[RULES].replace(b"10", b"20")}
        result = release_scope.assessment(SimpleNamespace(branch={}, name="retry"), self.data, after)
        self.assertEqual(result["affected"], [SCENARIO])
        self.assertEqual(result["evidence_scenarios"], [SCENARIO])
        self.assertIn("mandatory mode restart", str(result["errors"]))
        moved = after | {algorithm: after[algorithm].replace(b"rules-send", b"rules-other")}
        for before, current in ((self.data, moved), (moved, self.data)):
            self.assertEqual(affected_scenarios(before, current, [RULES], include_diff=False), {SCENARIO})

    def test_examples_are_not_dependencies_but_diagram_labels_are(self):
        other = SCN.replace(SCENARIO, OLD)
        self.data[other] = (f"---\ntype: scenario\nslug: {OLD}\nnotation: yaml-graph\n---\n"
                            "## Ветвления\n1. Старый исход.\n"
                            f"## Пример\n```markdown\n-> {TARGET}\n```\n<!-- -> {TARGET} -->\n").encode()
        after = self.data | {API: self.data[API] + b"\n"}
        selected = affected_scenarios(self.data, after)
        self.assertEqual(selected, {SCENARIO})
        errors, debt = check_completeness(after, selected)
        self.assertFalse(errors)
        self.assertIn(OLD + "#branch-1", str(debt))

        self.data[RULES] = b"R-1: old"
        for notation, line in (("sequence", "A->>B: use -> rules-send#R-1"),
                               ("workflow", 'A -->|"[outcome:done] -> rules-send#R-1"| B')):
            companion = f"---\ntype: scenario\nnotation: {notation}\nsidecar: {OLD}.mmd\n---\n"
            machine = other[:-2] + "mmd"
            self.data[other] = companion.encode()
            self.data[machine] = ("%% -> api-notification-channel\n" + line + "\n").encode()
            self.assertEqual(affected_scenarios(self.data, self.data, [RULES]), {OLD})
            self.assertEqual(affected_scenarios(self.data, self.data, [API]), {SCENARIO})
            self.data[other] = (f"---\nnotation: {notation}\n---\n```mermaid\n{line}\n```\n").encode()
            self.assertEqual(affected_scenarios(self.data, self.data, [RULES]), {OLD})

    def test_inline_call_examples_are_not_dependencies_but_formatted_targets_are(self):
        import release_scope

        other = SCN.replace(SCENARIO, OLD)
        self.data[other] = (f"---\ntype: scenario\nslug: {OLD}\nnotation: yaml-graph\n---\n"
                            "## Ветвления\n1. Старый исход.\n## Справка\n"
                            f"Пример: `-> {TARGET} [read]` и ``→ {TARGET} [write]``.\n").encode()
        after = self.data | {API: self.data[API] + b"\n"}
        result = release_scope.assessment(SimpleNamespace(branch={}, name="edit"), self.data, after)
        self.assertEqual(result["affected"], [SCENARIO])
        self.assertFalse(result["errors"])
        self.assertIn(OLD + "#branch-1", str(result["debt"]))
        self.data[other] += f"Связь: -> `{TARGET}`.\n".encode()
        self.assertEqual(affected_scenarios(self.data, self.data, [API]), {SCENARIO, OLD})

    def test_quoted_notation_keeps_diagram_dependencies_in_both_revisions(self):
        import release_scope

        for key, notation, diagram in (
            ("'notation'", "workflow", 'B -->|"[outcome:done] -> rules-send#R-1"| C'),
            ('"notation"', "sequence", "A->>B: -> rules-send#R-1\nalt [outcome:done] ok\nend"),
        ):
            for sidecar in (True, False):
                with self.subTest(key=key, sidecar=sidecar):
                    header = f"---\ntype: scenario\nslug: {SCENARIO}\n{key}: {notation}\n"
                    machine = SCN[:-2] + "mmd"
                    before = {RULES: b"R-1: keep 7 days"}
                    if sidecar:
                        before[SCN] = (header + f"sidecar: {SCENARIO}.mmd\n---\n").encode()
                        before[machine] = diagram.encode()
                    else:
                        before[SCN] = (header + f"---\n```mermaid\n{diagram}\n```\n").encode()
                    after = before | {RULES: b"R-1: keep 9 days"}
                    result = release_scope.assessment(SimpleNamespace(branch={}, name="edit"), before, after)
                    self.assertEqual(result["affected"], [SCENARIO])
                    self.assertIn(SCENARIO + "#transition-done: no direct integration step result",
                                  str(result["errors"]))
                    carrier = machine if sidecar else SCN
                    renamed = after | {carrier: after[carrier].replace(b"outcome:done", b"outcome:sent")}
                    changes = clause_changes(after, renamed)
                    self.assertEqual(changes[SCENARIO + "#transition-done"], "removed")
                    self.assertEqual(changes[SCENARIO + "#transition-sent"], "added")
                    moved = after | {carrier: after[carrier].replace(b"rules-send", b"rules-other")}
                    for old, new in ((before, moved), (moved, before)):
                        self.assertEqual(affected_scenarios(old, new, [RULES], include_diff=False), {SCENARIO})

    def test_broken_legacy_header_is_debt_unless_referenced_rule_changed(self):
        tree = {SCN: (f"---\ntype: scenario\nslug: {SCENARIO}\nnotation: [\n---\n"
                      "```mermaid\nA->>B: -> rules-send#R-1\n```\n").encode()}
        for rule, expected in ((RULES, {SCENARIO}), (RULES.replace("send", "unrelated"), set())):
            with self.subTest(rule=rule):
                changed = tree | {rule: b"R-1: send"}
                affected = affected_scenarios(tree, changed)
                self.assertEqual(affected, expected)
                errors, debt = check_completeness(changed, affected)
                self.assertIn("invalid YAML", str(errors if expected else debt))
                self.assertFalse(debt if expected else errors)

    def test_branch_decoration_is_shared_with_the_case_address(self):
        self.edit(SCN, "## Ошибки и таймауты",
                  "## Ветвления\n- **В3**. Ожидать подтверждения.\n\n## Ошибки и таймауты")
        self.edit(HAPPY, "-> " + FUNCTION + "#AC-02", "-> " + SCENARIO + "#branch-3")
        self.assertFalse(self.problems())
        for plan in (False, True):
            CaseIndex(self.data, plan=plan).check_clause(SCENARIO + "#branch-3")
        self.edit(SCN, "- **В3**.", "-")
        self.assertIn("unnumbered scenario outcome", self.problems())

    def test_only_reaction_rows_define_unique_pull_rule_ids(self):
        header = ("---\nnotation: pull-rules\n---\n## Правила реакции\n"
                  "| `rule-id` | Условие | Эффект | Иначе |\n|---|---|---|---|\n")
        row = "| pr-01 | ready | send | wait |\n"
        info = ("\n## Инварианты потока\n| Queue | Limit |\n|---|---|\n| orders | 5 |\n"
                "\n## Аудит\n| rule-id | Дата |\n|---|---|\n| pr-01 | 2026-03-19 |\n")
        result = parse_scenario({SCN: (header + row + info).encode()}, SCN)
        self.assertFalse(result.errors)
        self.assertEqual(set(result.outcomes), {"transition-pr-01-no", "transition-pr-01-yes"})
        for extra in (row, row.replace("pr-01", ""), row.replace("pr-01", "?")):
            result = parse_scenario({SCN: (header + row + extra + info).encode()}, SCN)
            self.assertIn("rule-id", str(result.errors))

    def test_sequence_notes_and_workflow_node_labels_cannot_own_transition_ids(self):
        for notation, fake in (
            ("sequence", "Note over A,B: A->>B: [outcome:done]"),
            ("sequence", "note right of A\nA->>B: [outcome:done]\nend note"),
            ("workflow", 'C["Пример: ответ -> архив [outcome:done]"]'),
            ("workflow", 'C["A -->|[outcome:done]| B"]'),
            ("workflow", 'B --> C["[outcome:done]"]'),
        ):
            with self.subTest(fake=fake):
                data = f"---\nnotation: {notation}\n---\n```mermaid\n{fake}\n```\n".encode()
                self.assertFalse(parse_scenario({SCN: data}, SCN).outcomes)

    def test_numbered_outcomes_need_their_own_steps_and_rule_sources_resolve(self):
        self.edit(SCN, "## Ошибки и таймауты", "## Ветвления\n1. Доставлено.\n2. Ожидает сверки.\n\n## Ошибки и таймауты")
        self.edit(HAPPY, "-> " + FUNCTION + "#AC-02", "-> " + SCENARIO + "#branch-1")
        self.assertIn(SCENARIO + "#branch-2", self.problems())
        unknown = CASES + "tc-int-channel-unknown-outcome.md"
        self.edit(unknown, "-> tc-flt-send-notification/FLT-003",
                  "-> tc-flt-send-notification/FLT-003 -> " + SCENARIO + "#branch-2")
        self.assertFalse(self.problems())
        self.data[RULES] = ("---\ntype: rules\nslug: rules-send\nstatus: actual\nfactory: oe-example\n---\n"
                            "R-3: Ожидать сверки.\n").encode()
        self.edit(FAULT, "-> scn-send-notification | feasible | -> tc-int-channel-unknown-outcome",
                  "-> rules-send#R-3 | feasible | -> tc-int-channel-unknown-outcome")
        self.assertFalse(self.problems())
        self.assertEqual(affected_scenarios(self.data, {**self.data, RULES: b"changed"}), {SCENARIO})

    def test_workflow_classes_cannot_hide_transitions(self):
        def workflow(edge):
            text = (f"---\ntype: scenario\nslug: {SCENARIO}\nnotation: workflow\n---\n"
                    f"```mermaid\nflowchart TD\n{edge}\nclassDef terminal fill:#eee\n```\n")
            return {SCN: text.encode()}

        for destination in ("C", "C:::terminal", 'C["Готово"]:::terminal'):
            with self.subTest(destination=destination):
                errors, _ = check_completeness(workflow("B --> " + destination))
                self.assertIn("expected one [outcome:ID] per transition", str(errors))
                tree = workflow('B:::start -->|"[outcome:done] Готово"| ' + destination)
                parsed = parse_scenario(tree, SCN)
                self.assertFalse(parsed.errors)
                self.assertEqual(set(parsed.outcomes), {"transition-done"})
                self.assertIn(SCENARIO + "#transition-done", str(check_completeness(tree)[0]))
        self.assertIn("unsupported workflow edge", str(check_completeness(workflow("B --> C --> D"))[0]))
        self.assertFalse(check_completeness(workflow('B["A --> C"]:::terminal'))[0])

    def test_unsupported_workflow_source_never_swallows_an_edge(self):
        def workflow(line):
            text = (f"---\ntype: scenario\nslug: {SCENARIO}\nnotation: workflow\n---\n"
                    f"```mermaid\nflowchart LR\n{line}\n```\n")
            return {SCN: text.encode()}

        for line in ("A & B --> C", "A@{shape: rect} --> B", "B --> C --> D"):
            with self.subTest(line=line):
                tree = workflow(line)
                self.assertIn(f"{line}: unsupported workflow edge", str(check_completeness(tree)[0]))
        tree = workflow('A & B -->|"[outcome:done] -> rules-send#R-1"| C') | {RULES: b"R-1: send"}
        self.assertEqual(affected_scenarios(tree, tree, [RULES]), {SCENARIO})
        for line in ('C["A & B --> C"]', 'C{A --> B}', 'click C "link" "A --> B"', "%% A --> B", "---",
                     "accTitle: A --> B", "accDescr: A -->|[outcome:done]| B", "accDescr {\nA --> B\nB & C --> D\n}"):
            with self.subTest(line=line):
                self.assertFalse(check_completeness(workflow(line))[0])

    def test_workflow_transition_disappears_or_loses_last_step(self):
        self.edit(SCN, "notation: yaml-graph", "notation: workflow")
        self.edit(SCN, "## Последовательность шагов", """## Участники
Канал -> api-notification-channel

```mermaid
flowchart TD
A -->|[call:2] -> api-notification-channel/publishNotification [write]| B
B -->|[outcome:delivered] Есть ответ| C
```
## Внешний цикл""")
        address = SCENARIO + "#transition-delivered"
        self.assertIn(address, self.problems())
        self.edit(HAPPY, "-> " + FUNCTION + "#AC-02", "-> " + address)
        self.assertFalse(self.problems())
        good = self.data.copy()
        self.edit(SCN, "B -->|[outcome:delivered] Есть ответ| C", "")
        self.assertIn(address, self.problems())
        self.assertEqual(clause_changes(good, self.data)[address], "removed")
        self.assertIn(address, str(CaseIndex(self.data, plan=True).case(HAPPY).errors))
        self.data = good.copy()
        self.edit(SCN, "B -->|[outcome:delivered] Есть ответ| C",
                  'B{"Готово?"} -->|"[outcome:delivered] Есть ответ"| C["Статус"]')
        self.assertFalse(self.problems())
        self.edit(SCN, 'B{"Готово?"} -->|"[outcome:delivered] Есть ответ"| C["Статус"]',
                  'C["Пример: ответ -> архив [outcome:delivered]"]')
        self.assertIn(address + ": unresolved scenario outcome", self.problems())
        self.assertIn(address, str(CaseIndex(self.data, plan=True).case(HAPPY).errors))

    def test_bpmn_ids_and_sidecar_changes(self):
        self.edit(SCN, "notation: yaml-graph", "notation: bpmn\nsidecar: scn-send-notification.bpmn\nsidecar_format: bpmn-2.0")
        self.edit(SCN, "## Последовательность шагов", "## Участники\nКанал -> api-notification-channel\n## Пример")
        self.data[BPMN] = (f'<process><serviceTask id="2"><documentation>-> {TARGET} [write]</documentation>'
                           '</serviceTask><sequenceFlow id="accepted" sourceRef="x" targetRef="y" name="ack"/>'
                           '</process>').encode()
        address = SCENARIO + "#transition-accepted"
        self.assertIn(address, self.problems())
        self.edit(HAPPY, "-> " + FUNCTION + "#AC-02", "-> " + address)
        self.assertFalse(self.problems())
        good = self.data.copy()
        self.edit(BPMN, 'id="accepted"', 'id="lost"')
        self.assertIn(address, self.problems())
        self.assertEqual(clause_changes(good, self.data)[address], "removed")
        self.assertEqual(affected_scenarios(good, self.data), {SCENARIO})

    def test_pull_and_sequence_have_explicit_ids(self):
        for notation, declaration, outcome, step in (
            ("sequence", "## Участники\n-> api-notification-channel\n```mermaid\nsequenceDiagram\n"
                         f"A->>B: [call:send] -> {TARGET} [write]\nalt [outcome:done] ok\nend\n```", "done", "send"),
            ("pull-rules", f"## Правила реакции\n| rule-id | Эффект |\n|---|---|\n"
                           f"| pr-01 | -> {TARGET} [read] |", "pr-01-no", "pr-01"),
        ):
            with self.subTest(notation=notation):
                data = f"---\nnotation: {notation}\n---\n{declaration}\n".encode()
                result = parse_scenario({SCN: data}, SCN)
                self.assertFalse(result.errors)
                self.assertIn("transition-" + outcome, result.outcomes)
                self.assertEqual(result.calls[0].step, step)


class ReleaseScopeTest(unittest.TestCase):
    def test_published_packages_have_separate_evidence_even_with_removed_shared_links(self):
        import release_scope
        import workflow

        def scenario(slug, value):
            return (f"---\ntype: scenario\nslug: {slug}\nnotation: yaml-graph\n---\n"
                    f"## Цель сценария\n{value}\n").encode()

        left = SCN.replace(SCENARIO, "scn-left")
        right = SCN.replace(SCENARIO, "scn-right")
        shared = SCN.replace(SCENARIO, "scn-shared")
        live = {left: scenario("scn-left", "new left"), right: scenario("scn-right", "new right"),
                shared: scenario("scn-shared", "consumer removed"), RULES: b"new rule"}
        receipts = {
            "left": {"before": {left: scenario("scn-left", "old left"),
                                shared: scenario("scn-shared", "-> rules-send")}},
            "right": {"before": {right: scenario("scn-right", "old right"), RULES: b"old rule"}},
        }
        for name in receipts:
            flow = SimpleNamespace(branch={"order": list(receipts)}, root=SCRIPTS, name=name,
                                   release_progress=lambda: (receipts, True, None))
            with self.subTest(name=name), patch.object(workflow, "git_output", return_value=b""), \
                    patch.object(workflow, "sync_baseline", side_effect=lambda root, row, p, prefix: row["before"][p]):
                result = release_scope.assessment(flow, before=live)
                self.assertFalse(result["errors"])
                self.assertEqual(result["affected"], ["scn-left", "scn-right", "scn-shared"])
                self.assertEqual(set(result["evidence_scenarios"]), {"scn-" + name, "scn-shared"})

    def test_pending_changes_set_separate_code_and_combined_spec_scopes(self):
        import release_scope
        import workflow

        right = SCN.replace(SCENARIO, "scn-right")
        live = {SCN: b"---\ntype: scenario\nslug: scn-send-notification\n---\n# Left\n",
                right: b"---\ntype: scenario\nslug: scn-right\n---\n# Right\n"}
        after = {**live, SCN: live[SCN] + b"Update left"}
        flow = SimpleNamespace(branch={"order": ["left", "right"]}, root=SCRIPTS, name="left",
                               specs=SCRIPTS, change=SCRIPTS / "left", code_roots=["../left"],
                               release_progress=lambda: ({}, False, None))
        projected = {**after, right: live[right] + b"Update right"}
        with patch.object(release_scope.SCOPE, "check"), patch.object(release_scope, "project_plan", return_value=projected):
            result = release_scope.assessment(flow, before=live, after=after)
        self.assertFalse(result["errors"])
        self.assertEqual(result["affected"], ["scn-right", SCENARIO])
        self.assertEqual(result["evidence_scenarios"], [SCENARIO])
        flow.validate = lambda script, args: captured.extend(args)
        captured = []
        workflow.Workflow.check_layer(flow, "code", result)
        self.assertEqual(json.loads(captured[captured.index("--affected") + 1]), result["affected"])
        self.assertEqual(json.loads(captured[captured.index("--evidence-affected") + 1]), [SCENARIO])


class CodeRegistryTest(unittest.TestCase):
    def contract(self, family, origin="imported", codes="A, B", pointer="/components/schemas/Error/properties/code"):
        schema = {"type": "object", "properties": {"code": {"type": "string", "enum": ["A", "B"]},
                                                     "status": {"enum": ["other"]}}}
        ref = {"$ref": "#/components/schemas/Error"}
        doc = {"components": {"schemas": {"Error": schema}}}
        if family == "openapi":
            doc.update(openapi="3.1.0", paths={"/x": {"get": {"operationId": "ask", "responses": {
                "400": {"content": {"application/json": {"schema": ref}}}}}}})
            fmt = "openapi-3.1"
        else:
            doc.update(asyncapi="2.6.0", channels={"out": {"subscribe": {
                "operationId": "ask", "message": {"payload": ref}}}})
            fmt = "asyncapi-2.x"
        machine = json.dumps(doc).encode()
        md = (f"---\ntype: api\nsidecar_format: {fmt}\ncontract_origin: {origin}\n"
              f"contract_source: {{sha256: {sha256(machine).hexdigest()}}}\n---\n"
              f"## Business-reject codes\n| operationId | Коды | Поле enum |\n|---|---|---|\n"
              f"| ask | {codes} | {pointer} |\n")
        return md, machine

    def test_exact_field_bidirectional_diff_and_ownership(self):
        for family in ("openapi", "asyncapi"):
            with self.subTest(family=family):
                md, machine = self.contract(family)
                self.assertFalse(read_codes(md, machine).errors)
                self.assertIn("sha256", str(read_codes(md, machine + b" ").errors))
                self.assertIn("authored", str(read_codes(*self.contract(family, "authored")).errors))
                for codes, absent in (("A, B, C", "C"), ("A", "B")):
                    errors = str(read_codes(*self.contract(family, codes=codes)).errors)
                    self.assertIn(f"ask /components/schemas/Error/properties/code: {absent} missing", errors)
                self.assertIn("no reachable enum", str(read_codes(*self.contract(family, pointer="/wrong")).errors))

    def test_code_field_keeps_its_pointer_when_schema_references_a_shared_enum(self):
        md, machine = self.contract("openapi")
        doc = json.loads(machine)
        schemas = doc["components"]["schemas"]
        fields = schemas["Error"]["properties"]
        schemas["BusinessCode"] = fields["code"]
        fields["code"] = {"$ref": "#/components/schemas/BusinessCode"}
        changed = json.dumps(doc).encode()
        md = md.replace(sha256(machine).hexdigest(), sha256(changed).hexdigest())
        self.assertFalse(read_codes(md, changed).errors)
        errors = read_codes(md.replace("A, B", "B"), changed).errors
        self.assertIn("code: A missing", str(errors))
        self.assertIn("without enum", str(read_codes(md.replace("imported", "authored"), changed).errors))

    def test_missing_is_different_from_none_and_legacy_requires_owner_mapping(self):
        api = FACTORY / API
        machine = api.with_suffix(".asyncapi.yaml").read_bytes()
        md = api.read_text(encoding="utf-8")
        self.assertFalse(read_codes(md, machine).errors)
        missing = md.replace("| consumeDeliveryReceipt | N/A | — |", "")
        self.assertIn("consumeDeliveryReceipt: missing", str(read_codes(missing, machine).errors))
        legacy = md.split("## Business-reject codes")[0] + "- **Business-reject codes:** `DENIED`\n"
        registry = read_codes(legacy, machine)
        self.assertEqual(registry.legacy, {"DENIED"})
        self.assertIn("owner must assign", str(registry.errors))


if __name__ == "__main__":
    unittest.main()
