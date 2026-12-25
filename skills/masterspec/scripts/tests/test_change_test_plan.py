"""Portable change plans, independent of any deployment or suite catalog."""
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import textwrap
import unittest
from unittest.mock import patch


spec = spec_from_file_location("test_plan_fixture", Path(__file__).with_name("test_workflow_v4.py"))
fixtures = module_from_spec(spec)
spec.loader.exec_module(fixtures)
flow = fixtures.flow
plan = flow.change_test_plan
SAMPLE = Path(__file__).resolve().parents[3] / "test-plan/examples/pagination.md"
ROW = "| D1 | fn-send | нет: разовая сверка | Передать сообщение | Получено подтверждение доставки | Блокер |"
MORE = (ROW + "\n| R1 | fn-send | нет: разовая сверка | Повторно запросить статус | Статус доставленного сохранён | важное |\n"
        "| Q1 | fn-send | нет: разовая сверка | Измерить задержку | Записать время до подтверждения | наблюдение |")


class PlanDocumentTests(unittest.TestCase):
    def test_only_top_level_tables_can_register_checks(self):
        planned = fixtures.PLAN.split("## Проверки\n")[1].split("## Восстановление")[0]
        for prefix in ("> ", "  > ", ">> ", "> > ", ">"):
            with self.subTest(prefix=prefix):
                nested = "\n".join(prefix + s for s in planned.replace("D1", "B2").splitlines())
                with self.assertRaisesRegex(ValueError, "table|B2"):
                    plan.parse(fixtures.PLAN.replace(planned, planned + "\n" + nested + "\n"))
        for indent in ("    ", "\t", "     "):
            with self.subTest(indent=indent):
                def example(body):
                    return "\n" + "".join(indent + line + "\n" for line in body.splitlines())
                with self.assertRaises(ValueError):
                    plan.parse(fixtures.PLAN.replace(planned, example(planned)))

    def test_task_code_in_list_context_never_contributes_progress_or_tp_links(self):
        head = "## 1. Доставка\n### Тестирование\n- [ ] 1.1 Проверить доставку\n\n"
        checks = plan.parse(fixtures.PLAN)
        for fence in ("```", "~~~~"):
            for indent in ("  ", "   ", "    ", "     ", "\t", "      "):
                with self.subTest(indent=indent, marker=fence):
                    body = "".join(indent + line + "\n" for line in
                                   (fence + "md", "- [x] Образец TP:D1", "  TP:D1", fence))
                    doc = plan.task_document(head + body)
                    self.assertEqual(doc.checked, [False])
                    self.assertFalse(doc.links)
                    with self.assertRaisesRegex(ValueError, "D1"):
                        plan.check_tasks(doc, checks)
                    plan.check_tasks(head.replace("доставку", "доставку TP:D1") + body, checks)
        doc = plan.task_document(head + "      - [x] Пример TP:X\n\n  - [x] Подзадача TP:D1")
        self.assertEqual((doc.checked, doc.links), ([False, True], {"D1"}))
        for sample in ("<pre>\n- [x] Пример TP:D1\n</pre>", "Пояснение\n    - [x] Пример TP:D1"):
            with self.subTest(sample=sample):
                doc = plan.task_document(head + sample)
                self.assertEqual((doc.checked, doc.links), ([False], set()))
        doc = plan.task_document(head.rstrip() + "\n  <pre>\n  - [x] Пример TP:D1\n"
                                 "  ## Лог изменений\n  </pre>\n- [ ] Повтор TP:R1")
        self.assertEqual((doc.checked, doc.links), ([False, False], {"R1"}))

    def test_compound_emphasis_preserves_criterion_ids_separators_and_duplicates(self):
        one = plan.parse(fixtures.PLAN.replace("fn-send", "A1"))
        both = plan.parse(fixtures.PLAN.replace("fn-send", "A1, A2"))
        base = "## 8. Приёмка\n- [ ] A1. Принять документ.\n- [ ] A4 используется как формат листа.\n"
        for text in ("**`A2`**.", "***A2***.", "___A2___.", "``A2``.", "*`A2`*:", "**_A2._**",
                     "**[A2](./criteria.md)**.", "[`A2`](./check).", "***A2.***"):
            with self.subTest(code=text):
                change = base + "- [ ] " + text + " Не доставлять повторно."
                self.assertIn("A2", " ".join(plan.reference_errors(one, change, {}, {}, "")))
                self.assertFalse(plan.reference_errors(both, change, {}, {}, ""))
                self.assertIn("duplicate A1", " ".join(plan.acceptance_criteria(change.replace("A2", "A1"))[2]))

    def test_explanatory_text_with_pipes_and_lists_is_not_a_row(self):
        for text in ("Формат входа — `A|B`.", r"Формат входа — `A\|B`.", "Вход A | B."):
            with self.subTest(text=text):
                prefix = "## Проверки\n"
                doc = fixtures.PLAN.replace(prefix, prefix + text + "\n\n")
                doc = doc.replace(ROW, ROW + "\n- После проверки снять блокировку.")
                checks = plan.parse(doc)
                self.assertEqual(list(checks), ["D1"])
        for orphan in ("| B2 | fn-send | нет: разовая сверка | Повторить | Отказ | Блокер |", "B2 | fn-send | нет: разовая сверка | Повторить | Отказ | Блокер"):
            with self.subTest(orphan=orphan), self.assertRaises(ValueError):
                plan.parse(fixtures.PLAN.replace(ROW, ROW + "\n\n" + orphan))

    def test_free_form_checklist_and_emphasized_identifiers_are_distinct(self):
        change = ("## 8. Критерии\n- [ ] A1. Принять документ.\n"
                  "- [ ] A4 используется как формат листа.\n")
        checks = plan.parse(fixtures.PLAN.replace("fn-send", "A1"))
        self.assertFalse(plan.reference_errors(checks, change, {}, {}, ""))
        for code in ("_A2_.", "*A2*:", "__A2__.", "_A2._", "**A2**."):
            with self.subTest(code=code):
                text = change + "- [ ] " + code + " Не допускать дублей."
                self.assertIn("A2", " ".join(plan.reference_errors(checks, text, {}, {}, "")))
                self.assertFalse(plan.reference_errors(plan.parse(fixtures.PLAN.replace("fn-send", "A1, A2")),
                                                       text, {}, {}, ""))

    def test_literal_comment_markers_cannot_hide_a_second_table_in_plan(self):
        extra = ROW.replace("D1", "B2")
        plan_header = fixtures.PLAN.split("## Проверки\n")[1].split(ROW)[0]
        for marker in ("`", "``", "```"):
            with self.subTest(delimiter=marker):
                def example(body):
                    return f"\n\nВход содержит {marker}<!--{marker}\n\n{body}\n\nКонец входа — {marker}-->{marker}\n"
                checks = plan.parse(fixtures.PLAN.replace(ROW, ROW + example(plan_header + extra)))
                self.assertEqual(set(checks), {"D1", "B2"})
                with self.assertRaisesRegex(ValueError, "B2"):
                    plan.check_tasks("## 1. Доставка\n- [x] Проверить TP:D1", checks)
        for hidden in ("\n<!--\n{}\n-->\n", "\n~~~\n<!--\n{}\n~~~\n", "\n```\n{}\n```\n"):
            self.assertEqual(set(plan.parse(fixtures.PLAN.replace(ROW, ROW + hidden.format(plan_header + extra)))), {"D1"})

    def test_task_subgroups_and_binding_changes_are_part_of_the_same_plan(self):
        tasks = ("## 1. Доставка\n- [x] 1.1 Передать\n  TP:D1\n### Тестирование\n"
                 "#### Дубли\n- [ ] 1.2 Проверить отсутствие дублей\n  TP:D2\n"
                 "### Примеры\n#### Описание\n- [ ] Пример TP:X1\n### Выпуск\n- [x] Отчёт TP:D3\n")
        fingerprint, doc = flow.task_snapshot(tasks)
        self.assertEqual(doc.checked, [True, False, True])
        self.assertEqual(doc.links, {"D1", "D2", "D3"})
        self.assertEqual(flow.task_snapshot(tasks.replace("[ ] 1.2", "[x] 1.2"))[0], fingerprint)
        interrupted = tasks.replace("  TP:D1", "> **Статус**: Приостановлено\n  TP:D1")
        self.assertNotEqual(flow.task_snapshot(interrupted)[0], fingerprint)
        self.assertEqual(flow.task_snapshot(interrupted)[1].links, {"D2", "D3"})

    def test_optional_outer_pipes(self):
        extra = r"B2 | fn-send | нет: разовая сверка | Передать A\|B | Отклонить дубликат | Блокер"
        checks = plan.parse(fixtures.PLAN.replace(ROW, ROW + "\n| " + extra + " |"))
        for left, right in (("", " |"), ("| ", ""), ("", "")):
            with self.subTest(left=left, right=right):
                variant = fixtures.PLAN.replace(ROW, ROW + "\n" + left + extra + right)
                self.assertEqual(plan.parse(variant), checks)
        for malformed in ("B2", "B2 | fn-send | нет: разовая сверка | Нет действия | Блокер"):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                plan.parse(fixtures.PLAN.replace(ROW, ROW + "\n" + malformed))

    def test_numbered_criteria_parentheses_and_duplicate_ids_in_section_eight(self):
        text = "## 8. Критерии\n- [ ] A1. Сообщение доставлено.\n"
        one = plan.parse(fixtures.PLAN.replace("fn-send", "A1"))
        both = plan.parse(fixtures.PLAN.replace("fn-send", "A1, A2"))
        for prefix in ("1. A2.", "2) **A2**:", "- [ ] A2)", "* A2 —", "| `A2` |", "A2 |", "### **A2.**"):
            with self.subTest(prefix=prefix):
                change = text + prefix + " Повторная отправка исключена."
                self.assertIn("A2", " ".join(plan.reference_errors(one, change, {}, {}, "")))
                self.assertFalse(plan.reference_errors(both, change, {}, {}, ""))
                duplicate = change.replace("A2", "A1")
                self.assertIn("duplicate", " ".join(plan.reference_errors(one, duplicate, {}, {}, "")))
        self.assertIn("A2", " ".join(plan.reference_errors(one, text + "- A2 Нет повтора.", {}, {}, "")))

    def test_only_a_task_or_its_indented_description_can_cover_a_check(self):
        checks = plan.parse(fixtures.PLAN)
        base = "## 1. Задачи\n- [ ] Проверить доставку\n"
        for other in ("### Примеры\nTP:D1", "### Примеры\n  TP:D1", "### Примеры\n- [ ] Проверка TP:D1",
                      "> **Статус**: Для TP:D1 нет задачи.", "> **Статус**: Проверить\n  TP:D1", "  TP:D1.1",
                      "Примечание TP:D1", "- Пример TP:D1", "  > Цитата TP:D1",
                      "```\n- [ ] Пример TP:D1\n```", "## Лог изменений\n  TP:D1"):
            with self.subTest(other=other), self.assertRaisesRegex(ValueError, "D1"):
                plan.check_tasks(base + other, checks)
        for note in ("  - **Проверяется**: TP:D1", "  Подтверждение TP:D1"):
            plan.check_tasks(base + note, checks)
        self.assertEqual(flow.task_snapshot(base), flow.task_snapshot(base + "> **Статус**: TP:D1"))
        self.assertNotEqual(flow.task_snapshot(base)[0], flow.task_snapshot(base + "  TP:D1")[0])

    def test_live_steps_matrices_and_direct_references_require_applicable_owners(self):
        example = SAMPLE.parents[2] / "masterspec/examples/operational-envelope-factory"
        data = {p.relative_to(example).as_posix(): p.read_bytes() for p in example.rglob("*") if p.is_file()}
        key = "nfr-notification#NFR-PERF-01"
        direct = "tc-int-notification-load#drain"
        via_fault = "tc-int-channel-unavailable#pending"
        for owner, ref in (("nfr-notification", key), ("nfr-notification", "nfr-notification"),
                           ("nfr-notification", direct), ("tc-int-notification-load", direct),
                           ("tc-flt-send-notification", via_fault), ("tc-int-channel-unavailable", via_fault)):
            path = next(p for p in data if p.endswith("/" + owner + ".md"))
            checks = plan.parse(fixtures.plan_for(key, ref) if "#" in ref and ref.startswith("tc-") else fixtures.plan_for(ref))
            self.assertFalse(plan.reference_errors(checks, "", data, data, ""))
            with self.subTest(owner=owner, ref=ref):
                retired = data[path].replace(b"status: draft", b"status: deprecated")
                self.assertNotEqual(data[path], retired)
                errors = plan.reference_errors(checks, "", data, {**data, path: retired}, "", published=data)
                self.assertIn(owner, " ".join(errors))
                self.assertIn("retired", " ".join(errors))

    def test_a_removed_route_is_checked_against_the_owners_own_publication(self):
        key = "alg-page#rule-9"
        removed = {"alg-page.md": "## Правила\n7. Выдать страницу.\n".encode()}
        before = {"alg-page.md": removed["alg-page.md"] + "9. Вернуть ответ.\n".encode()}
        kept = {"alg-page.md": removed["alg-page.md"] + "9. Вернуть ответ и время.\n".encode()}
        route = f"## Покрытие норм\n| {key} | removed | Снято по решению владельца. |\n"
        checks = plan.parse(fixtures.plan_for(key + ", alg-page#rule-7"))
        for published in (before, kept):
            for final in (removed, kept):
                with self.subTest(published=published, final=final):
                    errors = plan.reference_errors(checks, "", before, final, route, published=published)
                    self.assertIn("removed", " ".join(errors))
        self.assertFalse(plan.reference_errors(checks, "", before, kept, route, published=removed))
        also_changed = {"alg-page.md": removed["alg-page.md"].replace(b"7.", b"8.")}
        errors = plan.reference_errors(checks, "", before, kept, route, published=also_changed)
        self.assertIn("alg-page#rule-8", " ".join(errors))

    def test_removal_with_a_post_removal_step_uses_opposite_sides_of_the_delta(self):
        key, link = "alg-temperature#rule-9", "tc-int-card#zero"
        alg, case = "alg-temperature.md", "02-specifications/08-test-cases/tc-int-card.md"
        before = {alg: "## Правила\n9. Вернуть ноль.\n".encode()}
        after = {alg: "## Правила\n7. Отказать.\n".encode(),
                 case: ("## Шаги выполнения\n1. **Действие:** Запросить карту. <!-- step:zero -->\n"
                        "   **Тестовые данные:** ноль\n   **Ожидаемый результат:** Отказ 403.\n").encode()}
        checks = plan.parse(fixtures.plan_for(key + ", alg-temperature#rule-7", link))
        for target in ("removed", link):
            route = f"## Покрытие норм\n| {key} | {target} | Теперь отказ. |\n"
            self.assertFalse(plan.route_errors(checks, route))
            self.assertFalse(plan.reference_errors(checks, "", before, after, route))
            self.assertTrue(plan.reference_errors(checks, "", {}, after, route))
            self.assertTrue(plan.reference_errors(checks, "", before, {alg: after[alg]}, route))
            self.assertFalse(plan.reference_errors(checks, "", {alg: before[alg] * 2}, after, route))

    def test_selected_step_still_needs_its_direct_criterion_when_only_the_step_is_in_the_plan(self):
        link = "tc-acc-card#limit"
        checks = plan.parse(fixtures.plan_for("fn-card", link))
        case = ("## Шаги выполнения\n1. **Действие:** Запросить карту. <!-- step:limit -->\n"
                "   **Тестовые данные:** 150\n   **Ожидаемый результат:** Отказ. -> fn-card#AC-01\n")
        live = {"01-requirements/08-test-cases/tc-acc-card.md": case.encode()}
        self.assertIn("owner: fn-card", " ".join(plan.reference_errors(checks, "", live, live, "")))
        live["fn-card.md"] = "## Критерии приёмки\n- AC-02: Номер подтверждён.".encode()
        self.assertIn("fn-card#AC-01", " ".join(plan.reference_errors(checks, "", live, live, "")))
        self.assertEqual(flow.step_dependencies(link, live), {"fn-card"})
        live["fn-card.md"] = "## Критерии приёмки\n- AC-01: Сумма сверх лимита отклонена.".encode()
        self.assertFalse(plan.reference_errors(checks, "", live, live, ""))

    def test_fault_must_belong_to_result_of_named_step_in_each_row(self):
        example = SAMPLE.parents[2] / "masterspec/examples/operational-envelope-factory"
        after = {p.relative_to(example).as_posix(): p.read_bytes() for p in example.rglob("*") if p.is_file()}
        case, fault = "tc-int-channel-unavailable", "tc-flt-send-notification/FLT-001"
        def errors(step, snapshot=after):
            doc = fixtures.PLAN.replace(ROW, ROW + "\n" + ROW.replace("D1", "R1"))
            slot = "fn-send | нет: разовая сверка"
            doc = doc.replace(slot, f"{fault} | {case}#pending", 1).replace(slot, f"{fault} | {case}#{step}")
            return " ".join(plan.reference_errors(plan.parse(doc), "", snapshot, snapshot, ""))
        self.assertFalse(errors("pending"))
        self.assertIn(case + "#release", errors("release"))
        path = f"02-specifications/08-test-cases/{case}.md"
        marker = b"<!-- step:release -->"
        self.assertIn(marker, after[path])
        action_only = after[path].replace(marker, f"-> {fault} <!-- step:release -->".encode())
        self.assertIn(case + "#release", errors("release", {**after, path: action_only}))

    def test_multiple_groups_and_levels_in_installed_example(self):
        checks = plan.parse(SAMPLE.read_text(encoding="utf-8"))
        self.assertEqual({checks[k].level for k in ("K1", "K4", "R1")}, set(plan.LEVELS))
        self.assertIn("tc-int-orders#reject", checks["E2"].steps)
        self.assertTrue(set(checks["B1"].basis).issubset(checks["K1"].basis))
        docs = plan.parse(SAMPLE.with_name("spec-only.md").read_text(encoding="utf-8"))
        self.assertFalse(plan.reference_errors(docs, "## 8. Критерии\nОдно определение термина.", {},
                                               {"00-glossary.md": b"# Glossary"}, ""))

    def test_rejects_empty_sections_duplicates_invisible_rows_and_empty_columns(self):
        for before, after in (
            (ROW, ""), (ROW, ROW + "\n" + ROW), (ROW, "<!-- " + ROW + " -->"),
            (ROW, "```text\n" + ROW + "\n```"), ("Блокер", "критический"),
            ("fn-send", "tc-int-send#"), ("fn-send", "—"), ("Передать сообщение", "  "),
            ("Получено подтверждение доставки", ""), ("Снять отметку о проверке.", ""),
            ("Сообщение принято к отправке.", ""), ("| D1 |", "| D1 | extra |"),
            ("| ID |", "| Name |"), ("## Проверки", "## Готовность"),
        ):
            with self.subTest(after=after), self.assertRaises(ValueError):
                plan.parse(fixtures.PLAN.replace(before, after))

    def test_link_must_cover_same_outcome_and_fault_in_one_non_observation(self):
        key, step, fault = "alg-page#rule-7", "tc-int-list#limit", "tc-flt-list/FLT-001"
        route = f"## Покрытие норм\n| {key} | {step} | Проверить отказ | {fault} |\n"
        text = fixtures.plan_for(f"{key}, {fault}", step)
        for wrong in (text.replace("Блокер", "наблюдение"), text.replace(", " + fault, ""),
                      text.replace(step, "tc-int-list#other")):
            self.assertTrue(plan.route_errors(plan.parse(wrong), route))
        self.assertFalse(plan.route_errors(plan.parse(text), route))

    def test_resolves_projected_clauses_steps_faults_and_change_criteria(self):
        key = "alg-page#rule-7"
        refs = "§8, A1, " + key + ", tc-flt-list/FLT-001"
        checks = plan.parse(fixtures.plan_for(refs, "tc-int-list#limit"))
        after = {
            "02-specifications/03-algorithms/alg-page.md": "## Правила\n7. Выдать отказ 403.\n".encode(),
            "02-specifications/08-test-cases/tc-int-list.md": (
                "## Шаги выполнения\n1. **Действие:** Запросить список. <!-- step:limit -->\n"
                "   **Тестовые данные:** заголовок page_size=150\n"
                "   **Ожидаемый результат:** Отказ 403. -> tc-flt-list/FLT-001\n").encode(),
            "02-specifications/08-test-cases/tc-flt-list.md": (
                "## Матрица отказов\n| FLT-001 | шаг 3 | business-reject | — | отказ 403 |"
                " -> alg-page | feasible | -> tc-int-list |\n").encode(),
        }
        change = "## 8. Критерии\n- A1. Проверен лимит.\n"
        self.assertFalse(plan.reference_errors(checks, change, after, after, ""))
        for name in after:
            with self.subTest(name=name):
                self.assertTrue(plan.reference_errors(checks, change, after, {**after, name: b"# Deleted"}, "", published=after))
        self.assertTrue(plan.reference_errors(checks, change.replace("A1", "<!-- A1 -->"), {}, after, ""))

    def test_explicit_acceptance_ids_need_checks_but_free_form_publication_items_do_not(self):
        change = ("## 8. Приёмка\n- [ ] A1. Доставлено сообщение.\n| A2 | Лишних отправок нет |\n"
                  "- [ ] Обновлён индекс.\n<!-- A3. Старая формулировка -->\n## 9. Дополнения\nA4. Вне §8.\n")
        for last in ("A2", "A20", "§8"):
            checks = plan.parse(fixtures.PLAN.replace("fn-send", "A1, " + last))
            errors = plan.reference_errors(checks, change, {}, {}, "")
            self.assertEqual(not errors, last == "A2", errors)
        checks = plan.parse(fixtures.PLAN.replace("fn-send", "§8"))
        self.assertFalse(plan.reference_errors(checks, "## 8. Итог\n- [ ] Сверить ссылки", {}, {}, ""))

    def test_task_links_reject_missing_or_hidden_checks(self):
        checks = plan.parse(fixtures.PLAN.replace(ROW, MORE))
        tasks = "## 1. Задачи\n- [x] Сверить TP:D1\n  Проверяется TP:R1, TP:Q1\n"
        plan.check_tasks(tasks, checks)
        for extra in ("", "TP:Z1", "<!-- TP:R1 -->", "\n## Лог изменений\nTP:R1"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                plan.check_tasks(tasks.replace("TP:R1", "") + extra, checks)

class PlanWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.c = fixtures.WorkflowTest()
        self.addCleanup(self.c.doCleanups)
        self.c.setUp()
        self.doc = self.c.change / "test-plan.md"

    def test_indented_fenced_example_cannot_be_the_only_link_in_a_task_group(self):
        c = self.c
        c.staged("implementation")
        c.planned("implementation")
        tasks = c.change / "tasks.md"
        text = ("## 1. Доставка\n### Тестирование\n- [ ] 1.1 Проверить доставку\n\n"
                "    ```md\n    - [x] Образец TP:D1\n    ```\n")
        c.write(tasks, text)
        self.assertIn("D1", c.cli("record", "tasks", ok=False)["error"])
        c.write(tasks, text.replace("доставку", "доставку TP:D1"))
        self.assertEqual(c.cli("record", "tasks")["next"], "feature-pr")
        self.assertEqual(flow.task_snapshot(tasks.read_text(encoding="utf-8"))[1].checked, [False])

    def test_published_example_preserves_the_receipt_but_cannot_supply_a_missing_task_link(self):
        for real_link in ("", " TP:D1"):
            with self.subTest(real_link=real_link):
                c = fixtures.WorkflowTest()
                self.addCleanup(c.doCleanups)
                c.setUp()
                c.staged("implementation")
                c.planned("implementation")
                path = c.change / "tasks.md"
                tasks = ("## 1. Доставка\n### Тестирование\n- [ ] 1.1 Передать" + real_link +
                         "\n\n    ```md\n    - [x] Образец TP:D1\n    ```\n")
                c.write(path, tasks)
                parse = plan.task_document
                with patch.object(plan, "task_document", lambda text, **kw: parse(text, legacy_blocks=True)):
                    c.cli("record", "tasks")
                    c.integrate()
                    # Recreate an already published 4.2 receipt, predating RED.
                    with patch.object(flow.Workflow, "needs_red", return_value=False):
                        c.publish()
                    c.write(path, tasks.replace("[ ]", "[x]"))
                    self.assertEqual(c.verified("pass")["tasks_total"], 2)
                    c.commit("Both checkboxes marked")
                    self.assertEqual(c.certified()["next"], "release-complete")
                status = c.cli("status")
                self.assertEqual((status["tasks_total"], status["tasks_complete"]), (1, 1))
                c.cli("gate", "certify", ok=False)
                if not real_link:
                    self.assertEqual(status["next"], "inspect-sync")
                    self.assertIn("D1", status["reason"])
                    continue
                self.assertEqual((status["checks"]["sync"], status["next"]), ("pass", "verify"))
                c.write(path, tasks.replace("Образец", "Другой текст"))
                self.assertEqual(c.cli("status")["next"], "inspect-sync")
                c.write(path, tasks.replace("[ ]", "[x]"))
                self.assertEqual(c.verified("pass")["next"], "certify")
                self.assertEqual(c.certified()["next"], "release-complete")

    def test_threshold_after_an_ac_mention_blocks_review_without_a_route(self):
        c = self.c
        prefix = ("### AC-01\nОплата отклоняется при превышении лимита.\n"
                  "AC-01 применяется к дебетовым картам.\nЛимит ")
        original = fixtures.ORIGINAL.replace("## Delivery", "## Критерии приёмки")
        c.write(c.specs / fixtures.TARGET, original.replace("Pending", prefix + "10 рублей."))
        c.staged(outcome=prefix + "20 рублей.")
        draft = c.change / "change.md"
        c.write(draft, draft.read_text(encoding="utf-8").replace("## Delivery", "## Критерии приёмки"))
        c.write_route()
        c.start_review()
        coverage = c.cli("coverage", "--test-plan", ok=False)
        self.assertEqual(coverage["clauses"], ["fn-send#AC-01"])
        self.assertIn("missing check", " ".join(coverage["errors"]))
        c.write_review()
        self.assertIn("fn-send#AC-01", c.cli("record", "review", ok=False)["error"])

    def test_missing_emphasized_criterion_blocks_review_until_the_plan_covers_it(self):
        c = self.c
        c.staged()
        change = c.change / "change.md"
        c.write(change, change.read_text(encoding="utf-8") +
                "## 8. Приёмка\n- [ ] A1. Адресат получил сообщение.\n- [ ] **`A2`**. Повтор не доставляется.\n")
        c.write_route()
        c.start_review("A1")
        c.write_review()
        for args in (("coverage", "--test-plan"), ("record", "review")):
            with self.subTest(args=args):
                self.assertIn("missing check for change.md §8 A2", str(c.cli(*args, ok=False)))
        c.start_review("fn-send, A1, A2")
        c.write_review()
        self.assertEqual(c.cli("record", "review")["next"], "approval")

    def test_literal_markers_preserve_a_second_blocker_through_registration_and_verify(self):
        c = self.c
        c.staged()
        c.write_route()
        example = "\nВход `<!--`\n\n{}\n\nКонец `-->`\n"
        group = fixtures.PLAN.split("## Проверки\n")[1].split("## Восстановление")[0]
        c.write(self.doc, fixtures.PLAN.replace("## Восстановление",
                example.format(group.replace("D1", "B2")) + "## Восстановление"))
        self.assertEqual(c.cli("record", "test-plan")["test_plan"], {"D1": "блокер", "B2": "блокер"})
        c.cli("begin", "review")
        c.write_review()
        c.cli("record", "review")
        c.cli("record", "approve", "--basis", "Delivery confirmed")
        tasks = c.change / "tasks.md"
        c.write(tasks, "## 1. Доставка\n- [ ] Проверить TP:D1\n")
        self.assertIn("B2", c.cli("record", "tasks", ok=False)["error"])
        c.write(tasks, "## 1. Доставка\n- [ ] Проверить TP:D1 TP:B2\n")
        c.cli("record", "tasks")
        c.integrate()
        c.publish()
        token = c.cli("begin", "verify")["report_inputs"]["verify"]
        c.write_verification(token, "N/A", "Delivery evidence")
        self.assertEqual(c.cli("record", "verify", "--verdict", "na")["next"], "certify")

    def test_implementation_task_under_subheading_must_be_complete_before_verify(self):
        c = self.c
        c.staged("implementation")
        c.planned("implementation")
        path = c.change / "tasks.md"
        tasks = ("## 1. Доставка\n- [x] 1.1 Передать TP:D1\n### Тестирование\n"
                 "- [ ] 1.2 Проверить отсутствие дублей\n")
        c.write(path, tasks)
        c.cli("record", "tasks")
        c.integrate()
        c.publish()
        c.run_red()
        c.cli("gate", "apply")
        status = c.cli("status")
        self.assertEqual((status["tasks_complete"], status["tasks_total"], status["next"]), (1, 2, "apply"))
        c.cli("gate", "verify", ok=False)
        c.write(path, tasks.replace("[ ]", "[x]"))
        c.implement()
        self.assertEqual(c.cli("gate", "verify")["next"], "verify")
        self.assertEqual(c.verified("pass")["next"], "certify")
        c.commit("All implementation checks complete")
        self.assertEqual(c.certified()["next"], "release-complete")

    def test_published_raw_subgroup_marks_preserve_sync_but_require_all_tasks_at_verify(self):
        c = self.c
        c.staged("implementation")
        c.planned("implementation")
        path = c.change / "tasks.md"
        tasks = "## 1. Доставка\n- [x] Передать TP:D1\n### Тестирование\n- [x] Исключить дубли\n"
        c.write(path, tasks)
        parse = plan.task_document

        def previous_parser(text, **kwargs):
            doc = parse(text, raw_subgroup_marks=True)
            return doc._replace(checked=doc.checked[:1])

        with patch.object(plan, "task_document", previous_parser):
            c.cli("record", "tasks")
            c.integrate()
            with patch.object(flow.Workflow, "needs_red", return_value=False):
                c.publish()
            c.verified("pass")
            self.assertEqual(c.certified()["next"], "release-complete")
        status = c.cli("status")
        self.assertEqual((status["checks"]["sync"], status["tasks_total"], status["next"]), ("pass", 2, "verify"))
        c.cli("gate", "certify", ok=False)
        c.write(path, tasks.replace("[x] Исключить", "[ ] Исключить"))
        self.assertEqual(c.cli("status")["next"], "apply")
        c.write(path, tasks.replace("Исключить", "Разрешить"))
        self.assertEqual(c.cli("status")["next"], "inspect-sync")
        c.write(path, tasks)
        self.assertEqual(c.verified("pass")["next"], "certify")
        self.assertEqual(c.certified()["next"], "release-complete")

    def test_a_status_between_task_and_link_invalidates_open_and_published_sync(self):
        c = self.c
        c.staged()
        c.approved()
        tasks = c.change / "tasks.md"
        valid = "## 1. Доставка\n- [ ] Передать\n  TP:D1\n"
        broken = valid.replace("  TP:", "> **Статус**: Приостановлено\n  TP:")
        c.write(tasks, valid)
        c.cli("record", "tasks")
        c.integrate()
        c.cli("gate", "sync")
        target = c.specs / fixtures.TARGET
        old = flow.file_hash(target)
        c.write(target, fixtures.ORIGINAL.replace("Pending", "Sent"))
        c.write(c.change / "apply-report.md", "certification: pending")
        c.write(c.change / "apply-transaction.json", json.dumps({"baseline_sha": c.baseline, "targets": [
            {"path": fixtures.TARGET, "before_sha256": old, "after_sha256": flow.file_hash(target)}]}))
        c.write(tasks, broken)
        self.assertIn("D1", c.cli("record", "sync", ok=False)["error"])
        self.assertEqual(c.cli("status")["next"], "recover-sync")
        c.write(tasks, valid)
        c.cli("record", "sync")
        c.commit("Published")
        c.write(tasks, broken)
        self.assertEqual(c.cli("status")["next"], "inspect-sync")
        c.cli("gate", "verify", ok=False)

    def start_release(self):
        c = self.c
        c.commit("Legacy case, matrix and fault outcome source")
        flow.release.start(c.root, "one")
        c.commit("Release")
        flow.release.feature(c.root, "send")
        c.staged()
        c.write_route()

    def prepare_drain(self, *, drop=True, previous_result=None, proposed_result=None):
        c = self.c
        c.fixture(open_release=False)
        path = "02-specifications/08-test-cases/tc-int-drain.md"
        nfr = "01-requirements/03-nfr/nfr-queue.md"
        c.write(c.specs / nfr, "---\ntype: nfr\nslug: nfr-queue\nfactory: demo\nstatus: draft\n---\n"
                "# Очередь\n\n- NFR-PERF-01. Освободить очередь за 30 минут.\n")
        c.write(c.specs / fixtures.TARGET, fixtures.ORIGINAL + "\n## Критерии приёмки\n- AC-01: События совпадают.\n")
        intro = """---
type: test-integration
slug: tc-int-drain
factory: demo
criticality: medium
status: draft
---
# Разбор очереди

## Классификация
- scope: integration
- objectives: [functional, performance]
- path: happy
- techniques: []
- impact: isolated

## Поверхности
| Шаг | Роль | Поверхность | Условие |
|---|---|---|---|
| drain | observe | -> fn-send | Сверить события |

## Шаги выполнения
"""
        step = """1. **Действие:** Сверьте события. <!-- step:drain -->
   **Тестовые данные:** 100 событий
   **Ожидаемый результат:** множества совпадают. -> fn-send#AC-01"""
        table = "\n\n   | Окно | Основание |\n   |---|---|\n   | 30 минут | -> nfr-queue#NFR-PERF-01 |"
        previous = step + table if previous_result is None else step.replace("множества совпадают.", previous_result)
        c.write(c.specs / path, intro + previous + "\n")
        c.commit("Legacy result is the last NFR check")
        flow.release.start(c.root, "one")
        c.commit("Release")
        flow.release.feature(c.root, "send")
        proposed = step if drop else step.replace("Сверьте", "Сопоставьте") + table
        if proposed_result is not None:
            proposed = step.partition("**Ожидаемый результат:**")[0] + "**Ожидаемый результат:**" + proposed_result
        c.staged(outcome=proposed)
        draft = c.change / "change.md"
        c.write(draft, draft.read_text(encoding="utf-8").replace(fixtures.TARGET, path)
                .replace("function | fn-send", "test-integration | tc-int-drain")
                .replace("## Delivery", "## Шаги выполнения"))
        c.write_route("tc-int-drain")
        c.start_review("fn-send#AC-01", "tc-int-drain#drain")
        c.write_review()
        return path, intro + proposed + "\n"

    def publish_case(self, path, text):
        c = self.c
        c.cli("record", "review")
        c.cli("record", "approve", "--basis", "Delivery confirmed")
        c.write(c.change / "tasks.md", "## 1. Доставка\n- [ ] Сверить TP:D1\n")
        c.cli("record", "tasks")
        self.publish_documents({path: text})

    def publish_documents(self, documents):
        c = self.c
        c.integrate()
        c.cli("gate", "sync")
        targets = []
        for path, text in documents.items():
            target = c.specs / path
            old = flow.file_hash(target) if target.is_file() else None
            c.write(target, text)
            targets.append({"path": path, "before_sha256": old, "after_sha256": flow.file_hash(target)})
        c.write(c.change / "apply-report.md", "certification: pending")
        c.write(c.change / "apply-transaction.json", json.dumps({"baseline_sha": c.baseline, "targets": targets}))
        c.cli("record", "sync")
        c.commit("Sync the reviewed documents")

    def test_sync_updated_does_not_require_the_unchanged_second_norm(self):
        c = self.c
        c.fixture(open_release=False)
        original = (fixtures.ORIGINAL.replace("criticality:", "status: actual\nupdated: 2026-12-01\ncriticality:")
                    .replace("Pending", "- AC-01: Срок 5 секунд.\n## Повторы\n- AC-02: Дубликата нет."))
        c.write(c.specs / fixtures.TARGET, original)
        c.commit("Two norms in separate sections")
        flow.release.start(c.root, "one")
        c.commit("Release")
        flow.release.feature(c.root, "send")
        c.staged(outcome="- AC-01: Срок 8 секунд.")
        c.planned(basis="fn-send#AC-01")
        self.assertEqual(c.cli("coverage", "--test-plan")["clauses"], ["fn-send#AC-01"])
        published = original.replace("5 секунд", "8 секунд").replace("2026-12-01", "2026-12-22")
        self.publish_documents({fixtures.TARGET: published})
        self.assertEqual(c.verified()["next"], "certify")
        self.assertEqual(c.certified()["next"], "release-complete")
        self.assertEqual(c.cli("status")["coverage"], "покрытие есть")

    def test_sync_added_document_accepts_updated_and_draft_to_actual(self):
        c = self.c
        path = "01-requirements/02-functions/fn-new.md"
        draft = (fixtures.ORIGINAL.replace("fn-send", "fn-new")
                 .replace("criticality:", "status: draft\nupdated: 2026-12-01\ncriticality:")
                 .replace("Pending", "- AC-01: Срок 5 секунд.\n## Повторы\n- AC-02: Дубликата нет."))
        c.cli("new")
        c.write(c.change / "proposal.md", "Add delivery.\n")
        c.write(c.change / "new/fn-new.md", draft)
        c.write(c.change / "change.md", f"""# Change: send
> **Статус**: Черновик
> **Область**: spec-only
## 2. Затронутые артефакты
### 2.1. MODIFIED
Нет изменений.
### 2.2. ADDED
| # | Тип | Slug | Путь | Описание |
|---|---|---|---|---|
| 1 | function | fn-new | {path} | Added |
### 2.3. REMOVED
Нет изменений.
## 4. MODIFIED
Нет изменений.
## 5. ADDED
- `new/fn-new.md` — new
""")
        c.planned(slugs=("fn-new",), basis="fn-new#AC-01, fn-new#AC-02")
        published = draft.replace("draft", "actual").replace("2026-12-01", "2026-12-22")
        index = f"## 3. Требования\n### 3.2. Функции\n + `{path}` # Send\n"
        self.publish_documents({path: published, "00-masterspec-index.md": index})
        self.assertEqual(c.verified()["next"], "certify")
        self.assertEqual(c.certified()["next"], "release-complete")
        self.assertEqual(c.cli("status")["coverage"], "покрытие есть")

    def test_sync_updated_does_not_authorize_other_frontmatter_changes(self):
        c = self.c
        c.staged(outcome="- AC-01: Срок 5 секунд.")
        c.planned(basis="fn-send#AC-01")
        published = (fixtures.ORIGINAL.replace("Pending", "- AC-01: Срок 5 секунд.")
                     .replace("criticality: low", "criticality: high\nupdated: 2026-12-22"))
        self.publish_documents({fixtures.TARGET: published})
        blocked = c.cli("status")
        self.assertIsNone(blocked["coverage"])
        self.assertIn("normative revision differs", blocked["reason"])
        c.cli("gate", "certify", ok=False)

    def test_missing_table_obligation_blocks_before_review_even_without_a_plan_link_to_the_nfr(self):
        path, _ = self.prepare_drain()
        for args in (("coverage",), ("coverage", "--test-plan"), ("record", "review")):
            with self.subTest(args=args):
                result = self.c.cli(*args, ok=False)
                self.assertIn("nfr-queue#NFR-PERF-01: lost the last test step", str(result))

    def test_wrapping_the_original_result_cannot_waive_the_last_nfr_at_review(self):
        self.prepare_drain(previous_result="Сверка завершилась\n   успешно. ->\n   \u00a0nfr-queue#NFR-PERF-01")
        error = self.c.cli("record", "review", ok=False)["error"]
        self.assertIn("nfr-queue#NFR-PERF-01: lost the last test step", error)

    def test_future_reader_losing_the_same_link_on_both_sides_cannot_revalidate_a_receipt(self):
        c = self.c
        self.publish_case(*self.prepare_drain(drop=False))
        self.assertEqual(c.verified()["next"], "certify")
        c.commit("Verified the legacy data")
        self.assertEqual(c.certified()["next"], "release-complete")
        import case_index
        read = case_index.previous_evidence

        def lossy(index, path, **options):
            view = read(index, path, **options)
            if path.endswith("tc-int-drain.md"):
                view["steps"] = {"drain": ["fn-send#AC-01"]}
            return view

        with patch.object(case_index, "previous_evidence", lossy):
            status = c.cli("status")
            self.assertEqual(status["next"], "verify")
            self.assertIn("step bindings differ", status["reason"])
            c.cli("record", "certify", "--verdict", "pass", ok=False)
        self.assertEqual(c.cli("status")["next"], "release-complete")

    def prepare_page(self, *, direct=False, extra_fault="", code_example=False):
        c = self.c
        c.fixture(open_release=False)
        alg = "02-specifications/03-algorithms/alg-page.md"
        cases = c.specs / "02-specifications/08-test-cases"
        rule = "alg-page#rule-9"
        remaining = "7. Размер от 1 до 100."
        original = "---\ntype: algorithm\nslug: alg-page\nform: procedural\n---\n## Правила\n" + remaining + "\n"
        if direct:
            original = original.replace("form:", "status: draft\nform:")
        evidence = rule if direct else "tc-flt-page/FLT-003"
        c.write(c.specs / alg, original + "9. При превышении выдать отказ 403.\n")
        c.write(cases / "tc-int-page.md", "## Шаги выполнения\n1. **Действие:** Запросить. <!-- step:limit -->\n"
                f"   **Тестовые данные:** 150\n   **Ожидаемый результат:** Отказ 403. -> {evidence}\n")
        c.write(cases / "tc-flt-page.md", "## Матрица отказов\n"
                f"| FLT-003 | шаг 3 | business-reject | — | отказ 403 | -> {rule} | feasible | -> tc-int-page |\n"
                + extra_fault)
        if code_example:
            self.indent_page_steps()
        self.start_release()
        return alg, rule, original, remaining

    def page_review(self, fault="tc-flt-page/FLT-003"):
        c = self.c
        basis = "fn-send"
        if fault:
            basis += ", " + fault
            route = c.write_route()
            c.write(route, route.read_text(encoding="utf-8") +
                    f"\n## Покрытие норм\n| fn-send | tc-int-page#limit | Проверить отказ | {fault} |\n")
        c.start_review(basis, "tc-int-page#limit")

    def publish_page(self, fault="tc-flt-page/FLT-003"):
        c = self.c
        self.page_review(fault)
        c.write_review()
        c.cli("record", "review")
        c.cli("record", "approve", "--basis", "Delivery confirmed")
        c.write(c.change / "tasks.md", "## 1. Доставка\n- [ ] Передать TP:D1\n")
        c.cli("record", "tasks")
        c.integrate()
        c.publish()

    def indent_page_steps(self):
        case = self.c.specs / "02-specifications/08-test-cases/tc-int-page.md"
        original = case.read_text(encoding="utf-8")
        heading, steps = original.split("\n", 1)
        self.c.write(case, heading + "\n\n" + textwrap.indent(steps, "    "))
        return case, original

    def invalid_page_steps(self):
        case = self.c.specs / "02-specifications/08-test-cases/tc-int-page.md"
        original = case.read_text(encoding="utf-8")
        fault = "-> tc-flt-page/FLT-003"
        result = "Отказ 403. " + fault
        marker = "<!-- step:limit -->"
        example = f"<div><pre><code>{fault} </code></pre></div>"
        definition = f'[архив]: ./old.md "{result} в версии 4.1"'
        return case, {
            "setext postconditions": original.replace("\n1.", "\n\nПостусловия\n-----------\n\n1."),
            "reference definition": original.replace(" " + result, "\n\n   " + definition),
            "link title": original.replace(fault, f'[Архив](./old.md "{fault} в версии 4.1")'),
            "wrapped example": original.replace(" " + fault, "\n\n   " + example),
            "inline example": original.replace(fault, example),
            "comment between spans": original.replace(fault, f"`один\n   ` <!-- {fault} --> `два\n   `"),
            "marker in HTML code": original.replace(marker, f"<code>{marker}</code>"),
            "hidden result": original.replace(" " + result, "\n\n   <div hidden>\n\n   " + result + "\n\n   </div>"),
            "hidden step": original.replace("\n1.", "\n\n<div hidden>\n\n1.") + "\n</div>\n",
            "HTML postconditions": original.replace("\n1.", "\n\n<h2>Постусловия</h2>\n\n1."),
        }

    def assert_page_review_blocked(self, fault="tc-flt-page/FLT-003"):
        c = self.c
        self.page_review(fault)
        c.write_review()
        for args in (("coverage", "--test-plan"), ("record", "review")):
            with self.subTest(args=args):
                self.assertIn("tc-int-page#limit", str(c.cli(*args, ok=False)))

    def assert_page_verification_blocked(self):
        c = self.c
        self.assertEqual(c.cli("status")["checks"]["test_plan"], "stale")
        token = c.cli("begin", "verify")["report_inputs"]["verify"]
        c.write_verification(token, "PASS", "Delivery evidence")
        error = c.cli("record", "verify", "--verdict", "pass", ok=False)["error"]
        self.assertIn("tc-int-page#limit", error)
        c.cli("gate", "certify", ok=False)
        c.cli("record", "certify", "--verdict", "pass", ok=False)

    def test_invalid_external_step_blocks_coverage_and_review(self):
        c = self.c
        self.prepare_page()
        case, variants = self.invalid_page_steps()
        for kind, body in variants.items():
            with self.subTest(kind=kind):
                c.write(case, body)
                self.assert_page_review_blocked()

    def test_invalid_external_step_after_sync_blocks_fresh_verification(self):
        c = self.c
        self.prepare_page()
        self.publish_page()
        case, variants = self.invalid_page_steps()
        for kind, body in variants.items():
            with self.subTest(kind=kind):
                c.write(case, body)
                c.commit(kind)
                self.assert_page_verification_blocked()

    def test_external_step_in_indented_code_cannot_support_review(self):
        self.prepare_page(code_example=True)
        self.assert_page_review_blocked(fault=None)

    def test_external_step_indented_after_sync_blocks_fresh_verification_and_certification(self):
        c = self.c
        self.prepare_page()
        self.publish_page()
        case, original = self.indent_page_steps()
        c.commit("Turn the external case into an indented code example")
        self.assert_page_verification_blocked()
        c.write(case, original)
        c.commit("Restore the live step")
        self.assertEqual(c.verified("pass")["next"], "certify")
        self.assertEqual(c.certified()["next"], "release-complete")

    def test_legacy_matrix_cannot_silently_select_the_unlinked_spelling_of_a_duplicate(self):
        c = self.c
        self.prepare_page(extra_fault="| [FLT-003](./log.md) | шаг 3 | business-reject | — | отказ 409 | "
                                      "-> alg-absent#rule-5 | feasible | -> tc-int-page |\n")
        self.page_review()
        c.write_review()
        for args in (("coverage", "--test-plan"), ("record", "review")):
            with self.subTest(args=args):
                self.assertIn("expected one feasible fault row", str(c.cli(*args, ok=False)))

    def publish_pair(self, order, *, extra_rule=""):
        c = self.c
        alg, rule, original, remaining = self.prepare_page()

        def finish():
            self.assertFalse(c.cli("coverage", "--test-plan")["errors"])
            c.write_review()
            c.cli("record", "review")
            c.cli("record", "approve", "--basis", "Owner confirmed the change")
            c.write(c.change / "tasks.md", "## 1. Plan\n- [ ] Check TP:D1\n")
            c.cli("record", "tasks")
            c.commit("Plan " + c.change.name)
            c.git("switch", "release/one")

        self.page_review()
        finish()
        flow.release.feature(c.root, "retire")
        c.change = c.changes / "retire"
        c.staged(outcome=remaining)
        draft = c.change / "change.md"
        c.write(draft, draft.read_text(encoding="utf-8").replace(fixtures.TARGET, alg)
                .replace("function | fn-send", "algorithm | alg-page").replace("## Delivery", "## Правила"))
        route = c.write_route("alg-page")
        c.write(route, route.read_text(encoding="utf-8") + f"\n## Покрытие норм\n| {rule} | removed | Исключение снято. |\n"
                "## Scope-fence\n| tc-flt-page | Старый отказ будет пересмотрен отдельно. |\n")
        c.start_review("alg-page#rule-7")
        finish()
        for name in order:
            c.git("merge", "--no-ff", "feature/one/" + name, "-m", "Merge " + name)
        flow.release.plan_release(c.root, order, [], [])
        baseline = c.commit("Publish " + order[0] + " first")
        self.assertEqual(c.cli("status", name=order[1])["next"], "wait-sync")
        if order[0] == "send":
            c.change = c.changes / "send"
            c.publish(expected="wait-release-sync")
            baseline = c.git("rev-parse", "HEAD")
            c.change = c.changes / "retire"
        c.cli("gate", "sync")
        old = flow.file_hash(c.specs / alg)
        c.write(c.specs / alg, original + extra_rule)
        c.write(c.change / "apply-report.md", "certification: pending")
        c.write(c.change / "apply-transaction.json", json.dumps({"baseline_sha": baseline, "targets": [
            {"path": alg, "before_sha256": old, "after_sha256": flow.file_hash(c.specs / alg)}]}))
        c.cli("record", "sync")
        c.commit("Rule 9 retired")
        return rule

    def test_declared_retirement_must_have_happened_in_this_publication(self):
        c = self.c
        rule = self.publish_pair(["send", "retire"], extra_rule="9. Вернуть результат и время ответа.\n")
        status = c.cli("status")
        self.assertIn(rule, status["reason"])
        self.assertIn("removed", status["reason"])
        token = c.cli("begin", "verify")["report_inputs"]["verify"]
        c.write_verification(token, "N/A", "Check publication")
        self.assertIn(rule, c.cli("record", "verify", "--verdict", "na", ok=False)["error"])
        c.cli("gate", "certify", ok=False)

    def test_deprecated_direct_step_owner_cannot_receive_even_fresh_positive_evidence(self):
        c = self.c
        alg, rule, _, _ = self.prepare_page(direct=True)
        owner = c.specs / alg
        original = owner.read_text(encoding="utf-8")
        self.publish_page(fault=None)
        c.write(owner, original.replace("status: draft", "status: deprecated"))
        c.commit("Retire the external algorithm, preserving rule 9")
        for verdict, label in (("pass", "PASS"), ("na", "N/A")):
            with self.subTest(verdict=verdict):
                token = c.cli("begin", "verify")["report_inputs"]["verify"]
                c.write_verification(token, label, "Delivery evidence")
                error = c.cli("record", "verify", "--verdict", verdict, ok=False)["error"]
                self.assertIn(rule, error)
                self.assertIn("retired", error)
                c.cli("gate", "certify", ok=False)
        c.write(owner, original)
        c.commit("Restore the applicable algorithm")
        self.assertEqual(c.verified()["next"], "certify")
        self.assertEqual(c.certified()["next"], "release-complete")

    def test_later_publication_cannot_retire_a_live_fault_source_for_a_verified_plan(self):
        c = self.c
        rule = self.publish_pair(["send", "retire"])
        self.assertEqual(c.verified()["next"], "certify")  # the intentional retirement still resolves
        self.assertEqual(c.certified()["next"], "release-complete")
        c.change = c.changes / "send"
        token = c.cli("begin", "verify")["report_inputs"]["verify"]
        for verdict, label in (("pass", "PASS"), ("na", "N/A")):
            c.write_verification(token, label, "Delivery evidence")
            error = c.cli("record", "verify", "--verdict", verdict, ok=False)["error"]
            self.assertIn(rule, error)
            c.cli("gate", "certify", ok=False)
        with patch.object(flow.Workflow, "check_published_plan"):
            c.cli("record", "verify", "--verdict", "na")
        state = c.cli("status")
        self.assertEqual((state["next"], state["checks"]["verify"]), ("verify", "stale"))
        self.assertIn(rule, state["reason"])
        c.cli("gate", "certify", ok=False)
        self.assertEqual(c.verified("fail")["next"], "verify")

    def test_publication_recovers_an_unrouted_setext_norm_even_with_a_bare_owner_plan(self):
        c = self.c
        path, key = "01-requirements/03-nfr/nfr-window.md", "nfr-window#NFR-PERF-01"
        original = ("---\ntype: nfr\nslug: nfr-window\nfactory: demo\nstatus: draft\n---\n"
                    "## Сроки\n\nNFR-PERF-01: Не дольше 5 секунд.\n---\n").encode()
        published = original.replace(b"5", b"8")
        (c.specs / path).parent.mkdir(parents=True, exist_ok=True)
        (c.specs / path).write_bytes(original)
        receipt = {"baseline_sha": c.commit("Original deadline"), "before": {path: flow.digest(original)},
                   "targets": {path: flow.digest(published)}}
        (c.specs / path).write_bytes(published)
        engine = flow.Workflow(c.root, "send")
        engine.route_text = ""
        before, own = engine.publication_delta({"send": receipt})
        checks = plan.parse(fixtures.PLAN.replace("fn-send", "nfr-window"))
        errors = plan.reference_errors(checks, "", before, {path: published}, "", published=own)
        self.assertIn(key, " ".join(errors))
        # A following package's edit cannot be attributed to this package.
        self.assertFalse(plan.reference_errors(checks, "", before, {path: published}, "", published=before))

    def test_retirement_on_a_shared_owner_belongs_only_to_the_package_that_removed_the_rule(self):
        c = self.c
        path, rule = "02-specifications/03-algorithms/alg-page.md", "alg-page#rule-9"
        original = "## Правила\n7. Выдать страницу.\n9. Отказать при превышении лимита.\n".encode()
        intermediate = original.replace(b"7.", b"8.")
        final = intermediate.split(b"9.")[0]
        receipts = {}
        (c.specs / path).parent.mkdir(parents=True, exist_ok=True)
        for writer, before, published in (("send", original, intermediate), ("retire", intermediate, final)):
            (c.specs / path).write_bytes(before)
            receipts[writer] = {"baseline_sha": c.commit("Before " + writer), "before": {path: flow.digest(before)},
                                "targets": {path: flow.digest(published)}}
        (c.specs / path).write_bytes(final)
        checks = plan.parse(fixtures.plan_for(rule + ", alg-page#rule-8"))
        for writer in receipts:
            engine = flow.Workflow(c.root, writer)
            engine.route_text = f"## Покрытие норм\n| {rule} | removed | Проверить снятие. |\n"
            before, published = engine.publication_delta(receipts)
            errors = plan.reference_errors(checks, "", before, {path: final}, engine.route_text, published=published)
            self.assertEqual(bool(errors), writer == "send", errors)
        crlf = intermediate.replace(b"\n", b"\r\n")
        receipts["retire"]["before"][path] = flow.digest(crlf)
        self.assertEqual(engine.publication_delta(receipts)[0][path], crlf)
        receipts["retire"]["before"][path] = flow.digest(original)
        with self.assertRaisesRegex(ValueError, "baseline"):
            engine.publication_delta(receipts)

    def test_preceding_publication_invalidates_the_source_of_a_regression_fault(self):
        c = self.c
        rule = self.publish_pair(["retire", "send"])
        c.change = c.changes / "send"
        self.assertIn(rule, " ".join(c.cli("coverage", "--test-plan", ok=False)["errors"]))
        state = c.cli("status")
        self.assertEqual(state["route_run"]["state"], "current")
        self.assertEqual(state["next"], "test-plan")
        for event in ("test_plan", "review", "approval", "tasks"):
            self.assertEqual(state["checks"][event], "stale")
        c.cli("gate", "sync", ok=False)
        self.assertNotIn("sync_ticket", json.loads((c.change / ".mspx-state.json").read_bytes()))

    def test_external_fault_owner_changes_after_verify_require_renewed_evidence(self):
        c = self.c
        alg, _, _, _ = self.prepare_page()
        owner = c.specs / alg
        original = owner.read_text(encoding="utf-8")
        self.publish_page()
        self.assertEqual(c.verified()["next"], "certify")
        c.cli("gate", "certify")
        for replacement in (original.replace("403", "409"), original.replace("9.", "10.")):
            with self.subTest(replacement=replacement):
                c.write(owner, replacement)
                state = c.cli("status")
                self.assertEqual((state["next"], state["checks"]["verify"]), ("verify", "stale"))
                c.cli("gate", "certify", ok=False)
                c.cli("record", "certify", "--verdict", "pass", ok=False)
        token = c.cli("begin", "verify")["report_inputs"]["verify"]
        c.write_verification(token, "N/A", "Delivery evidence")
        self.assertIn("alg-page#rule-9", c.cli("record", "verify", "--verdict", "na", ok=False)["error"])
        c.write(owner, original)
        c.cli("record", "verify", "--verdict", "na", ok=False)
        self.assertEqual(c.verified()["next"], "certify")
        self.assertEqual(c.certified()["next"], "release-complete")

    def test_old_receipt_that_omitted_a_row_needs_new_review_but_repeating_a_valid_plan_is_a_no_op(self):
        c = self.c
        c.staged()
        c.write_route()
        extra = "B2 | fn-send | нет: разовая сверка | Повторить отправку | Отказ в повторе | Блокер |"
        c.write(self.doc, fixtures.PLAN.replace(ROW, ROW + "\n" + extra))
        c.cli("record", "test-plan")
        c.cli("begin", "review")
        c.write_review()
        c.cli("record", "review")
        c.cli("record", "approve", "--basis", "Delivery confirmed by owner")
        tasks = c.change / "tasks.md"
        for note in ("### Примеры\nTP:B2", "> **Статус**: Для TP:B2 нет задачи."):
            c.write(tasks, "## 1. Доставка\n- [ ] Проверка TP:D1\n" + note + "\n")
            self.assertIn("B2", c.cli("record", "tasks", ok=False)["error"])
        c.write(tasks, "## 1. Доставка\n- [ ] Проверка TP:D1\n  Проверить повтор TP:B2\n")
        c.cli("record", "tasks")
        journal = c.change / ".mspx-state.json"
        valid = journal.read_bytes()
        self.assertEqual(c.cli("record", "test-plan")["next"], "feature-pr")
        self.assertEqual(journal.read_bytes(), valid)
        old = json.loads(valid)
        del old["test-plan"]["checks"]["B2"]
        flow.write_json(journal, old)
        self.assertEqual(c.cli("status")["next"], "test-plan")
        c.cli("begin", "review", ok=False)
        self.assertEqual(c.cli("record", "test-plan")["next"], "review")
        self.assertIn(old["review"], json.loads(journal.read_bytes())["review_history"])
        c.cli("record", "approve", "--basis", "Obsolete", ok=False)
        c.cli("gate", "plan", ok=False)

    def test_checking_a_new_plan_skips_broken_previous_implementation_inputs(self):
        c = self.c
        read = Path.read_bytes

        def guarded(path):
            self.assertNotIn(path.name, ("design.md", "tasks.md"))
            return read(path)

        for route in ("spec-only", "implementation"):
            with self.subTest(route=route):
                if route == "implementation":
                    c.fixture()
                c.staged(route)
                c.planned(route)
                c.integrate()
                (c.change / "tasks.md").write_bytes(b"\xff")
                if route == "implementation":
                    (c.change / "design.md").write_bytes(b"\xff")
                c.write(c.change / "test-plan.md", fixtures.PLAN.replace("доставки", "доставки адресату"))
                self.assertEqual(c.cli("status")["next"], "test-plan")
                with patch.object(Path, "read_bytes", guarded):
                    for args in ((), ("--test-plan",)):
                        self.assertFalse(c.cli("coverage", *args)["errors"])
                    self.assertEqual(c.cli("record", "test-plan")["next"], "review")
                c.cli("gate", "sync", ok=False)

    def test_only_selected_faults_pin_their_machine_contract_even_when_implicit(self):
        c = self.c
        c.fixture(open_release=False)
        cases = c.specs / "02-specifications/08-test-cases"
        c.write(cases / "tc-int-page.md", "## Шаги выполнения\n1. **Действие:** Запросить. <!-- step:limit -->\n"
                "   **Тестовые данные:** 150\n   **Ожидаемый результат:** Отказ 403. -> tc-flt-page/FLT-001\n")
        c.write(cases / "tc-flt-page.md", "## Матрица отказов\n"
                "| FLT-001 | шаг 1 | business-reject | — | отказ 403 | -> api-history/list | feasible | -> tc-int-page |\n"
                "| FLT-002 | шаг 2 | timeout | — | отказ 503 | -> api-other/list | feasible | -> tc-int-other |\n")
        api = c.specs / "02-specifications/04-apis/external"
        for slug in ("api-history", "api-other"):
            c.write(api / f"{slug}.md", f"---\ntype: api\nslug: {slug}\nscope: external\n"
                    f"sidecar_format: openapi-3.1\nsidecar: {slug}.openapi.yaml\n---\n# Contract\n")
            c.write(api / f"{slug}.openapi.yaml", "openapi: 3.1.0\npaths:\n  /history:\n    get:\n      operationId: list\n")
        self.start_release()
        self.page_review("tc-flt-page/FLT-001")
        c.write_review()
        c.cli("record", "review")
        c.cli("record", "approve", "--basis", "Delivery confirmed")
        original = (api / "api-history.openapi.yaml").read_text(encoding="utf-8")
        c.write(api / "api-other.openapi.yaml", "openapi: 3.1.0\npaths: {}\n")
        self.assertEqual(c.cli("status")["checks"]["approval"], "pass")
        c.write(api / "api-history.openapi.yaml", "openapi: 3.1.0\npaths: {}\n")
        self.assertIn("api-history/list", " ".join(c.cli("coverage", "--test-plan", ok=False)["errors"]))
        self.assertEqual(c.cli("status")["next"], "test-plan")
        for slug in ("api-history", "api-other"):
            c.write(api / f"{slug}.openapi.yaml", original)
        c.write(c.change / "tasks.md", "## 1. Доставка\n- [ ] Проверить TP:D1\n")
        c.cli("record", "tasks")
        c.integrate()
        c.publish()
        self.assertEqual(c.verified()["next"], "certify")
        c.write(api / "api-other.openapi.yaml", original.replace("/history", "/other"))
        self.assertEqual(c.cli("status")["checks"]["verify"], "na")
        c.write(api / "api-history.openapi.yaml", original.replace("/history", "/new"))
        self.assertEqual(c.cli("status")["checks"]["verify"], "stale")
        c.cli("gate", "certify", ok=False)
        c.write(api / "api-history.openapi.yaml", "openapi: 3.1.0\npaths: {}\n")
        token = c.cli("begin", "verify")["report_inputs"]["verify"]
        c.write_verification(token, "N/A", "Delivery evidence")
        self.assertIn("api-history/list", c.cli("record", "verify", "--verdict", "na", ok=False)["error"])

    def test_change_plan_is_required_without_any_stand_and_precedes_review_and_impl_plan(self):
        c = self.c
        c.staged("implementation")
        route = c.write_route()
        before = route.read_bytes()
        self.assertEqual(c.cli("coverage")["errors"], [])
        self.assertIn("Missing test-plan.md", " ".join(c.cli("coverage", "--test-plan", ok=False)["errors"]))
        self.assertIn("test-plan.md", c.cli("begin", "review", ok=False)["error"])
        c.cli("gate", "plan", ok=False)
        for event in ("design", "tasks", "test-plan"):
            c.cli("record", event, ok=False)
        c.write(self.doc, fixtures.PLAN)
        self.assertFalse(c.cli("coverage", "--test-plan")["errors"])
        registered = c.cli("record", "test-plan")
        self.assertEqual((registered["next"], registered["test_plan"]), ("review", {"D1": "блокер"}))
        self.assertEqual(route.read_bytes(), before)
        c.cli("gate", "plan", ok=False)
        c.cli("begin", "review")
        c.write_review()
        self.assertEqual(c.cli("record", "review")["next"], "approval")
        c.cli("gate", "plan", ok=False)
        c.cli("record", "approve", "--basis", "Owner confirmed checks")
        self.assertEqual(c.cli("gate", "plan")["next"], "design")
        c.write(c.change / "design.md", "# Design")
        c.cli("record", "design")
        c.write(c.change / "tasks.md", "## 1. Delivery\n- [ ] Check confirmation\n")
        self.assertIn("D1", c.cli("record", "tasks", ok=False)["error"])
        c.write(c.change / "tasks.md", "## 1. Delivery\n- [ ] Check confirmation TP:D1\n")
        self.assertEqual(c.cli("record", "tasks")["next"], "feature-pr")
        c.write(c.root / "qa/plan.yaml", "not a valid suite: [")
        self.assertEqual(c.cli("status")["next"], "feature-pr")
        c.write(self.doc, fixtures.PLAN.replace("подтверждение доставки", "подтверждение постановки в очередь"))
        stale = c.cli("status")
        self.assertEqual((stale["next"], stale["route_run"]["state"]), ("test-plan", "current"))
        for event in ("test_plan", "review", "approval", "design", "tasks"):
            self.assertEqual(stale["checks"][event], "stale")
        self.assertEqual(c.cli("record", "test-plan")["next"], "review")
        c.cli("record", "approve", "--basis", "previous consent", ok=False)
        c.cli("gate", "plan", ok=False)

    def test_neighbour_contract_used_only_for_regression_is_a_review_input(self):
        c = self.c
        c.staged()
        api = c.specs / "02-specifications/04-apis/external/api-history.md"
        machine = api.with_name("api-history.openapi.yaml")
        c.write(api, "---\ntype: api\nslug: api-history\nscope: external\n"
                "sidecar_format: openapi-3.1\nsidecar: api-history.openapi.yaml\n---\n# History\n")
        c.write(machine, "openapi: 3.1.0\npaths: {}\n")
        c.write_route()
        c.start_review("fn-send, api-history")
        c.write_review()
        c.cli("record", "review")
        c.cli("record", "approve", "--basis", "Owner confirmed regression scope")
        c.write(machine, "openapi: 3.1.0\npaths:\n  /history: {}\n")
        status = c.cli("status")
        self.assertEqual(status["route_run"]["state"], "current")
        self.assertEqual(status["next"], "test-plan")
        self.assertEqual(status["checks"]["approval"], "stale")

    def test_replaced_or_unresolvable_plan_cannot_receive_pass(self):
        c = self.c
        c.staged()
        c.write_route()
        c.start_review()
        c.write_review()
        c.write(self.doc, fixtures.plan_for("fn-send", "tc-acc-send#missing"))
        self.assertIn("Inputs changed", c.cli("record", "review", ok=False)["error"])
        self.assertTrue(c.cli("coverage", "--test-plan", ok=False)["errors"])
        c.cli("record", "test-plan")
        c.cli("begin", "review")
        c.write_review()
        self.assertIn("tc-acc-send#missing", c.cli("record", "review", ok=False)["error"])
        c.write_review("no")
        c.cli("record", "review", "--verdict", "fail")

    def test_sync_and_report_freeze_the_plan_even_for_documentation_only(self):
        c = self.c
        c.staged()
        c.planned()
        c.integrate()
        c.publish()
        original = self.doc.read_bytes()
        self.doc.write_bytes(original + b"\nChanged after sync")
        state = c.cli("status")
        self.assertEqual(state["next"], "inspect-sync")
        self.assertEqual(state["checks"]["sync"], "stale")
        self.assertEqual(state["checks"]["test_plan"], "stale")
        c.cli("record", "test-plan", ok=False)
        c.cli("gate", "verify", ok=False)
        self.doc.write_bytes(original)
        self.assertEqual(c.verified()["next"], "certify")
        self.assertFalse(any(c.specs.rglob("test-plan.md")))

    def test_unreviewed_publication_never_displays_coverage_during_sync_or_apply(self):
        c = self.c
        original = "- AC-01: Сообщение доставлено."
        c.staged("implementation", outcome=original)
        c.planned("implementation", basis="fn-send#AC-01")
        c.integrate()
        c.publish(result=original + "\n- AC-02: Дубликата нет.")
        c.run_red()
        c.cli("gate", "apply")
        pending = c.cli("status")
        self.assertEqual(pending["next"], "apply")
        self.assertIsNone(pending["coverage"])
        c.write(c.change / "tasks.md", "## 1. Plan\n- [x] Delivery TP:D1\n")
        c.implement()
        blocked = c.cli("status")
        self.assertIn("fn-send#AC-02", blocked["reason"])
        self.assertIsNone(blocked["coverage"])
        c.cli("gate", "certify", ok=False)

    def test_changed_norm_with_the_same_id_is_not_the_reviewed_revision(self):
        c = self.c
        c.staged(outcome="- AC-01: Срок 5 секунд.")
        c.planned(basis="fn-send#AC-01")
        c.integrate()
        c.publish(result="- AC-01: Срок 8 секунд.")
        blocked = c.cli("status")
        self.assertIsNone(blocked["coverage"])
        self.assertIn("normative revision differs", blocked["reason"])
        c.cli("gate", "certify", ok=False)

    def test_review_binds_the_revision_of_each_norm_in_the_plan(self):
        c = self.c
        c.staged()
        target = c.specs / "01-requirements/03-nfr/nfr-orders.md"
        source = "## Сроки\n1.1. NFR-PERF-01: Не дольше 5 секунд.\n"
        c.write(target, source)
        c.approved(basis="fn-send, nfr-orders#NFR-PERF-01")
        original = c.cli("status")
        self.assertEqual(original["coverage"], "покрытие есть")
        self.assertEqual(original["checks"]["approval"], "pass")
        c.write(target, source.replace("5 секунд", "8 секунд"))
        stale = c.cli("status")
        self.assertEqual(stale["checks"]["approval"], "stale")
        self.assertEqual(stale["checks"]["review"], "stale")
        self.assertIsNone(stale["coverage"])
        c.cli("gate", "plan", ok=False)

    def test_debt_remains_visible_without_plan_results_through_certification(self):
        c = self.c
        c.staged()
        c.planned()
        debt = ["D1: нет: разовая сверка"]
        check = c.cli("coverage", "--test-plan")
        self.assertEqual(check["coverage"], "покрытие есть")
        self.assertEqual(check["warnings"], debt)
        self.assertEqual(c.cli("status")["test_plan_debt"], debt)
        c.integrate()
        c.publish()
        pending = c.verified()
        self.assertEqual(pending["next"], "certify")
        self.assertNotIn("observation_facts", pending)
        report = (c.change / "implementation-verification.md").read_text(encoding="utf-8")
        self.assertNotIn("Результаты тест-плана", report)
        self.assertNotIn("Факты наблюдений", report)
        c.certified()
        done = c.cli("status")
        self.assertEqual(done["next"], "release-complete")
        self.assertEqual(done["test_plan_debt"], debt)
        self.assertEqual(done["coverage"], "покрытие есть")
        self.assertIn("выполнение не отслеживается", done["coverage_note"])

    def test_41_draft_stays_on_route_three_without_a_journal(self):
        c = self.c
        c.staged()
        metadata = c.change / ".openspec.yaml"
        meta = flow.yaml.safe_load(metadata.read_text(encoding="utf-8"))
        self.assertEqual(meta.pop("mspx_review_format"), flow.PLAN_FORMAT)
        c.write(metadata, flow.yaml.safe_dump(meta))
        self.assertFalse((c.change / ".mspx-state.json").exists())
        self.assertEqual(c.cli("status")["next"], "review")
        c.write_route()
        c.cli("begin", "review")
        c.write_review()
        self.assertEqual(c.cli("record", "review")["next"], "approval")
        self.assertEqual(c.cli("record", "approve", "--basis", "Owner")["next"], "tasks")
        c.write(c.change / "tasks.md", "## 1. Plan\n- [ ] Delivery\n")
        c.cli("record", "tasks")
        c.integrate()
        c.publish()
        c.verified()
        self.assertEqual(c.certified()["next"], "release-complete")
        self.assertFalse((c.change / "test-plan.md").exists())
        self.assertIsNone(c.cli("status")["coverage"])

    def test_old_fully_planned_package_can_finish_without_test_plan(self):
        c = self.c
        c.staged()
        c.legacy_planned(review_format=3)
        state = c.cli("status")
        self.assertEqual((state["next"], state["checks"]["test_plan"]), ("feature-pr", "legacy"))
        c.cli("gate", "plan")
        c.integrate()
        c.publish()
        ticket = c.cli("begin", "verify")["report_inputs"]["verify"]
        c.write(c.change / "implementation-verification.md",
                f'---\nchecked_input: "{ticket}"\n---\nVERDICT: N/A\nEVIDENCE: Docs only.\n')
        self.assertEqual(c.cli("record", "verify", "--verdict", "na")["next"], "certify")
        self.assertEqual(c.certified()["next"], "release-complete")
