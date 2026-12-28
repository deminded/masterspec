"""Clause-level delta checks independent of code and workflow metadata."""
from pathlib import Path
import sys
from textwrap import indent
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from norm_coverage import (SourceIndex, check_coverage, check_step, clause_changes, clauses, coverage_keys,
                           resolvable_evidence, step_faults)
sys.path.pop(0)


ALG = "02-specifications/03-algorithms/alg-request-validation.md"
TC = "02-specifications/08-test-cases/tc-int-request-validation.md"
CATALOG = "02-specifications/08-test-cases/tc-flt-validation.md"
KEY = "alg-request-validation#rule-7"
LINK = "tc-int-request-validation#invalid-page"
FAULT = "tc-flt-validation/FLT-003"
ROUTE = f"""## Покрытие норм
| Пункт | Шаг | Вход и ожидаемый результат или обоснование | Отказ |
|---|---|---|---|
| {KEY} | {LINK} | page_size=150 → 403 | {FAULT} |
"""
CASE = f"""## Проверяет
-> alg-request-validation
-> {FAULT}

## Шаги выполнения
1. **Действие:** Передайте ошибочное тело запроса.
   **Тестовые данные:** отсутствует клиент
   **Ожидаемый результат:** Отказ 403.
"""
STEP = f"""2. **Действие:** Передайте заголовок списка. <!-- step:invalid-page -->
   **Тестовые данные:** page_size=150
   **Ожидаемый результат:**
   - Обработчик вернул 403. -> {FAULT}
"""
BASE = {
    ALG: "## Правила\n7. Размер страницы не меньше 1.\n9. Вернуть результат.\n".encode(),
    TC: CASE.encode(),
    CATALOG: ("## Матрица отказов\n| FLT-003 | шаг 3 | business-reject | — | отказ 403 "
              "| -> alg-request-validation | feasible | -> tc-int-request-validation |\n").encode(),
}
AFTER = {**BASE, ALG: BASE[ALG].replace(b"1.", "1\n   и не больше 100.".encode())}


