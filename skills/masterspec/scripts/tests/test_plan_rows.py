"""The 4.2 coverage certificate checks plan links against the projected files."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import change_test_plan as plan
sys.path.pop(0)


OWNER = "nfr-orders"
KEY = OWNER + "#NFR-PERF-01"
OTHER = OWNER + "#NFR-LOG-02"
NFR = OWNER + ".md"
TEXT = "## Область применения\nЗаказы\n## Срок\n1.1. NFR-PERF-01: Не дольше 5 секунд.\n"
BEFORE = {NFR: TEXT.encode()}
AFTER = {NFR: TEXT.replace("5 секунд", "8 секунд").encode()}
TC = "02-specifications/08-test-cases/tc-int-orders.md"
STEP = "tc-int-orders#reject"
CASE = """---
status: draft
---
## Шаги выполнения
1. **Действие:** Запросить заказы. <!-- step:reject -->
   **Тестовые данные:** 101
   **Ожидаемый результат:** 403
"""
NO_CASE = "нет: разовая сверка"
PLAN = """## Условия и данные
В списке 150 заказов.

## Проверки

| ID | Основание | Тест-кейс | Условия и действие | Ожидаемый результат | Обязательность |
|---|---|---|---|---|---|
{}
## Восстановление
Только чтение.
"""


def row(basis=KEY, case=NO_CASE, *, name="D1", level="Блокер", action="Запросить", expected="403"):
    return f"| {name} | {basis} | {case} | {action} | {expected} | {level} |"


def checks(*entries):
    return plan.parse(PLAN.format("\n".join(entries)))


class PlanRowsTest(unittest.TestCase):
    def test_hierarchical_number_requires_the_norm_itself(self):
        errors = plan.reference_errors(checks(row(OWNER)), "", BEFORE, AFTER, "")
        self.assertIn(KEY, " ".join(errors))
        self.assertFalse(plan.reference_errors(checks(row()), "", BEFORE, AFTER, ""))

    def test_scope_edit_requires_every_norm_in_the_document(self):
        text = TEXT + "## Журнал\nNFR-LOG-02: Записать время.\n"
        before = {NFR: text.encode()}
        after = {NFR: text.replace("Заказы", "Все заказы").encode()}
        for omitted, included in ((KEY, OTHER), (OTHER, KEY)):
            with self.subTest(omitted=omitted):
                errors = plan.reference_errors(checks(row(f"{OWNER}, {included}")), "", before, after, "")
                self.assertIn(omitted, " ".join(errors))
        self.assertFalse(plan.reference_errors(checks(row(f"{KEY}, {OTHER}")), "", before, after, ""))

    def test_reference_in_a_subsection_or_common_text_cannot_narrow_coverage(self):
        norms = "### NFR-PERF-01 Время ответа\nОтвет быстрее порога.\n"
        log = "### NFR-LOG-02 Журнал\nЗаписать время.\n"
        for path, text, old, new, first, second in (
            (NFR, norms + "#### Измерение\nПорог 5 секунд, вход пишем по NFR-LOG-02.\n" + log +
             "### NFR-UNRELATED Устойчивость\nТри повтора.\n", "5 секунд", "8 секунд", KEY, OTHER),
            (NFR, "## Область применения\nВсе, кроме NFR-LOG-02.\n" + norms + log,
             "Все", "Только заказы", KEY, OTHER),
            ("scn-list.md", "## Основной поток\n1. Ждать 5 секунд, иначе В1.\n"
             "## Ветвления\nВ1. Повторить.\nВ2. Вернуть ошибку.\n",
             "5 секунд", "8 секунд", "scn-list#branch-1", "scn-list#branch-2"),
        ):
            before = {path: text.encode()}
            after = {path: text.replace(old, new).encode()}
            for omitted, included in ((first, second), (second, first)):
                with self.subTest(path=path, old=old, omitted=omitted):
                    errors = plan.reference_errors(checks(row(included)), "", before, after, "")
                    self.assertIn(f"missing check for {omitted}", " ".join(errors))
            self.assertFalse(plan.reference_errors(checks(row(f"{first}, {second}")), "", before, after, ""))

    def test_number_of_a_sibling_heading_cannot_be_a_plan_basis(self):
        for slug, title, sibling, prefix, number in (
            ("alg-page", "Правила", "4. Ошибки", "rule", 4),
            ("scn-page", "Ветвления", "5. Постусловия", "branch", 5),
        ):
            text = f"## 3. {title}\n1. Запросить.\n2. Ответить.\n## {sibling}\nHTTP 400\n"
            before = {slug + ".md": text.encode()}
            after = {slug + ".md": text.replace("400", "403").encode()}
            one, two, fake = (f"{slug}#{prefix}-{i}" for i in (1, 2, number))
            with self.subTest(slug=slug):
                errors = plan.reference_errors(checks(row(fake)), "", before, after, "")
                self.assertIn(f"unresolved clause: {fake}", " ".join(errors))
                for key in (one, two):
                    self.assertIn(f"missing check for {key}", " ".join(errors))
                self.assertFalse(plan.reference_errors(checks(row(f"{one}, {two}")), "", before, after, ""))

    def test_observation_alone_cannot_cover_a_norm(self):
        for level in ("Блокер", "Важное", "Наблюдение"):
            with self.subTest(level=level):
                table = checks(row(OWNER), row(name="Q1", level=level))
                errors = plan.reference_errors(table, "", BEFORE, AFTER, "")
                if level == "Наблюдение":
                    self.assertIn(KEY, " ".join(errors))
                else:
                    self.assertFalse(errors)

    def test_each_step_must_exist_and_remain_active(self):
        live = {**AFTER, TC: CASE.encode()}
        self.assertFalse(plan.reference_errors(checks(row(case=STEP)), "", BEFORE, live, ""))
        missing = "tc-int-orders#net-takogo"
        errors = plan.reference_errors(checks(row(case=f"{STEP}, {missing}")), "", BEFORE, live, "")
        self.assertIn(missing, " ".join(errors))
        retired = {**AFTER, TC: CASE.replace("draft", "deprecated").encode()}
        errors = plan.reference_errors(checks(row(case=STEP)), "", BEFORE, retired, "")
        self.assertIn("retired", " ".join(errors))

    def test_missing_case_requires_a_reason_and_exposes_the_debt(self):
        for case in ("", "нет", "нет:  ", "нет: —"):
            with self.subTest(case=case), self.assertRaisesRegex(ValueError, "Тест-кейс"):
                checks(row(case=case))
        table = checks(row(case="нет: причина"))
        warnings = []
        self.assertFalse(plan.reference_errors(table, "", BEFORE, AFTER, "", warnings=warnings))
        self.assertEqual(plan.debt(table), ["D1: нет: причина"])
        self.assertEqual(warnings, plan.debt(table))

    def test_untouched_case_warns_by_file_even_with_no_route_mapping(self):
        before = {**BEFORE, TC: CASE.encode()}
        table = checks(row(case=STEP))
        for case in (CASE, CASE + "\n"):
            with self.subTest(case=case):
                warnings = []
                after = {**AFTER, TC: case.encode()}
                self.assertFalse(plan.reference_errors(table, "", before, after, "", warnings=warnings))
                self.assertEqual(len(warnings), int(case == CASE), warnings)
                if warnings:
                    self.assertIn(TC, warnings[0])
                    self.assertIn(KEY, warnings[0])

    def test_unlisted_neighbour_is_advisory_for_a_plan(self):
        consumer = {TC: (CASE + f"\n-> {KEY}\n").encode()}
        warnings = []
        errors = plan.reference_errors(checks(row()), "", BEFORE | consumer, AFTER | consumer, "", warnings=warnings)
        self.assertFalse(errors)
        self.assertIn("Scope-fence", " ".join(warnings))

    def test_only_empty_action_or_outcome_blocks(self):
        for value in ("350", "Кнопка «…».", '{"status":"OPEN"}', "09:00 – 18:00", "99,5% записей",
                      "N/A — не проверяли", "TODO", "https://example.test/"):
            with self.subTest(value=value):
                table = checks(row(action=value, expected=value))
                self.assertFalse(plan.reference_errors(table, "", BEFORE, AFTER, ""))
        for field in ("action", "expected"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "D1"):
                checks(row(**{field: "  "}))

    def test_step_addresses_belong_only_in_the_case_column(self):
        table = checks(row(case=f"{STEP}, tc-acc-orders#limit"))
        self.assertEqual(table["D1"].basis, (KEY,))
        self.assertEqual(table["D1"].steps, (STEP, "tc-acc-orders#limit"))
        for entry in (row(f"{KEY}, {STEP}"), row(case=KEY), row(case=f"{STEP},")):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                checks(entry)

    def test_each_named_criterion_requires_a_mandatory_row(self):
        change = "## 8. Приёмка\n- [ ] A1. Принято.\n- [ ] **A2.** Доставлено.\n"
        table = checks(row("A1, §8"), row("A2", name="Q2", level="Наблюдение"))
        self.assertIn("§8 A2", " ".join(plan.reference_errors(table, change, {}, {}, "")))
        self.assertFalse(plan.reference_errors(checks(row("A1, A2")), change, {}, {}, ""))
        change = "## 8. Приёмка\n- [ ] Доставлено.\n"
        self.assertTrue(plan.reference_errors(checks(row("§8", level="Наблюдение")), change, {}, {}, ""))
        self.assertFalse(plan.reference_errors(checks(row("§8")), change, {}, {}, ""))

    def test_document_without_ids_is_its_own_required_basis(self):
        before = {NFR: b"## Scope\nOne"}
        after = {NFR: b"## Scope\nTwo"}
        errors = plan.reference_errors(checks(row("A1")), "## 8\nA1. OK", before, after, "")
        self.assertIn(OWNER, " ".join(errors))
        self.assertFalse(plan.reference_errors(checks(row(OWNER)), "", before, after, ""))

    def test_editorial_waives_only_modified_keys_with_reasons(self):
        text = TEXT + "NFR-LOG-02: Записать времмя.\n"
        before = {NFR: text.encode()}
        after = {NFR: text.replace("времмя", "время").encode()}
        table = checks(row(OWNER))
        route = f"## Покрытие норм\n| {KEY} | editorial | Без изменений. |\n| {OTHER} | editorial | Опечатка. |\n"
        self.assertFalse(plan.reference_errors(table, "", before, after, route))
        for invalid in ("", route.replace("Опечатка.", ""), route.replace("Опечатка.", "—")):
            with self.subTest(route=invalid):
                self.assertIn(OTHER, " ".join(plan.reference_errors(table, "", before, after, invalid)))
        self.assertTrue(plan.reference_errors(table, "", {}, after, route))

    def test_removed_requires_retirement_in_this_packages_publication(self):
        text = TEXT + "## Журнал\nNFR-LOG-02: Записать время.\n"
        before = {NFR: text.encode()}
        published = {NFR: text.replace(TEXT[TEXT.index("## Срок"):], "").encode()}
        route = f"## Покрытие норм\n| {KEY} | removed | Лимит снят. |\n"
        for basis in (KEY, OTHER):
            with self.subTest(basis=basis):
                table = checks(row(basis))
                self.assertFalse(plan.reference_errors(table, "", before, before, route, published=published))
                errors = plan.reference_errors(table, "", before, published, route, published=before)
                self.assertIn("removed", " ".join(errors))

    def test_fault_binding_requires_the_same_norm_step_and_fault(self):
        fault = "tc-flt-orders/FLT-001"
        route = f"## Покрытие норм\n| {KEY} | {STEP} | Отказ. | {fault} |\n"
        matrix = ("## Матрица отказов\n| FLT-001 | шаг 1 | timeout | — | 403 |"
                  " -> alg-orders | feasible | -> tc-int-orders |\n")
        before = {**BEFORE, "alg-orders.md": b"# Orders"}
        after = {**AFTER, TC: (CASE.rstrip() + f" -> {fault}\n").encode(),
                 TC.replace("tc-int-", "tc-flt-"): matrix.encode(), "alg-orders.md": b"# Orders"}
        table = checks(row(f"{KEY}, {fault}", STEP))
        self.assertFalse(plan.reference_errors(table, "", before, after, route))
        self.assertIn(fault, " ".join(plan.reference_errors(table, "", before, after, "")))
        split = checks(row(KEY, STEP), row(fault, STEP, name="D2"))
        self.assertTrue(plan.route_errors(split, route))
        self.assertTrue(plan.reference_errors(split, "", before, after, route))
