"""Portable change plans, independent of any deployment or suite catalog."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import unittest


spec = spec_from_file_location("test_plan_fixture", Path(__file__).with_name("test_workflow_v4.py"))
fixtures = module_from_spec(spec)
spec.loader.exec_module(fixtures)
flow = fixtures.flow
plan = flow.change_test_plan
SAMPLE = Path(__file__).resolve().parents[3] / "test-plan/examples/pagination.md"
ROW = "| D1 | fn-send | Передать сообщение | Получено подтверждение доставки | Блокер |"
MORE = (ROW + "\n| R1 | fn-send | Повторно запросить статус | Статус доставленного сохранён | важное |\n"
        "| Q1 | fn-send | Измерить задержку | Записать время до подтверждения | наблюдение |")
REPORT = (fixtures.RESULTS + "| R1 | FAIL | Статус сброшен, дефект ABC-4 |\n"
          "| Q1 | OBSERVED | Задержка 42 мс |\n")


class PlanDocumentTests(unittest.TestCase):
    def test_multiple_groups_and_levels_in_installed_example(self):
        checks = plan.parse(SAMPLE.read_text(encoding="utf-8"))
        self.assertEqual({checks[k].level for k in ("K1", "K4", "R1")}, set(plan.LEVELS))
        self.assertIn("tc-int-orders#reject", checks["E2"].basis)
        self.assertTrue(set(checks["B1"].basis).issubset(checks["K1"].basis))
        docs = plan.parse(SAMPLE.with_name("spec-only.md").read_text(encoding="utf-8"))
        self.assertFalse(plan.reference_errors(docs, "## 8. Критерии\nОдно определение термина.", {},
                                               {"00-glossary.md": b"# Glossary"}, ""))

    def test_rejects_empty_sections_duplicates_invisible_rows_and_unresolved_placeholders(self):
        for before, after in (
            (ROW, ""), (ROW, ROW + "\n" + ROW), (ROW, "<!-- " + ROW + " -->"),
            (ROW, "```text\n" + ROW + "\n```"), ("Блокер", "наблюдение"), ("Блокер", "критический"),
            ("fn-send", "tc-int-send#"), ("fn-send", "—"), ("Передать сообщение", "TODO"),
            ("Получено подтверждение доставки", "корректно"), ("Снять отметку о проверке.", "—"),
            ("Сообщение принято к отправке.", "<данные>"), ("| D1 |", "| D1 | extra |"),
            ("| ID |", "| Name |"), ("## Проверки", "## Готовность"),
        ):
            with self.subTest(after=after), self.assertRaises(ValueError):
                plan.parse(fixtures.PLAN.replace(before, after))

    def test_rejects_environment_bindings_even_outside_table(self):
        for value in ("ИФТ", "НТ", "АТ", "DEV", "стенд: demo", "environment: example", "namespace: project",
                      "qa/plan.yaml", "ConfigMap", "перезапустить поды", "```sh\nkubectl apply\n```",
                      "https://example.invalid/list"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "execution binding"):
                plan.parse(fixtures.PLAN + "\n" + value)
        plan.parse(fixtures.PLAN + "\nPOST /list. Заголовок page_size=1. Ключ defaultPageSize=50.")

    def test_link_must_cover_same_outcome_and_fault_in_one_non_observation(self):
        key, step, fault = "alg-page#rule-7", "tc-int-list#limit", "tc-flt-list/FLT-001"
        basis = ", ".join([key, step, fault])
        route = f"## Покрытие норм\n| {key} | {step} | Проверить отказ | {fault} |\n"
        text = fixtures.PLAN.replace(ROW, MORE)
        for wrong in (text.replace("fn-send", basis, 1).replace("Блокер", "наблюдение"),
                      text.replace("fn-send", f"{key}, {step}"),
                      text.replace("fn-send", key, 1).replace("fn-send", f"{step}, {fault}")):
            self.assertTrue(plan.route_errors(plan.parse(wrong), route))
        self.assertFalse(plan.route_errors(plan.parse(text.replace("fn-send", basis, 1)), route))
        for exemption in ("removed", "editorial"):
            self.assertFalse(plan.route_errors(plan.parse(text.replace("fn-send", key, 1)),
                             f"## Покрытие норм\n| {key} | {exemption} | По решению владельца |\n"))

    def test_resolves_projected_clauses_steps_faults_and_change_criteria(self):
        key = "alg-page#rule-7"
        refs = "§8, A1, " + key + ", tc-int-list#limit, tc-flt-list/FLT-001"
        checks = plan.parse(fixtures.PLAN.replace("fn-send", refs))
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
        self.assertFalse(plan.reference_errors(checks, change, {}, after, ""))
        for name in after:
            with self.subTest(name=name):
                self.assertTrue(plan.reference_errors(checks, change, {}, {**after, name: b"# Deleted"}, ""))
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

    def test_task_and_evidence_links_reject_missing_duplicate_or_hidden_checks(self):
        checks = plan.parse(fixtures.PLAN.replace(ROW, MORE))
        tasks = "## 1. Задачи\n- [x] Сверить TP:D1\n  Проверяется TP:R1, TP:Q1\n"
        plan.check_tasks(tasks, checks)
        for extra in ("", "TP:Z1", "<!-- TP:R1 -->", "\n## Лог изменений\nTP:R1"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                plan.check_tasks(tasks.replace("TP:R1", "") + extra, checks)
        plan.check_results(REPORT, checks)
        for old, new in (("PASS", "FAIL"), ("OBSERVED", "PASS"), ("R1", "D1"), ("R1", "X1"),
                         ("Задержка 42 мс", "TBD"), ("## Результаты тест-плана", "## Пример")):
            with self.subTest(new=new), self.assertRaises(ValueError):
                plan.check_results(REPORT.replace(old, new), checks)


class PlanWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.c = fixtures.WorkflowTest()
        self.addCleanup(self.c.doCleanups)
        self.c.setUp()
        self.doc = self.c.change / "test-plan.md"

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
        c.write(self.doc, fixtures.PLAN + "Стенд: ИФТ\n")
        self.assertIn("execution binding", c.cli("record", "test-plan", ok=False)["error"])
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
        c.write(self.doc, fixtures.PLAN.replace("fn-send", "tc-acc-send#missing"))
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
        ticket = c.cli("begin", "verify")["report_inputs"]["verify"]
        report = c.change / "implementation-verification.md"
        for verdict, label in (("pass", "PASS"), ("na", "N/A")):
            c.write(report, f'---\nchecked_input: "{ticket}"\n---\nVERDICT: {label}\nEVIDENCE: Docs checked.\n')
            self.assertIn("D1", c.cli("record", "verify", "--verdict", verdict, ok=False)["error"])
        self.assertEqual(c.verified()["next"], "certify")
        self.assertFalse(any(c.specs.rglob("test-plan.md")))

    def test_old_fully_planned_package_can_finish_but_new_planning_requires_test_plan(self):
        c = self.c
        c.staged()
        c.planned()
        self.doc.unlink()
        engine = flow.Workflow(c.root, c.change.name)
        engine.load()
        old = engine.state
        old.pop("test-plan")
        old["review_format"] = 3
        engine.inputs()
        rr = flow.key(engine.review_input, engine.report_hash("review"))
        old["approve"]["inputs"] = old["review"]["inputs"] = rr
        old["tasks"]["inputs"] = flow.key(rr, engine.plan_roots(), None, engine.tasks_hash)
        flow.write_json(engine.state_file, old)
        state = c.cli("status")
        self.assertEqual((state["next"], state["checks"]["test_plan"]), ("feature-pr", "legacy"))
        c.cli("gate", "plan", ok=False)
        c.cli("begin", "review", ok=False)
        c.integrate()
        c.publish()
        ticket = c.cli("begin", "verify")["report_inputs"]["verify"]
        c.write(c.change / "implementation-verification.md",
                f'---\nchecked_input: "{ticket}"\n---\nVERDICT: N/A\nEVIDENCE: Docs only.\n')
        self.assertEqual(c.cli("record", "verify", "--verdict", "na")["next"], "certify")
        self.assertEqual(c.certified()["next"], "release-complete")