class LegacyCoverageTests(unittest.TestCase):
    def test_header_ordinal_and_separate_empty_assertions_carry_debt_but_cannot_cover(self):
        start = CASE + STEP.partition("   **Ожидаемый результат:**")[0] + "   **Ожидаемый результат:**"
        real = f"Отказ 403. -> {FAULT}"
        for result in (
            f"\n\n   | Итог | Срок -> {KEY} |\n   |---|---|\n   | {real} | |",
            f"\n\n   <table><caption>Срок -> {KEY}</caption><tr><td>{real}</td></tr></table>",
            f"\n\n   <table><tr><th>Срок -> {KEY}</th><td>{real}</td></tr></table>",
            f"\n\n   | № | Итог | Основание |\n   |---|---|---|\n   | 1 | | -> {KEY} -> {FAULT} |",
            f"\n\n   <table><tr><th>№</th><th>Итог</th></tr><tr><td>1</td><td> -> {KEY} -> {FAULT}</td></tr></table>",
            *(f" {real}{gap}{pending} -> {KEY}" for gap in ("\n   - ", "<br>", "\n\n   ")
              for pending in ("", "...", "…")),
            f" {real}\n   … -> {KEY}",
        ):
            with self.subTest(result=result):
                unassigned = set()
                self.assertEqual(resolvable_evidence(start + result, unassigned=unassigned), {})
                self.assertEqual(unassigned, {KEY, FAULT})
                self.assertIn("observable result", " ".join(check_step({TC: (start + result).encode()}, LINK)))
        for head, value in (("Число записей", "1"), ("Код", "403"), ("Срок", "30 минут"),
                            ("Время ответа, мс", "350"), ("Ожидаемый результат", "Будет 42 записи.")):
            body = start + f"\n\n   | № | {head} | Основание |\n   |---|---|---|\n   | 1 | {value} | -> {KEY} |"
            self.assertEqual(resolvable_evidence(body), {"invalid-page": [KEY]})

    def test_independent_cell_with_its_own_reference_needs_its_own_result(self):
        start = CASE + STEP.partition("   **Ожидаемый результат:**")[0] + "   **Ожидаемый результат:**"
        real = f"Отказ 403. -> {FAULT}"
        for value in ("", "Успешно", "PASS", "ПРОЙДЕНО", "30 минут"):
            for heading in ("Срок", "Результат", "Основание"):
                linked = f"{value} -> {KEY}"
                for table in (f"| Итог | {heading} |\n   |---|---|\n   | {real} | {linked} |",
                              f"<table><tr><th>{heading}</th><th>Итог</th></tr>"
                              f"<tr><td>{linked}</td><td>{real}</td></tr></table>"):
                    with self.subTest(table=table):
                        pending = set()
                        valid = heading == "Основание" or value == "30 минут"
                        links = resolvable_evidence(start + "\n\n   " + table, unassigned=pending)
                        self.assertEqual(links, {"invalid-page": sorted([KEY, FAULT])} if valid else {})
                        self.assertEqual(pending, set() if valid else {KEY, FAULT})

    def test_result_column_and_measurement_cannot_be_replaced_by_metadata(self):
        start = CASE + STEP.partition("   **Ожидаемый результат:**")[0] + "   **Ожидаемый результат:**"
        for label, value in (("ID", "T1"), ("Действие", "Запросите расчёт."), ("Показатель", "Срок обработки"),
                             ("Мой столбец", "Тест 1"), ("Примечание", "См. протокол.")):
            for outcome, valid in (("", False), ("PASS", False), ("30 минут", True)):
                md = (f"| {label} | Ожидаемый результат | Основание |\n   |---|---|---|\n"
                      f"   | {value} | {outcome} | -> {KEY} |")
                html = (f"<table><tr><th>{label}</th><th>Ожидаемый результат</th><th>Основание</th></tr>"
                        f"<tr><td>{value}</td><td>{outcome}</td><td> -> {KEY}</td></tr></table>")
                for table in (md, html):
                    with self.subTest(table=table):
                        leftover = set()
                        got = resolvable_evidence(start + "\n\n   " + table, unassigned=leftover)
                        self.assertEqual((got, leftover), ({"invalid-page": [KEY]}, set()) if valid else ({}, {KEY}))

    def test_formatted_definition_prefix_keeps_the_key_and_the_exact_body(self):
        for slug, label, key in (
            ("nfr-window", "## Сроки\n- **`NFR-PERF-01`:**", "NFR-PERF-01"),
            ("rules-window", "### __`R-01`:__", "R-01"),
            ("fn-list", "## Критерии приёмки\n- **`AC-06`:**", "AC-06"),
            ("alg-page", "## Правила\n**`9`.**", "rule-9"),
            ("scn-page", "## Ветвления\n**`3`.**", "branch-3"),
        ):
            with self.subTest(slug=slug):
                path, address = slug + ".md", slug + "#" + key
                condition = "`client__id` должен появиться за 5 секунд."
                old = {path: (label + " " + condition).encode()}
                after = {path: old[path].replace(b" 5 ", b" 8 ")}
                self.assertEqual(clauses(slug, old[path]), {address: condition})
                self.assertEqual(coverage_keys(old, after), [address])
                self.assertIn(address, " ".join(check_coverage(old, after, "")))

    def test_ambiguous_label_is_never_an_empty_delta(self):
        for marker in ("<b>NFR-PERF-01</b>", "[NFR-PERF-01](doc.md)", "**NFR-PERF-01", "~~NFR-PERF-01~~"):
            body = ("## Сроки\n\n- " + marker + ": 5 секунд.").encode()
            with self.subTest(marker=marker), self.assertRaisesRegex(ValueError, "nfr-window.md.*line 3"):
                coverage_keys({"nfr-window.md": body}, {"nfr-window.md": body.replace(b"5", b"8")}, legacy=True)

    def test_adjacent_value_and_formatted_number_keep_the_literal_norm(self):
        for slug, title, key in (("nfr-test", "Срок", "NFR-C"), ("rules-test", "Правила", "R-01"),
                                 ("fn-test", "Критерии приёмки", "AC-01")):
            path, address = slug + ".md", slug + "#" + key
            for label in ("**1.** " + key, "`1.` **" + key + "**", "- `" + key + "`", "- **" + key + "**"):
                with self.subTest(label=label):
                    raw = f"## {title}\n{label}:-5,01 `client__id`.\n".encode()
                    fixed = f"## {title}\n- {key}: -5,01 `client__id`.\n".encode()
                    self.assertEqual(clauses(slug, raw), {address: "-5,01 `client__id`."})
                    self.assertEqual(coverage_keys({path: raw}, {path: fixed}, legacy=True), [])
                    self.assertEqual(coverage_keys({path: raw}, {path: raw.replace(b"-5", b"5")}), [address])
            for label in ("~~1.~~ ", "<b>1.</b> ", "**1.**"):
                with self.subTest(label=label), self.assertRaisesRegex(ValueError, "line 2"):
                    clauses(slug, f"## {title}\n{label}{key}: 5".encode())

    def test_only_soft_wraps_within_one_paragraph_can_connect_a_reference(self):
        start = CASE + STEP.split("   **Ожидаемый результат:**")[0] + "   **Ожидаемый результат:** Отказ 403."
        for text in (" ->\n   ", " →\u00a0", " ->\n   \u00a0", " ->\t", " →\u2009", " ->\u3000"):
            with self.subTest(text=text):
                self.assertEqual(resolvable_evidence(start + text + FAULT), {"invalid-page": [FAULT]})
        for text in (" ->  \n   ", " ->\\\n   ", " -><br>", " ->\n\n   ", " ->\n   - ",
                     " ->\n   > ", "\n\n   | Итог | Код |\n   |---|---|\n   | Запись -> | "):
            with self.subTest(text=text):
                self.assertNotIn(FAULT, resolvable_evidence(start + text + FAULT).get("invalid-page", []))

    def test_pending_results_are_open_even_after_an_observation_and_its_link(self):
        start = CASE + STEP.split("   **Ожидаемый результат:**")[0] + "   **Ожидаемый результат:**"
        for marker in ("DEFERRED", "TODO: проверить срок", "`TBD`", "**OPEN**", "[TODO](work.md)"):
            for wrap in (" ", "\n   ", "\n   - ", "<br>"):
                with self.subTest(marker=marker, wrap=wrap):
                    body = start + f" Получен отказ. -> {KEY}{wrap}{marker} -> {FAULT}"
                    self.assertEqual(resolvable_evidence(body), {})
                    self.assertTrue(check_step({**AFTER, TC: body.encode()}, LINK))
        for result in (f"<div>Обработка завершена\n   успешно. ->\n   {FAULT}</div>",
                       f"<div>Отказ. →&thinsp;{FAULT}</div>"):
            self.assertEqual(resolvable_evidence(start + "\n\n   " + result), {"invalid-page": [FAULT]})
        for boundary in ("<br>", "</p><p>", "</td><td>", "</div><div>"):
            self.assertNotIn(FAULT, resolvable_evidence(
                start + f"\n\n   <div>Отказ. ->{boundary}{FAULT}</div>").get("invalid-page", []))

    def test_caption_and_neighbouring_rows_cannot_supply_a_table_outcome(self):
        start = (CASE + STEP.split("   **Ожидаемый результат:**")[0] +
                 "   **Ожидаемый результат:**\n\n   **Таблица 1. Сверка**\n\n   ")
        for table in ("| Число | Статус | Основание |\n   |---|---|---|\n"
                      "   | 43 | Получено | |\n   | COUNT | STATUS | -> " + FAULT + " |",
                      "<table><tr><th>Число</th><th>Статус</th><th>Основание</th></tr>"
                      "<tr><td>43</td><td>Готово</td><td></td></tr>"
                      "<tr><td>COUNT</td><td>STATUS</td><td> -> " + FAULT + "</td></tr></table>"):
            for count, status, ok in (("43 000", "Успешно", True), ("43 000", "", True),
                                      ("", "", False), ("", "Успешно", False), ("43 000", "TODO", False)):
                with self.subTest(table=table, count=count, status=status):
                    body = start + table.replace("COUNT", count).replace("STATUS", status)
                    self.assertEqual(resolvable_evidence(body), {"invalid-page": [FAULT]} if ok else {})

    def test_headers_addresses_and_series_of_placeholders_are_not_observations(self):
        start = CASE + STEP.split("   **Ожидаемый результат:**")[0] + "   **Ожидаемый результат:**"

        def table(first, second):
            return f"\n\n   | Итог | Код | Основание |\n   |---|---|---|\n   | {first} | {second} | -> {FAULT} |"

        def html(outcome):
            return ("\n\n   <table><tr><th>Итог</th><th>Основание</th></tr>"
                    f"<tr><td>{outcome}</td><td> -> {FAULT}</td></tr></table>")

        for extra in (table("успешно", "корректно"), table("", ""), html(""), html("корректно"),
                      html("").replace("<tr>", "<caption>Итог</caption><tr>", 1),
                      html("").replace("<tr><th>Итог</th><th>Основание</th></tr>",
                                       "<thead><tr><td>Итог</td><td>Основание</td></tr></thead>"),
                      f" успешно, TODO. -> {FAULT}",
                      f" успешно, корректно. -> {FAULT}", f" Успешно и\n   корректно. -> {FAULT}",
                      f" успешно. Корректно. -> {FAULT}", f" Успешно, как ожидалось. -> {FAULT}"):
            with self.subTest(extra=extra):
                self.assertEqual(resolvable_evidence(start + extra + "\n"), {})
        for extra in (table("Запрос отклонён", "403"), html("Отказ 403"),
                      f" Запрос отклонён, запись сохранена\n   успешно. -> {FAULT}"):
            with self.subTest(extra=extra):
                self.assertEqual(resolvable_evidence(start + extra + "\n"), {"invalid-page": [FAULT]})

    def test_legacy_result_keeps_visible_table_html_and_numbered_items(self):
        body = CASE + STEP.split("   **Ожидаемый результат:**")[0] + "   **Ожидаемый результат:** Отказ 403."
        for extra in (
            f"\n\n   | Код | Основание |\n   |---|---|\n   | 403 | -> {FAULT} |",
            f"\n\n   <div>Код 403. -> {FAULT} </div>",
            f"\n   1. Код 403. -> {FAULT}",
            f" <input hidden> -> {FAULT}", f" <img hidden src='a'> -> {FAULT}",
            f" <a href='detail.html'>Архив</a> -> {FAULT}",
        ):
            with self.subTest(extra=extra):
                text = body + extra + "\n"
                self.assertEqual(resolvable_evidence(text), {"invalid-page": [FAULT]})
                self.assertEqual(check_coverage(BASE, {**AFTER, TC: text.encode()}, ROUTE), [])

    def test_html_visibility_crosses_paragraphs_and_references_cannot_cross_items(self):
        start = CASE + STEP.split("   **Ожидаемый результат:**")[0] + "   **Ожидаемый результат:**"
        result = f"Отказ 403. -> {FAULT}"
        for extra in (
            f"\n\n   <div hidden>\n\n   {result}\n\n   </div>",
            f"\n\n   <div><pre><code>\n\n   {result}\n\n   </code></pre></div>",
            f' <a href="old.md">Архив</a> -> {FAULT}',
            f"\n   - Успешно\n   - корректно -> {FAULT}",
            f"\n   - Успешно\n   - DEFERRED -> {FAULT}",
            f"\n   - Запрос отклонён.\n   - DEFERRED -> {FAULT}",
        ):
            with self.subTest(extra=extra):
                self.assertEqual(resolvable_evidence(start + extra + "\n"), {})
        for prefix, suffix in (("<div hidden>", "</div>"), ("<div><pre><code>", "</code></pre></div>"),
                               ("<h2>Постусловия</h2>", ""), ("<H1>Итог</H1>", "")):
            self.assertEqual(resolvable_evidence(CASE + "\n" + prefix + "\n\n" + STEP + "\n" + suffix), {})
        for extra in (f"\n   - Отказ 403. ->\n   - {FAULT}",
                      f"\n   - Отказ 403.\n\n   <div hidden>\n\n   -> {FAULT}\n\n   </div>"):
            self.assertTrue(check_coverage(BASE, {**AFTER, TC: (start + extra).encode()}, ROUTE))

    def test_ac_cannot_borrow_a_setext_section_or_a_raw_html_heading(self):
        for heading in ("## Примечания", "Примечания\n---", "Примечания\n===", "<h2>Примечания</h2>"):
            text = f"## Критерии приёмки\n\n### AC-01\n\n{heading}\n\nПротокол доступен."
            self.assertEqual(clauses("fn-card", text.encode()), {"fn-card#AC-01": ""})

    def test_ac_mention_inside_a_definition_preserves_following_thresholds(self):
        for prefix, indent in (("### AC-01\n", ""), ("- AC-01: ", "  ")):
            with self.subTest(prefix=prefix):
                body = ("## Критерии приёмки\n" + prefix + "Оплата отклоняется при превышении лимита.\n"
                        + indent + "AC-01 применяется к дебетовым картам.\n" + indent + "Лимит 10 рублей.\n")
                before = {"fn-card.md": body.encode()}
                after = {"fn-card.md": body.replace("10", "20").encode()}
                self.assertEqual(coverage_keys(before, after), ["fn-card#AC-01"])
                self.assertIn("fn-card#AC-01", " ".join(check_coverage(before, after, "")))

    def test_numeric_thresholds_keep_their_sign_and_decimal_point(self):
        for path, section, label, key in (
            (ALG, "Правила", "7.", KEY),
            ("scn-list.md", "Ветвления", "3.", "scn-list#branch-3"),
            ("scn-list.md", "Ветвления", "В3.", "scn-list#branch-3"),
            ("scn-list.md", "Ветвления", "В3)", "scn-list#branch-3"),
            ("scn-list.md", "Ветвления", "B3", "scn-list#branch-3"),
            ("rules-page.md", "Правила", "R-01", "rules-page#R-01"),
            ("nfr-page.md", "НФТ", "NFR-1", "nfr-page#NFR-1"),
            ("fn-card.md", "Критерии приёмки", "- AC-01:", "fn-card#AC-01"),
        ):
            for value in ("-5", "−5", "+5", ".5", "-0.5", "–5"):
                with self.subTest(label=label, value=value):
                    template = f"## {section}\n{label} {{}} °C — нижняя граница диапазона.\n"
                    old = {path: template.format(value).encode()}
                    new = {path: template.format(value[1:]).encode()}
                    self.assertEqual(coverage_keys(old, new), [key])
                    self.assertEqual(coverage_keys(new, old), [key])
                    self.assertIn(key, check_coverage(old, new, "")[0])

    def test_edited_legacy_acceptance_list_items_need_an_explicit_separator(self):
        path, key = "fn-card.md", "fn-card#AC-01"
        def doc(body):
            return {path: f"## Критерии приёмки\n{body}\n".encode()}
        for old, new in (("- AC-01 Лимит 10.", "- AC-01 Лимит 20."),
                         ("- AC-01 Лимит\n  10 рублей.", "- AC-01 Лимит\n  20 рублей."),
                         ("1. AC-01 -5 °C.", "1. AC-01 -8 °C."),
                         ("- AC-01: Лимит 10.", "- AC-01: Лимит 10.\n- AC-01 Лимит 20.")):
            with self.subTest(old=old):
                self.assertEqual(coverage_keys(doc(old), doc(new)), [key])
                route = f"## Покрытие норм\n| {key} | editorial | Только вёрстка. |\n"
                self.assertIn("separator", " ".join(check_coverage(doc(old), doc(new), route)))
                self.assertFalse(check_coverage(doc(new), doc(new + "\n## Примечание\nСправка."), ""))

    def test_changed_duplicate_definitions_cannot_be_waived_by_a_mapping(self):
        path = "fn-card.md"
        key = "fn-card#AC-01"
        text = "## Критерии приёмки\n- AC-01: Баланс карты равен 10.\n"
        original = {path: text.encode()}
        route = f"## Покрытие норм\n| {key} | editorial | Исправлена опечатка. |\n"
        for duplicate in ("- AC-01:", "### AC-01", "- AC-01: Баланс карты равен 10."):
            with self.subTest(duplicate=duplicate):
                after = {path: (text + duplicate + "\n").encode()}
                self.assertEqual(coverage_keys(original, after), [key])
                self.assertIn("ambiguous clause: " + key, check_coverage(original, after, route))
                self.assertIn("ambiguous clause: " + key, check_coverage({}, after, ""))
                self.assertEqual(check_coverage(after, original, route), [])
                unrelated = {path: after[path] + b"## Notes\nA new paragraph.\n"}
                self.assertEqual(check_coverage(after, unrelated, ""), [])

    def test_fault_sources_resolve_the_exact_projected_clause_even_for_a_legacy_step(self):
        key9 = "alg-request-validation#rule-9"
        route = ROUTE + f"| {key9} | removed | Исход перенесён в правило 7. | — |\n"
        for source in (KEY, key9, "alg-request-validation/rule-9"):
            matrix = BASE[CATALOG].replace(b"-> alg-request-validation", b"-> " + source.encode())
            before = {**BASE, TC: (CASE + STEP).encode(), CATALOG: matrix}
            after = {**before, ALG: "## Правила\n7. Размер от 1 до 100, иначе отказ 403.\n".encode()}
            for mapping in (route, route.replace(FAULT, "—")):
                with self.subTest(source=source, mapping=mapping):
                    errors = check_coverage(before, after, mapping)
                    if source == KEY and FAULT in mapping:
                        self.assertEqual(errors, [])
                    elif source == KEY:
                        self.assertIn(FAULT, " ".join(errors))
                    else:
                        self.assertIn(FAULT, " ".join(errors))
                        self.assertIn(source, " ".join(errors))

    def test_fault_in_an_action_or_data_is_not_result_evidence_even_with_no_route_fault(self):
        source = "alg-request-validation#rule-9"
        matrix = BASE[CATALOG].replace(b"-> alg-request-validation", b"-> " + source.encode())
        route = (ROUTE + f"| {source} | removed | Исход перенесён в правило 7. | — |\n"
                 "## Scope-fence\n| tc-int-request-validation | Сценарий прежний. |\n"
                 "| tc-flt-validation | Статус не менялся. |\n")
        for field in ("Действие", "Тестовые данные"):
            step = STEP.replace(f"-> {FAULT}", "").replace(f"**{field}:**", f"**{field}:** -> {FAULT}")
            before = {**BASE, TC: (CASE + step).encode(), CATALOG: matrix}
            after = {**before, ALG: "## Правила\n7. Размер от 1 до 100, иначе отказ 403.\n".encode()}
            for mapping in (route, route.replace(FAULT, "—"), route.replace(" | " + FAULT, "")):
                with self.subTest(field=field, mapping=mapping):
                    errors = " ".join(check_coverage(before, after, mapping))
                    self.assertIn(FAULT, errors)
                    self.assertIn("result", errors)

    def test_a_linked_fault_id_cannot_disguise_a_duplicate_in_a_legacy_catalog(self):
        first = BASE[CATALOG].decode().splitlines()[1]
        second = first.replace("403", "409").replace("-> alg-request-validation", "-> alg-absent#rule-5")
        header = ("## Матрица отказов\n| fault-id | этап | класс | вход | исход | основание | статус | кейс |\n"
                  "|---|---|---|---|---|---|---|---|\n")
        for label in ("[FLT-003](./log.md)", "**[FLT-003](./log.md)**", "[`FLT-003`](#log)",
                      "[FLT-003](./log(1).md)", "FLT&#45;003"):
            for row in (second, second.strip("|")):
                with self.subTest(label=label, row=row):
                    matrix = (header + first + "\n" + row.replace("FLT-003", label) + "\n").encode()
                    before = {**BASE, TC: (CASE + STEP).encode(), CATALOG: matrix}
                    after = {**before, ALG: AFTER[ALG]}
                    errors = check_coverage(before, after, ROUTE)
                    self.assertIn("one feasible fault row", " ".join(errors))

    def test_duplicate_fault_without_outer_pipes_is_still_ambiguous(self):
        first = BASE[CATALOG].decode().splitlines()[1]
        second = first.replace("403", "409").replace("-> alg-request-validation", "-> alg-absent#rule-5")
        header = ("## Матрица отказов\n| fault-id | этап | класс | вход | исход | основание | статус | кейс |\n"
                  "|---|---|---|---|---|---|---|---|\n")
        for left, right in (("", "|"), ("|", ""), ("", ""), ("|", "|")):
            with self.subTest(left=left, right=right):
                row = left + first.strip("|") + right
                matrix = header + row + "\n"
                after = {**AFTER, TC: (CASE + STEP).encode(), CATALOG: matrix.encode()}
                self.assertEqual(check_coverage(BASE, after, ROUTE), [])
            for duplicate in (left + second.strip("|") + right, "FLT-003", second.replace("FLT-003", "**FLT-003**")):
                with self.subTest(duplicate=duplicate):
                    after[CATALOG] = (header + first + "\n" + duplicate + "\n").encode()
                    self.assertIn("one feasible fault row", " ".join(check_coverage(BASE, after, ROUTE)))

    def test_multiple_step_faults_must_each_have_a_route_row(self):
        extra = FAULT.replace("003", "004")
        after = {**AFTER, TC: (CASE + STEP + f"   - Превышение лимита. -> {extra}\n").encode(),
                 CATALOG: BASE[CATALOG] + BASE[CATALOG].splitlines(keepends=True)[1].replace(b"003", b"004")}
        self.assertIn(extra, " ".join(check_coverage(BASE, after, ROUTE)))
        second = f"{KEY} | {LINK} | Превышение лимита | {extra}\n"
        self.assertEqual(check_coverage(BASE, after, ROUTE + second), [])

    def test_existing_case_and_fault_references_do_not_cover_new_header_check(self):
        self.assertEqual(coverage_keys(BASE, AFTER, legacy=True), [KEY])
        errors = "\n".join(check_coverage(BASE, AFTER, ""))
        self.assertIn(f"{KEY}: changed clause has no test step", errors)
        self.assertIn("tc-int-request-validation: missing Scope-fence", errors)
        self.assertIn("tc-flt-validation: missing Scope-fence", errors)
        self.assertIn("expected exactly one anchored action", check_coverage(BASE, AFTER, ROUTE)[0])

    def test_explicit_step_and_fault_row_in_projected_layer(self):
        after = {**AFTER, TC: (CASE + STEP).encode()}
        self.assertEqual(check_coverage(BASE, after, ROUTE), [])
        self.assertEqual(check_coverage({**BASE, TC: after[TC]}, after, ROUTE), [])  # already covered
        header_only = {**after, TC: (CASE + STEP.replace(f"-> {FAULT}", "")).encode()}
        self.assertIn("missing fault reference", check_coverage(BASE, header_only, ROUTE)[0])
        for invalid in (b"", BASE[CATALOG] * 2, BASE[CATALOG].replace(b"feasible", b"infeasible"),
                        BASE[CATALOG].replace(b"tc-int-", b"tc-int-wrong-")):
            missing = {**after, CATALOG: invalid}
            self.assertIn("fault row linked back", check_coverage(BASE, missing, ROUTE)[0])

    def test_step_ids_resolve_once_on_an_executable_action(self):
        self.assertFalse(check_step({TC: (CASE + STEP.replace("2.", "12.")).encode()}, LINK))
        for bad in (STEP + STEP, "```\n" + STEP + "```\n", "## Примечание\n" + STEP,
                    STEP.replace("page_size=150", "N/A"), STEP.replace("**Ожидаемый результат:**", ""),
                    STEP.replace("<!-- step:invalid-page -->", "`<!-- step:invalid-page -->`"),
                    STEP.split("Обработчик")[0], STEP.replace("invalid-page", "invalid-page-2"),
                    STEP.replace("<!-- step:", "<!-- step:other --> <!-- step:")):
            with self.subTest(bad=bad):
                self.assertTrue(check_step({TC: (CASE + bad).encode()}, LINK))
        for broken in (LINK.split("#")[0], FAULT, LINK.replace("validation", "other")):
            self.assertTrue(check_step({TC: (CASE + STEP).encode()}, broken))

    def test_markdown_list_context_distinguishes_steps_from_code_at_the_same_indent(self):
        heading = "## Шаги выполнения\n\n"
        nested = "- Вариант отказа\n\n"
        for prefix, padding in (("", "    "), ("", "\t"), (nested, "      ")):
            with self.subTest(prefix=prefix, padding=padding):
                text = heading + prefix + indent(STEP, padding)
                self.assertEqual(resolvable_evidence(text), {})
                self.assertIn("found 0", " ".join(check_step({TC: text.encode()}, LINK)))
                self.assertIn(LINK, " ".join(check_coverage(BASE, {**AFTER, TC: text.encode()}, ROUTE)))
        # A real nested step and a code sample can even have the same ID.
        for prefix, padding in (("", "   "), (nested, "    ")):
            with self.subTest(prefix=prefix, padding=padding):
                text = heading + indent(STEP, "    ") + "\n" + prefix + indent(STEP, padding)
                self.assertEqual(resolvable_evidence(text), {"invalid-page": [FAULT]})
                self.assertEqual(check_coverage(BASE, {**AFTER, TC: text.encode()}, ROUTE), [])

    def test_marker_must_be_an_inline_comment_on_the_action_line(self):
        marker = "<!-- step:invalid-page -->"
        for literal in (f'[ссылка](doc "{marker}")', f'<span title="{marker}">текст</span>',
                        f"![{marker}](example.png)", f"`{marker}`", f"`{marker}\n   `",
                        f"`{marker}\n   ` {marker}", "\\" + marker, "\n   " + marker):
            with self.subTest(literal=literal):
                text = CASE + STEP.replace(marker, literal)
                self.assertIn("found 0", " ".join(check_step({TC: text.encode()}, LINK)))

    def test_step_section_ends_at_any_top_level_h1_or_h2(self):
        for heading in ("## Постусловия", "# Итог", "Постусловия\n---", "Итог\n===",
                        "После\nвыполнения\n-----", "##"):
            with self.subTest(heading=heading):
                text = CASE + "\n" + heading + "\n\n" + STEP
                self.assertEqual(resolvable_evidence(text), {})
                self.assertIn("found 0", " ".join(check_step({TC: text.encode()}, LINK)))
        for heading in ("Шаги выполнения\n-----", "## Шаги выполнения ###\n\n### Отказ"):
            self.assertEqual(resolvable_evidence(heading + "\n\n" + STEP), {"invalid-page": [FAULT]})

    def test_setext_in_a_norm_does_not_hide_changes_on_continuation_lines(self):
        body = "## Критерии приёмки\nAC-03: Результат.\nРазмер 10.\n------\n"
        self.assertEqual(coverage_keys({"fn-card.md": body.encode()},
                                       {"fn-card.md": body.replace("10", "20").encode()}), ["fn-card#AC-03"])

    def test_setext_rule_and_nfr_titles_own_their_values_and_own_body_only(self):
        for slug, label in (("nfr-window", "NFR-PERF-01"), ("rules-window", "R-01")):
            path, key = slug + ".md", slug + "#" + label
            for underline in ("---", "==="):
                for title in (f"{label}: Не дольше 5 секунд.", f"**{label}**: Не дольше\n5 секунд.",
                              f"`{label}`"):
                    with self.subTest(slug=slug, underline=underline, title=title):
                        value = (f"## Сроки\n\n{title}\n{underline}\n\nПредел 7 секунд.\n\n"
                                 f"Примечание\n{underline}\n\nПример 99.\n").encode()
                        self.assertEqual(list(clauses(slug, value)), [key])
                        for old in (b"5", b"7"):
                            if old in value:
                                changed = {path: value.replace(old, b"8")}
                                self.assertEqual(coverage_keys({path: value}, changed), [key])
                                self.assertIn(key, " ".join(check_coverage({path: value}, changed, "")))
                        self.assertFalse(coverage_keys({path: value}, {path: value.replace(b"99", b"98")}, legacy=True))

    def test_literals_survive_label_markup_and_clause_comparison(self):
        for slug, start, label in (("alg-page", "## Правила\n9. ", "rule-9"),
                                   ("scn-page", "## Ветвления\n3. ", "branch-3"),
                                   ("rules-page", "1. **`R-01`**: ", "R-01"),
                                   ("rules-page", "| `R-01` | ", "R-01"),
                                   ("fn-page", "## Критерии приёмки\n- **AC-01**: ", "AC-01"),
                                   ("nfr-page", "### **NFR-01:** ", "NFR-01")):
            for old, new in (("`client__id`", "`clientid`"), ("`10**2`", "`102`"),
                             ("``a`b__c``", "``a`bc``"), ("client__id", "clientid"), ("`a  b`", "`a b`"),
                             ("`10**2 > 3`", "`102 > 3`"), ("`a__b c`", "`ab c`")):
                with self.subTest(slug=slug, old=old):
                    body = start + old + " допустимо."
                    path, key = slug + ".md", slug + "#" + label
                    self.assertIn(old, clauses(slug, body.encode())[key])
                    self.assertEqual(coverage_keys({path: body.encode()}, {path: body.replace(old, new).encode()}), [key])

    def test_result_requires_text_beyond_structure_placeholders_and_links(self):
        first = CASE + STEP.partition("   - Обработчик")[0]
        for tail in (f'\n   [архив]: ./old.md "Отказ 403. -> {FAULT} в версии 4.1"',
                     f'   [Архив](./old.md "Отказ 403. -> {FAULT} в версии 4.1")',
                     f'   [Архив](./old.md) -> {FAULT}', f"   > DEFERRED -> {FAULT}",
                     f"   > - **DEFERRED** -> {FAULT}", f"   > „успешно“ -> {FAULT}",
                     f"   > > TODO -> {FAULT}", f"   > успешно -> [{FAULT}](./old.md)",
                     f"\n   Постусловия\n   ---\n\n   Отказ 403. -> {FAULT}",
                     f"   2. Устаревший пункт -> {FAULT}"):
            with self.subTest(tail=tail):
                data = {**AFTER, TC: (first + tail).encode()}
                self.assertEqual(resolvable_evidence(first + tail), {})
                self.assertTrue(check_step(data, LINK))
                self.assertTrue(check_coverage(BASE, data, ROUTE))

    def test_fault_address_must_be_visible_in_the_same_result(self):
        first = CASE + STEP.partition("   - Обработчик")[0] + "   Отказ 403. "
        for hidden in (f'\n\n   [архив]: ./old.md "-> {FAULT} в версии 4.1"',
                       f'[архив](./old.md "-> {FAULT} в версии 4.1")',
                       f'<span title="-> {FAULT} в версии 4.1">Архив</span>',
                       f"\n\n   <div><pre><code>-> {FAULT} </code></pre></div>",
                       f"<div><pre><code>-> {FAULT} </code></pre></div>",
                       f'<span hidden>-> {FAULT} </span>', f'<span hidden="hidden"><em>-> {FAULT} </em></span>',
                       f"<script>-> {FAULT} </script>", f"<style>-> {FAULT} </style>",
                       f"`код\n   403` <!-- -> {FAULT} --> `ещё\n   код`"):
            with self.subTest(hidden=hidden):
                self.assertEqual(resolvable_evidence(first + hidden), {"invalid-page": []})
                errors = check_coverage(BASE, {**AFTER, TC: (first + hidden).encode()}, ROUTE)
                self.assertIn("missing fault reference", " ".join(errors))
        for visible in (f"-> `{FAULT}`", f"-> **[{FAULT}](./row.md)**", f"\n   - Причина\n     - → {FAULT}",
                        f"\n   > Отказ 403. -> {FAULT}", f"`код\n   403` -> {FAULT} `ещё\n   код`"):
            with self.subTest(visible=visible):
                self.assertEqual(resolvable_evidence(first + visible), {"invalid-page": [FAULT]})

    def test_html_code_cannot_supply_a_marker_but_an_adjacent_comment_can(self):
        marker = "<!-- step:invalid-page -->"
        for code in (f"<code>{marker}</code>", f'<CODE class="id"><b>{marker}</b></CODE>',
                     f"<code><code>Текст</code>{marker}</code>"):
            with self.subTest(code=code):
                self.assertEqual(resolvable_evidence(CASE + STEP.replace(marker, code)), {})
                self.assertEqual(resolvable_evidence(CASE + STEP.replace(marker, code + " " + marker)),
                                 {"invalid-page": [FAULT]})

    def test_code_cannot_supply_a_missing_outcome_or_a_fault_link(self):
        first, result = STEP.split("   - Обработчик")
        code = "\n       Обработчик" + result
        for neighbour in ("", "\nКомментарий вне шага.", "\n> Пример отказа. -> " + FAULT):
            with self.subTest(neighbour=neighbour):
                self.assertTrue(check_step({TC: (CASE + first + code + neighbour).encode()}, LINK))
        actual = CASE + first + "   Отказ 403.\n" + code
        self.assertEqual(resolvable_evidence(actual), {"invalid-page": []})
        self.assertIn("missing fault reference", " ".join(check_coverage(BASE, {**AFTER, TC: actual.encode()}, ROUTE)))

    def test_only_real_data_exemptions_and_observable_results_are_valid_steps(self):
        test = CASE + STEP
        valid = test.replace("page_size=150", "N/A — проверяются настройки по умолчанию")
        self.assertFalse(check_step({TC: valid.encode()}, LINK))
        for value in ("N/A — ...", "N/A — <причина>", "**TODO**"):
            with self.subTest(data=value):
                self.assertTrue(check_step({TC: test.replace("page_size=150", value).encode()}, LINK))
        for outcome in ("...", "«…»", "`DEFERRED`", f"-> {KEY} /", f"-> {KEY} и", f"-> {KEY},", "**успешно**"):
            with self.subTest(outcome=outcome):
                data = {TC: test.replace("Обработчик вернул 403.", outcome).encode()}
                self.assertIn("not an observable result", " ".join(check_step(data, LINK)))
        broken = test.replace("Обработчик вернул 403.", "") + "3) Устаревший пункт.\n"
        self.assertIn("not an observable result", " ".join(check_step({TC: broken.encode()}, LINK)))

    def test_editorial_and_legacy_links_cannot_complete_unfinished_rules(self):
        cases = {**AFTER, TC: (CASE + STEP).encode(), ALG: "## Правила\n7. OPEN\n9. Вернуть результат.\n".encode()}
        for route in (ROUTE, f"## Покрытие норм\n| {KEY} | editorial | Поправлен падеж |\n"):
            with self.subTest(route=route):
                self.assertIn("incomplete clause: " + KEY, " ".join(check_coverage(BASE, cases, route)))
        self.assertEqual(check_coverage(cases, cases, ""), [])

    def test_indented_example_alone_does_not_make_an_unchanged_case_a_consumer(self):
        case = ("## Шаги выполнения\n\n" + indent(STEP.replace(FAULT, KEY), "    ")).encode()
        before = {ALG: BASE[ALG], TC: case}
        after = {ALG: AFTER[ALG], TC: case}
        route = f"## Покрытие норм\n| {KEY} | editorial | Исправлена опечатка. |\n"
        self.assertEqual(check_coverage(before, after, route), [])

    def test_fault_matrix_requires_an_observable_outcome_and_resolvable_source(self):
        after = {**AFTER, TC: (CASE + STEP).encode()}
        for part, replacement in (("отказ 403", "—"), ("отказ 403", "-> alg-request-validation"),
                                  ("-> alg-request-validation", "-> alg-absent"), ("-> alg-request-validation", "—")):
            with self.subTest(replacement=replacement):
                matrix = BASE[CATALOG].decode().replace(part, replacement).encode()
                errors = check_coverage(BASE, {**after, CATALOG: matrix}, ROUTE)
                self.assertIn(FAULT, " ".join(errors))

    def test_scope_and_explicit_editorial_rationale(self):
        route = f"""## Покрытие норм
| {KEY} | editorial | Исправлена опечатка в пояснении без изменения условий. |
## Scope-fence
| tc-int-request-validation | Исходы валидации не изменились. |
| tc-flt-validation | Описание отказов осталось тем же. |
"""
        corrected = {**BASE, ALG: BASE[ALG].replace(b"1.", b"1!")}
        self.assertEqual(check_coverage(BASE, corrected, route), [])
        for invalid in (route.replace("editorial", "DEFERRED"), route.replace("editorial", "tc-int-request-validation"),
                        route.replace("Исходы валидации не изменились.", "—"), route.replace(KEY, KEY + "0"),
                        route.replace("Исправлена опечатка в пояснении без изменения условий.", ""),
                        "<!--\n" + route + "-->", "~~~\n" + route + "~~~"):
            self.assertTrue(check_coverage(BASE, corrected, invalid))

    def test_removed_rule_and_renamed_criterion_need_separate_dispositions(self):
        fn = "01-requirements/02-functions/fn-card.md"
        baseline = {ALG: BASE[ALG], fn: "## Критерии приёмки (AC)\n- AC-01: Сумма.\n".encode()}
        after = {ALG: "## Правила\n9. Вернуть результат.\n".encode(),
                 fn: baseline[fn].replace(b"AC-01", b"AC-02")}
        self.assertEqual(coverage_keys(baseline, after, legacy=True), [KEY, "fn-card#AC-01", "fn-card#AC-02"])
        route = f"""## Покрытие норм
| {KEY} | removed | Ограничение перенесено в контракт. |
| fn-card#AC-01 | removed | Новое имя AC-02. |
| fn-card#AC-02 | editorial | Изменён ID. |
"""
        errors = check_coverage(baseline, after, route)
        self.assertTrue(errors)
        self.assertTrue(all("fn-card#AC-02" in error for error in errors))
        after["01-requirements/08-test-cases/tc-acc-card.md"] = (
            "## Шаги выполнения\n1. **Действие:** Запросите сумму. <!-- step:sum -->\n"
            "   **Тестовые данные:** 2+3\n   **Ожидаемый результат:** 5\n").encode()
        complete = route.replace("editorial", "tc-acc-card#sum")
        self.assertFalse(check_coverage(baseline, after, complete))
        self.assertTrue(check_coverage(baseline, after, complete.replace("removed", "editorial")))

    def test_change_only_to_a_multiline_criterion_outcome(self):
        fn = "01-requirements/02-functions/fn-card.md"
        heading = "## Критерии приёмки\n### AC-01\n\nРезультат 20.\n".encode()
        self.assertEqual(coverage_keys({fn: heading}, {fn: heading.replace(b"20", b"100")}), ["fn-card#AC-01"])
        for label in ("- AC-01:", "### AC-01"):
            for indent in ("", "  "):
                source = (f"## Критерии приёмки (AC)\n{label}\n{indent}- Дано: баланс 1.\n"
                          f"{indent}- Когда: запрос 10.\n{indent}- Тогда: отказ.\n"
                          "### AC-02\nРезультат второго вызова.\n").encode()
                after = source.replace("отказ".encode(), "ошибка 403".encode())
                self.assertEqual(coverage_keys({fn: source}, {fn: after}), ["fn-card#AC-01"])

    def test_wrapped_paragraph_changes_count_but_unrelated_siblings_do_not(self):
        fn = "01-requirements/02-functions/fn-card.md"
        original = "## Критерии приёмки\n- AC-01: Сумма\nи остаток равны 10.\n- Примечание 20.\n"
        baseline = {fn: original.encode()}
        self.assertEqual(coverage_keys(baseline, {fn: original.replace("10", "50").encode()}), ["fn-card#AC-01"])
        self.assertEqual(coverage_keys(baseline, {fn: original.replace("20", "25").encode()}, legacy=True), [])

    def test_compact_table_cells_do_not_hide_rule_deltas(self):
        rules = "01-requirements/04-rules/rules-business.md"
        baseline = b"|Rule|Status|\n|---|---|\n|R-INPUT-02|403|\n"
        self.assertEqual(coverage_keys({rules: baseline}, {rules: baseline.replace(b"403", b"404")}),
                         ["rules-business#R-INPUT-02"])

    def test_heading_criterion_owns_nested_tables_and_subheadings(self):
        fn = "01-requirements/02-functions/fn-card.md"
        for body in ("| Input | Response |\n|---|---|\n| x | 403 |", "#### Результат\nОтказ 403."):
            source = f"## Критерии приёмки\n### AC-01\n{body}\n### Примечание\nLegacy\n".encode()
            self.assertEqual(coverage_keys({fn: source}, {fn: source.replace(b"403", b"404")}), ["fn-card#AC-01"])
            self.assertEqual(coverage_keys({fn: source}, {fn: source.replace(b"Legacy", b"New")}, legacy=True), [])

    def test_added_criteria_rules_and_branches_ignore_code_examples_and_ordinary_links(self):
        after = {
            "01-requirements/02-functions/fn-card.md": (
                "## **6. Критерии приёмки**\n- **AC-02**: вернуть карту.\n### A6\nОтказ.\n"
                "## Связи\n- AC-03: внешняя ссылка.\n").encode(),
            "01-requirements/02-functions/fn-credits.md": b"## Acceptance\nAC-01. Return zero.",
            "01-requirements/04-rules/rules-business.md": (
                "## Правила\n- R-PAGE-01. Страница по умолчанию.\n<!-- R-SKIP-01. hidden -->\n"
                "| `R-INPUT-02` | При ошибке → 403 |\n").encode(),
            "02-specifications/02-scenarios/scn-list.md": (
                "## Ветвления\n- **В3**. Невалидный запрос.\n4. Возврат списка.\n"
                "## Шаги\n5. Проверка не ветвление.").encode(),
            ALG: ("## Правила\n```\n8. Example\n```\n1. Допустимое значение.\n"
                  "## Связи\n2. Справочный текст.").encode(),
        }
        self.assertEqual(coverage_keys({}, after, legacy=True), [
            "alg-request-validation#rule-1", "fn-card#A6", "fn-card#AC-02", "fn-credits#AC-01",
            "rules-business#R-INPUT-02", "rules-business#R-PAGE-01", "scn-list#branch-3", "scn-list#branch-4",
        ])
        self.assertFalse(coverage_keys(after, {**after, ALG: after[ALG].replace(b"Example", b"New example")}, legacy=True))
        self.assertFalse(coverage_keys(after, {**after, ALG: after[ALG].replace(b"\n", b"\r\n")}))
        self.assertFalse(check_coverage(after, after, ""))

    def test_every_clause_requires_evidence_even_if_another_is_covered(self):
        after = {**AFTER, TC: (CASE + STEP).encode(), ALG: AFTER[ALG] + b"10. Another condition."}
        self.assertIn("#rule-10", check_coverage(BASE, after, ROUTE)[0])
        self.assertFalse(check_coverage(BASE, after, ROUTE + f"| alg-request-validation#rule-10 | {LINK} | 403 | {FAULT} |\n"))


class PlanCoverageTests(unittest.TestCase):
    def test_dmn_context_and_rule_edits_are_independent(self):
        machine = ALG.removesuffix(".md") + ".dmn"
        md = b"---\ntype: algorithm\nsidecar: alg-request-validation.dmn\nsidecar_format: dmn-1.x\n---\n"
        rows = ['<rule id="rule-%d"><outputEntry><text>%d</text></outputEntry></rule>' % (i, i)
                for i in (1, 2)]
        xml = ('<definitions xmlns="https://www.omg.org/spec/DMN/20191111/MODEL/">'
               '<decision><decisionTable hitPolicy="UNIQUE">'
               '<input><inputExpression><text>amount</text></inputExpression></input>\n'
               '<output/>' + "".join(rows) + '</decisionTable></decision></definitions>')

        def changes(after):
            return clause_changes({ALG: md, machine: xml.encode()}, {ALG: md, machine: after.encode()})

        first = {"alg-request-validation#rule-1": "modified"}
        both = first | {"alg-request-validation#rule-2": "modified"}
        edit = xml.replace(">1<", ">3<")
        self.assertEqual(changes(edit), first)
        self.assertEqual(changes(edit.replace("amount", "balance")), both)
        self.assertEqual(changes(edit.replace("UNIQUE", "FIRST")), both)
        self.assertEqual(changes(xml.replace("".join(rows), "".join(reversed(rows)))), both)
        extra = ('<decision><decisionTable><output/><rule id="rule-3"/></decisionTable></decision>')
        multiple = xml.replace("</definitions>", extra + "</definitions>")
        self.assertEqual(clause_changes({ALG: md, machine: multiple.encode()},
                                        {ALG: md, machine: multiple.replace("amount", "balance").encode()}), both)
        self.assertEqual(changes(xml.replace("<output/>", "<!-- note -->\n  <output/>")
                                 .replace(">1<", "><!-- note -->1<")), {})


    def changes(self, before, after, slug="nfr-orders"):
        path = f"01-requirements/{slug}.md"
        return clause_changes({path: before.encode()}, {path: after.encode()})

    def test_numbered_nfr_and_markup_anywhere_in_the_section(self):
        for label in ("1.1. NFR-PERF-01", "1.1. **NFR-PERF-01**",
                      "| задержка | <b>NFR-PERF-01</b> |", "> [NFR-PERF-01](source.md)",
                      "### NFR-**PERF**-01", "~~~\nNFR-PERF-01\n~~~\n"):
            with self.subTest(label=label):
                old = f"## Сроки\n{label}: Не дольше 5 секунд.\n## Прочее\nNFR-OTHER: без изменений."
                new = old.replace("5 секунд", "8 секунд")
                key = "nfr-orders#NFR-PERF-01"
                self.assertEqual(self.changes(old, new), {key: "modified"})
                SourceIndex({"nfr-orders.md": new.encode()}, plan=True).check_clause(key)

    def test_mentions_outside_a_definition_do_not_limit_the_delta(self):
        for label in ("Задержка `NFR-PERF-01`", "<!-- NFR-PERF-01 -->"):
            with self.subTest(label=label):
                old = f"## Сроки\n{label}: Не дольше 5 секунд.\n## Прочее\nNFR-OTHER: без изменений."
                new = old.replace("5 секунд", "8 секунд")
                self.assertEqual(self.changes(old, new),
                                 {"nfr-orders#NFR-PERF-01": "modified", "nfr-orders#NFR-OTHER": "modified"})
                SourceIndex({"nfr-orders.md": new.encode()}, plan=True).check_clause("nfr-orders#NFR-PERF-01")

    def test_local_definitions_include_ancestor_headings_and_inline_references(self):
        for definition in ("- 1.1. **NFR-LOCAL**", "| 1 | `NFR-LOCAL` |", "##### NFR-LOCAL"):
            with self.subTest(definition=definition):
                old = ("## NFR-ROOT Обработка\n### NFR-PERF Время ответа\n#### Измерение\n"
                       f"{definition} 5 секунд, журнал по NFR-LOG.\n## NFR-OTHER Прочее.\n")
                self.assertEqual(self.changes(old, old.replace("5 секунд", "8 секунд")),
                                 {f"nfr-orders#NFR-{key}": "modified" for key in ("ROOT", "PERF", "LOCAL", "LOG")})

    def test_changed_scope_and_frontmatter_require_all_ids(self):
        old = ("---\nstatus: draft\nupdated: 2026-12-01\nowner: team\n---\n# НФТ\n## Область применения\nЗаказы\n"
               "## Сроки\nNFR-PERF-01: 5 секунд.\n## Аудит\nNFR-LOG-02: Дата.\n")
        both = {"nfr-orders#NFR-PERF-01": "modified", "nfr-orders#NFR-LOG-02": "modified"}
        synced = old.replace("2026-12-01", "2026-12-22").replace("draft", "actual")
        self.assertEqual(self.changes(old, synced), {})
        self.assertEqual(self.changes(synced, old), both)
        self.assertEqual(self.changes(old, synced.replace("5 секунд", "8 секунд")),
                         {"nfr-orders#NFR-PERF-01": "modified"})
        for new in (old.replace("Заказы", "Покупки"), old.replace("draft", "deprecated"), old.replace("team", "dev"),
                    old.replace("Область применения", "Область"), old + "## Заключение\nНовые условия."):
            with self.subTest(new=new):
                self.assertEqual(self.changes(old, new), both)

    def test_only_top_level_sync_fields_are_exempt(self):
        old = ("\ufeff---\nstatus: 'draft'\nupdated: 2026-12-01\nsource:\n  updated: 2025-01-01\n---\n"
               "## NFR-A\nupdated: 2025-02-01\n## NFR-B\nstatus: draft\n")
        published = old.replace("2026-12-01", "2026-12-22").replace("'draft'", "'actual'").replace("\n", "\r\n")
        self.assertEqual(self.changes(old, published), {})
        for token, keys in (("2025-01", "AB"), ("2025-02", "A"), ("status: draft", "B")):
            with self.subTest(token=token):
                self.assertEqual(self.changes(old, published.replace(token, token + "!")),
                                 {f"nfr-orders#NFR-{key}": "modified" for key in keys})

    def test_each_revision_can_independently_require_all_norms(self):
        local = "## Условия\nNFR-X: 5 секунд.\n## Журнал\nNFR-Y: дата.\n"
        general = local.replace("NFR-X: 5 секунд.", "См. NFR-X.")
        for old, new in ((local, general), (general, local)):
            self.assertEqual(self.changes(old, new), {"nfr-orders#NFR-X": "modified", "nfr-orders#NFR-Y": "modified"})

    def test_all_ids_from_both_versions_only_in_the_changed_section(self):
        old = ("# Правила\n## Лимиты\nR-1: сумма. Любая ссылка на R-2.\n"
               "## Лимиты\nR-3: возраст.\n## Связи\nR-4: прочее.")
        new = old.replace("R-1", "R-5")
        self.assertEqual(self.changes(old, new, "rules-orders"), {
            "rules-orders#R-1": "removed", "rules-orders#R-2": "modified", "rules-orders#R-5": "added"})

    def test_deleted_or_moved_section_and_changed_neighbour(self):
        one, two, three = "## Один\nNFR-A\n", "## Два\nNFR-B\n", "## Три\nNFR-C\n"
        self.assertEqual(self.changes(one + two + three, one + three), {"nfr-orders#NFR-B": "removed"})
        self.assertEqual(self.changes(one + two + three, two + one + three + "!"), {
            "nfr-orders#NFR-A": "modified", "nfr-orders#NFR-B": "modified", "nfr-orders#NFR-C": "modified"})

    def test_markdown_and_spacing_are_part_of_the_delta_but_line_endings_are_not(self):
        old = "Сроки\n-----\nNFR-X: 10 секунд.\n\n### Аудит\nNFR-Y: дата.\n"
        for eol in ("\r\n", "\r"):
            self.assertEqual(self.changes(old, old.replace("\n", eol)), {})
        for new in (" 10", "10 ", "**10**", "10\n", "10\n\n"):
            self.assertEqual(self.changes(old, old.replace("10", new)), {"nfr-orders#NFR-X": "modified"})

    def test_changed_unlabelled_document_needs_owner_and_deletion_uses_section_2_3(self):
        for slug in ("rules-pay", "nfr-pay", "fn-pay", "alg-pay", "scn-pay"):
            path = slug + ".md"
            with self.subTest(slug=slug):
                self.assertEqual(self.changes("# A\nтекст", "# A\nтекст!", slug), {slug: "modified"})
                self.assertEqual(clause_changes({}, {path: b""}), {slug: "added"})
                self.assertEqual(clause_changes({path: b"old"}, {}), {})
        self.assertEqual(self.changes("text", "text!", "api-pay"), {})

    def test_function_and_ordinal_aliases_resolve_to_the_same_addresses_in_plans(self):
        for slug, body, labels in (
            ("fn-pay", "Ссылка на [AC-X](doc), ещё **A2** и A2.", {"AC-X", "A2"}),
            ("alg-pay", "## 2. Правила\n**7**. Вернуть HTTP 403.\n| 8) | ссылка на rule-9 |",
             {"rule-7", "rule-8", "rule-9"}),
            ("alg-pay", "7. Значение 5 секунд.", {"rule-7"}),
            ("alg-pay", "## Правила расчёта\n7. Значение 5 секунд.", {"rule-7"}),
            ("scn-pay", "## Ветвления сценария\n3) Отказ.", {"branch-3"}),
            ("scn-pay", "### Ветвления\nВ1. или B2 и branch-3.\n4. Оплата.\n## Шаги\n5. Сохранить.",
             {"branch-1", "branch-2", "branch-3", "branch-4"}),
        ):
            with self.subTest(slug=slug):
                snapshot = {slug + ".md": body.encode()}
                keys = [slug + "#" + label for label in labels]
                self.assertEqual(coverage_keys({}, snapshot), sorted(keys))
                index = SourceIndex(snapshot, plan=True)
                for key in keys:
                    index.check_clause(key)
                with self.assertRaisesRegex(ValueError, "unresolved clause"):
                    index.check_clause(slug + "#unknown")

    def test_numeric_rule_or_branch_headings_must_be_nested(self):
        for slug, title, neighbour, existing, label, address in (
            ("alg-card", "Правила", "9.", "rule-9", "7.", "rule-7"),
            ("scn-card", "Ветвления", "В2", "branch-2", "3)", "branch-3"),
        ):
            for prefix in ("### ", "### 2.1. ", "#### ", "#### 2.1. "):
                with self.subTest(slug=slug, prefix=prefix):
                    old = f"### 2. {title}\n{neighbour} Сосед.\n{prefix}{label} 5 секунд.\n"
                    new = old.replace("5 секунд", "8 секунд")
                    expected = address if prefix.startswith("####") else existing
                    key = f"{slug}#{expected}"
                    self.assertEqual(self.changes(old, new, slug), {key: "modified"})
                    SourceIndex({slug + ".md": new.encode()}, plan=True).check_clause(key)

    def test_explicit_branch_id_in_a_sibling_heading_still_resolves(self):
        old = "## 3. Ветвления\nВ1. Повторить.\n## 4. В2 Возврат\nHTTP 400\n"
        self.assertEqual(self.changes(old, old.replace("400", "403"), "scn-list"),
                         {"scn-list#branch-2": "modified"})

    def test_plan_checks_an_active_address_and_its_fault_links_without_a_verdict(self):
        header = "---\nstatus: actual\n---\n"
        text = header + CASE + STEP.replace("Обработчик вернул 403.", "N/A — не проверяли.")
        snapshot = {**BASE, TC: text.encode()}
        self.assertEqual(step_faults(SourceIndex(snapshot, plan=True), LINK), {FAULT})
        for altered in (text.replace("actual", "deprecated"), text.replace("invalid-page", "another"),
                        text + STEP):
            with self.subTest(altered=altered), self.assertRaises(ValueError):
                step_faults(SourceIndex({**snapshot, TC: altered.encode()}, plan=True), LINK)
