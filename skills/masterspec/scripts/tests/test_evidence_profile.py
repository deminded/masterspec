"""Versioned evidence, independent observations and route-specific facts."""
from itertools import combinations, permutations
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import case_catalog
from case_index import CaseIndex, case_ledger, check_changes
from change_projection import apply_block
import case_migration
import change_test_plan as plan
from evidence_markdown import Document
from evidence_profile import deadlines, profile, steps
import evidence_review as review
from norm_coverage import check_step, clauses, coverage_keys, definition_error, resolvable_evidence, step_faults

EXAMPLE = SCRIPTS.parent / "examples/evidence-md-v1"
DATA = {p.relative_to(EXAMPLE).as_posix(): p.read_bytes() for p in EXAMPLE.rglob("*.md")}
CASE = "02-specifications/08-test-cases/tc-int-demo.md"
NFR = "01-requirements/03-nfr/nfr-demo.md"
ALG = "02-specifications/03-algorithms/alg-page.md"
MATRIX = "02-specifications/08-test-cases/tc-flt-validation.md"
LINK = "tc-int-demo#invalid-page"
RESPONSE = LINK + "/response"
AUDIT = LINK + "/audit"
LIMIT = "nfr-demo#NFR-AUDIT-01"
FAULT = "tc-flt-validation/FLT-003"
RULE = "alg-page#rule-9"
TEXT = DATA[CASE].decode()
CHECKS = {"D1": plan.Check((LINK, LIMIT, FAULT), "блокер", "Запросить", "Отказ и запись")}
SLOWER = {**DATA, NFR: DATA[NFR].replace(b"deadline_s: 5", b"deadline_s: 8")}
RESULTS = """## Результаты тест-плана
| ID | Результат | Свидетельство |
|---|---|---|
| D1 | PASS | Оба исхода установлены |
"""
FACTS = f"""
## Факты наблюдений
| Проверка | Наблюдение | Источник | Результат | Факт |
|---|---|---|---|---|
| D1 | {RESPONSE} | исполнение | PASS | Отказ 403 из-за размера |
| D1 | {AUDIT} | исполнение | PASS | В журнале та же причина, elapsed_s=6 |
"""


def updated(text):
    return {**DATA, CASE: text.encode()}


class ProfileTest(unittest.TestCase):
    def test_nfr_template_title_is_not_an_orphaned_deadline(self):
        text = DATA[NFR].decode("utf-8-sig")
        old = "# Срок регистрации причины отказа"
        self.assertIn(old, text)
        for label in ("# НФТ", "# НФТ: регистрация отказа"):
            with self.subTest(label=label):
                self.assertEqual(clauses("nfr-demo", text.replace(old, label).encode()), {LIMIT: "deadline_s: 5"})
        for label in ("# НФТ NFR-X", "# НФТ: NFR-X", "# НФТ: deadline_s: 9", "# Другое\n# НФТ: срок",
                      "# НФТ: срок\n\ndeadline_s: 9", "### НФТ: срок"):
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, "line"):
                deadlines(Document(text.replace(old, label)))

    def test_exact_rendering_is_checked_for_every_deadline_and_step(self):
        with patch("evidence_profile.render_deadline", return_value="deadline_s: 8"):
            with self.assertRaisesRegex(ValueError, "line 14: noncanonical"):
                clauses("nfr-demo", DATA[NFR])
        with patch("evidence_profile.render_observation", return_value="- unused: Нет проверки. -> —"):
            with self.assertRaisesRegex(ValueError, "line 33: noncanonical"):
                steps(Document(TEXT))
        for source in (TEXT.replace("150\n", "150\r\n"),
                       TEXT.replace("150\n", "150\u2028")):
            with self.subTest(source=source[-240:]), self.assertRaisesRegex(ValueError, "noncanonical"):
                steps(Document(source))

    def test_literal_open_state_and_compound_words_are_not_reserved_markers(self):
        for phrase in ("Метаданные: HTTP 403", "Взаимодействие: HTTP 403", "Присвоен статус OPEN.",
                       "Заявка перешла в состояние «OPEN».", "Заявка перешла в статус OPEN."):
            with self.subTest(phrase=phrase):
                after = updated(TEXT.replace("HTTP 403", phrase))
                self.assertFalse(check_changes(DATA, after, ""))
                self.assertEqual(set(review.review(DATA, after, CHECKS, "")["review_required"]), {RESPONSE, AUDIT})
                self.assertTrue(plan._explanation(phrase))
        for phrase in ("OPEN", "Отказ. OPEN", "Присвоен статус OPEN. DEFERRED", "Метаданные: TODO"):
            with self.subTest(phrase=phrase):
                self.assertTrue(check_changes(DATA, updated(TEXT.replace("HTTP 403", phrase)), ""))
                self.assertFalse(plan._explanation(phrase))

    def test_a_verdict_cannot_replace_an_observation_but_the_prior_value_can_be_repaired(self):
        for value in ("PASS", "OK", "ПРОЙДЕНО", "PASS / SUCCESS"):
            with self.subTest(value=value):
                source = TEXT.replace("HTTP 403 из-за недопустимого размера страницы.", value)
                self.assertNotEqual(source, TEXT)
                with self.assertRaisesRegex(ValueError, "non-placeholder"):
                    steps(Document(source))
                self.assertEqual(steps(Document(source), old_spacing=True)[0].observations[0].expect, value)
                self.assertFalse(check_changes(updated(source), DATA, ""))

    def test_old_joined_text_can_be_replaced_but_never_counted_as_a_current_result(self):
        for marker in ("- request_id:", "– status:", "• запрос:", "—request.ID："):
            with self.subTest(marker=marker):
                damaged = updated(TEXT.replace("HTTP 403", "HTTP 403. " + marker + " Есть номер."))
                with self.assertRaisesRegex(ValueError, "line 33:.*own line"):
                    review.review(DATA, damaged, CHECKS, "")
                fixed = review.review(damaged, DATA, CHECKS, "")
                self.assertEqual(set(fixed["review_required"]), {RESPONSE, AUDIT})
                self.assertEqual(fixed["case_ledger"][CASE]["before"]["steps"]["invalid-page"], [RULE, LIMIT, FAULT])

    def test_native_replace_roundtrip_cannot_swallow_the_next_section(self):
        text = TEXT + "\nПостусловия\n-------------\nСостояние восстановлено.\n"
        section = "## Шаг invalid-page"
        fields = TEXT.partition(section)[2].strip()
        block = dict(path=CASE, section=section, operation="replace-section", after=fields.replace("150", "151"))
        revised = apply_block(text.encode(), block)
        self.assertIn("Постусловия\n-------------\nСостояние восстановлено.", revised.decode())
        self.assertEqual(steps(Document(revised.decode()))[0].data, "page_size=151")
        restored = apply_block(revised, dict(block, after=fields))
        self.assertEqual(steps(Document(text)), steps(Document(restored.decode())))
        for boundary in ("Постусловия\n---------", "<h2>Постусловия</h2>"):
            with self.assertRaisesRegex(ValueError, "escapes"):
                apply_block(text.encode(), dict(block, after=fields + "\n\n" + boundary))

    def test_inventory_migration_and_resolution_use_original_coordinates(self):
        for text in (TEXT, "\ufeff" + TEXT.replace("\n", "\r\n")):
            index = CaseIndex(updated(text))
            case = index.case(CASE)
            self.assertEqual(case.errors, [])
            self.assertEqual(resolvable_evidence(text), case.steps)
            self.assertEqual(case.steps, {"invalid-page": [RULE, LIMIT, FAULT]})
            self.assertEqual(step_faults(index, LINK), {FAULT})
            self.assertEqual(list(case_migration.step_ids(text).values()), ["invalid-page"])
            self.assertEqual(case_migration.prepare(case, text.encode(), {})[0], text.encode())
            inventory = case_catalog.catalogue(index)
            self.assertFalse(inventory["issues"])
            self.assertFalse(inventory["inventory"]["without_step"])
            self.assertFalse(inventory["inventory"]["without_acceptance"])
            records = inventory["inventory"]["by_observation"]
            self.assertIn(RESPONSE, case_catalog.markdown(inventory))
            self.assertEqual(records[AUDIT]["depends_on"], ["response"])
            self.assertEqual(records[AUDIT]["refs"], [LIMIT])
            self.assertEqual(records[RESPONSE]["refs"], [RULE, FAULT])
            self.assertTrue(text.splitlines()[records[AUDIT]["line"] - 1].startswith("- audit"))
            self.assertEqual(clauses("nfr-demo", DATA[NFR]), {LIMIT: "deadline_s: 5"})

    def test_grammar_is_exclusive_visible_and_located(self):
        response, audit = TEXT.splitlines()[-2:]
        for token, value in (
            ("## Шаг invalid-page", "### Шаг invalid-page"), ("## Шаг invalid-page", "## Шаг invalid-page ##"),
            ("## Шаг invalid-page", "## Шаги выполнения\n\n## Шаг invalid-page"),
            ("Данные:", "Действие:"), ("Данные: page_size=150", "Данные: TODO"),
            ("\n\nДанные:", "\nДанные:"), (response, response + "\n" + response),
            (response, "> " + response), (response, "    " + response),
            (response, "<!-- " + response + " -->"), (response, "<span hidden>" + response + "</span>"),
            (response, "```\n" + response + "\n```"), (response, "- response: успешно -> " + FAULT),
            (response, "- response: [пример](link) -> " + FAULT), (response, response + "\n  второй исход"),
            (response, response.replace(" -> ", " → ")), (response, response + " -> " + FAULT),
            (audit, "## Постусловия\n\n## Шаг audit\n\n" + audit),
            (audit, "## Постусловия\n\n" + audit), (audit, "## Связи\n\n" + audit),
            (response, "## Постусловия\n\n" + response), (audit, "### Исход\n" + audit),
            ("от response", "от missing"), ("от response", "от response, response"),
            ("от response", "от audit"), ("response:", "response (зависит от audit):"),
            (FAULT, "FLT-003"), (FAULT, "tc-int-other#step"), (LIMIT, LIMIT + " затем ещё текст"),
            ("## Шаг invalid-page", "<div hidden>\n\n## Шаг invalid-page"),
            (audit, audit + "\n\n## Шаг invalid-page\n\n" + response),
        ):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, r"line |md-v1"):
                steps(Document(TEXT.replace(token, value)))
        for text in (TEXT.replace("md-v1", "json-v1"), TEXT.replace("md-v1", "md-v2"),
                     TEXT.replace("md-v1", "md-v1\nevidence: md-v1"), TEXT.replace("md-v1", "null")):
            with self.subTest(text=text[:130]), self.assertRaises(ValueError):
                resolvable_evidence(text + "\n## Шаги выполнения\n1. **Действие:** Старый шаг")

    def test_one_field_or_observation_per_line_with_exact_separators(self):
        response, audit = TEXT.splitlines()[-2:]
        for token, value in (
            ("Запросите список.", "Запросите список. Действие: Удалите список."),
            ("page_size=150", "page_size=150 Данные: page_size=0"),
            ("HTTP 403", "Отказ. - status: HTTP 403"),
            ("HTTP 403", "Отказ. - status (зависит от response): HTTP 403"),
            ("HTTP 403", "Отказ. - status:Код 403"),
            ("HTTP 403", "Отказ. -  status: Код 403"),
            ("HTTP 403", "Отказ. -\u2009status :Код 403"),
            ("HTTP 403", "Отказ.-status:Код 403"),
            ("HTTP 403", "Отказ. -  status (зависит от response) :Код 403"),
            ("Запросите список.", "Запросите списокДействие:Удалите список."),
            ("page_size=150", "page_size=150Данные:page_size=0"),
            ("HTTP 403", "Отказ. Данные: HTTP 403"),
            ("\n\nДанные:", "\n\n\nДанные:"), (response, "\n" + response), (audit, "\n" + audit),
            ("## Шаг invalid-page\n", "## Шаг invalid-page\n\n"),
        ):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "md-v1 line"):
                steps(Document(TEXT.replace(token, value)))
        # Both heading styles occur in the published examples and edit corpus.
        for gap in ("\n", "\n\n"):
            text = TEXT.replace("## Шаг invalid-page\n\n", "## Шаг invalid-page" + gap)
            self.assertEqual(len(steps(Document(text))[0].observations), 2)
        self.assertIn("x - y", steps(Document(TEXT.replace("page_size=150", "x - y < 1")))[0].data)

    def test_strict_deadlines_and_multiple_keys(self):
        nfr = DATA[NFR].decode()
        for value in ("0", "05", "-5", "5.0", "true", "5 с", "5\nПримечание", "5\ndeadline_s: 8"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "line"):
                deadlines(Document(nfr.replace("deadline_s: 5", "deadline_s: " + value)))
        body = nfr + "\n## НФТ NFR-AUDIT-02\n\ndeadline_s: 10\n"
        self.assertEqual(clauses("nfr-demo", body.encode())[LIMIT[:-1] + "2"], "deadline_s: 10")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            deadlines(Document(body.replace("AUDIT-02", "AUDIT-01")))
        with self.assertRaisesRegex(ValueError, "slug"):
            profile(nfr, "nfr-other")

    def test_only_previous_separators_can_be_repaired_without_erasing_obligations(self):
        for before in (TEXT.replace("\nДанные:", "\n\nДанные:"), TEXT.replace("\n- audit", "\n\n- audit"),
                       TEXT.replace("\n- response", "\n\n- response"), TEXT.replace("\nДействие:", "\n\nДействие:")):
            with self.subTest(text=before[-330:]):
                previous = updated(before)
                self.assertTrue(CaseIndex(previous).case(CASE).errors)
                self.assertFalse(check_changes(previous, DATA, ""))
                view = review.review(previous, DATA, CHECKS, "")
                self.assertFalse(view["errors"])
                self.assertFalse(view["review_required"])
                ledger = view["case_ledger"][CASE]
                self.assertEqual(ledger["before"], ledger["after"])
                self.assertEqual(ledger["before"]["steps"]["invalid-page"], [RULE, LIMIT, FAULT])
                revised = updated(TEXT.replace("HTTP 403", "HTTP 410"))
                self.assertEqual(set(review.review(previous, revised, CHECKS, "")["review_required"]), {RESPONSE, AUDIT})
                dropped = updated(TEXT.partition("\n- audit")[0].replace(", observability", "") + "\n")
                self.assertFalse(CaseIndex(dropped).case(CASE).errors)
                self.assertIn(LIMIT + ": lost the last test step", check_changes(previous, dropped, ""))
                self.assertTrue(check_changes(DATA, previous, ""))
        for bad in (TEXT.replace("\n\nДанные:", "\nДанные:"), TEXT.replace("- audit", "-  audit")):
            with self.subTest(bad=bad[-260:]), self.assertRaises(ValueError):
                review.review(updated(bad), DATA, CHECKS, "")

    def test_participant_visible_audit_history_and_internal_diagnostics_stay_distinct(self):
        path = "01-requirements/08-test-cases/tc-acc-list.md"
        source = DATA[path].decode()
        key = "tc-acc-list#limit/reason"
        for text, allowed in (
            ("В журнале аудита личного кабинета инициатор видит отказ", True),
            ("В личном кабинете инициатор видит в журнале аудита отказ", True),
            ("В журнале аудита, доступном клиенту, клиент видит отказ", True),
            ("В журнале аудита, недоступном клиенту, записан отказ", False),
            ("В журнале аудита, доступном клиенту, виден отказ. В метриках записан отказ", False),
            ("Пользователь видит в своём журнале аудита отказ", True),
            ("В доступном клиенту журнале аудита отображается отказ", True),
            ("В журнале аудита записан отказ", False),
            ("Во внутреннем журнале аудита инициатор видит отказ", False),
            ("В журнале аудита личного кабинета клиент видит отказ. В логах записан отказ", False),
        ):
            with self.subTest(text=text):
                new = {**DATA, path: source.replace("Инициатор видит отказ", text).encode()}
                issues = check_changes(DATA, new, "")
                checks = {"D1": plan.Check(("tc-acc-list#limit",), "блокер", "Запрос", "Отказ")}
                result = review.review(DATA, new, checks, "")
                self.assertEqual(not issues, allowed, issues)
                self.assertEqual(not result["errors"], allowed, result["errors"])
                self.assertIn(key, result["review_required"])

    def test_errors_identify_the_file_and_original_line_of_the_invalid_field(self):
        for value, number in (("0", 14), ("5.5", 14), ("5\n\ndeadline_s: 6", 16)):
            after = {**DATA, NFR: DATA[NFR].replace(b"deadline_s: 5", b"deadline_s: " + value.encode())}
            for read in (lambda: coverage_keys(DATA, after), lambda: CaseIndex(after).norms("nfr-demo")):
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, rf"{NFR}.*line {number}\b"):
                    read()
        for text, number in ((TEXT.replace("evidence: md-v1", '"evidence": md-v2'), 9),
                             (TEXT.replace("evidence: md-v1", "evidence: [md-v1"), 9),
                             (TEXT.replace("## Шаг invalid-page", "## шаг invalid-page")
                              .replace("Данные:", "**Данные:**"), 27),
                             (TEXT.replace("## Шаг invalid-page", "### Шаг invalid-page"), 27),
                             (TEXT.replace("slug: tc-int-demo", "slug: tc-int-other"), 3),
                             (TEXT.replace("evidence: md-v1", 'evidence: md-v1\n"evidence": md-v1'), 10),
                             (TEXT.replace("Данные: ", "Данные: Данные: "), 31)):
            after = updated("\ufeff" + text.replace("\n", "\r\n"))
            self.assertRegex(" ".join(check_changes(DATA, after, "")), rf"{CASE}.*line {number}\b")
            self.assertRegex(" ".join(check_step(after, LINK)), rf"{CASE}.*line {number}\b")
            with self.assertRaisesRegex(ValueError, rf"{CASE}.*line {number}\b"):
                review.review(DATA, after, CHECKS, "")
            with self.assertRaisesRegex(ValueError, rf"{CASE}.*line {number}\b"):
                case_ledger(CaseIndex(DATA), CaseIndex(after))

    @staticmethod
    def prepared_case():
        section = """## Шаг prepare

Действие: Подготовить данные.

Данные: N/A — чистый журнал

- ready: Журнал пуст. -> —

"""
        text = TEXT.replace("## Шаг invalid-page", section + "## Шаг invalid-page")
        text = text.replace("| invalid-page |", "| prepare | prepare | -> alg-page | Чистый журнал |\n| invalid-page |")
        return text

    def test_multiple_steps_supporting_step_and_multiple_owners(self):
        text = self.prepared_case() + "\n## Постусловия\n\nСбросить данные. -> alg-page#rule-10\n"
        index = CaseIndex({**updated(text), ALG: DATA[ALG] + b"\n10. Reset data.\n"})
        self.assertFalse(index.case(CASE).errors, index.case(CASE).errors)
        self.assertEqual(index.case(CASE).steps["prepare"], [])
        self.assertEqual(index.case(CASE).references, {FAULT, LIMIT, "alg-page#rule-9"})
        with self.assertRaisesRegex(ValueError, "supporting step"):
            step_faults(index, "tc-int-demo#prepare")
        with self.assertRaisesRegex(ValueError, "unknown dependencies"):
            steps(Document(text.replace("от response", "от ready")))

    def test_setup_is_input_to_a_selected_later_step_even_when_not_in_the_plan(self):
        text = self.prepared_case()
        baseline = updated(text)
        receipt = review.review(baseline, baseline, CHECKS, "")["revisions"]
        self.assertEqual(set(receipt), {RESPONSE, AUDIT})
        for old, new in (("Журнал пуст.", "Журнал содержит записи."), ("Чистый журнал", "Журнал с историей"),
                         ("Подготовить данные.", "Удалить записи."), ("чистый журнал", "данные сохранены")):
            with self.subTest(field=old):
                changed = updated(text.replace(old, new))
                delta = review.review(baseline, changed, CHECKS, "")
                self.assertFalse(delta["errors"])
                self.assertEqual(set(delta["review_required"]), {RESPONSE, AUDIT, "tc-int-demo#prepare/ready"})
                self.assertIn("context", delta["observations"][RESPONSE]["changes"])
                with self.assertRaisesRegex(ValueError, "invalid-page"):
                    review.published(changed, CHECKS, "", receipt)
        two = text.replace("- ready:", "- clean: Журнал доступен. -> —\n- ready:")
        reordered = text.replace("пуст. -> —", "пуст. -> —\n- clean: Журнал доступен. -> —")
        self.assertEqual(review.review(updated(two), updated(reordered), CHECKS, "")["review_required"], {})
        self.assertEqual(set(review.published(baseline, CHECKS, "", receipt)), {RESPONSE, AUDIT})

    def test_an_observing_step_cannot_become_setup_by_losing_its_own_basis(self):
        history = TEXT.replace("\n\n## Шаг invalid-page",
                               "\n| history | observe | -> nfr-demo/NFR-AUDIT-01 | Причина отказа |\n\n## Шаг invalid-page")
        history += ("\n## Шаг history\n\nДействие: Проверить причину.\n\nДанные: Номер запроса.\n\n"
                    "- event: В журнале аудита зарегистрирована причина отказа за 8 секунд. -> ")
        old = updated(history + LIMIT)
        self.assertFalse(CaseIndex(old).case(CASE).errors)
        wrong = CaseIndex(updated(history + RULE)).case(CASE)
        self.assertIn("history/event: diagnostic", " ".join(wrong.errors))
        for result in (history, history.replace("В журнале аудита зарегистрирована", "Видна")):
            changed = updated(result + "—")
            with self.subTest(result=result[-80:]):
                errors = CaseIndex(changed).case(CASE).errors
                self.assertIn("history", " ".join(errors))
                view = review.review(old, changed, CHECKS, "")
                self.assertIn("history", " ".join(view["errors"]))
                with self.assertRaisesRegex(ValueError, "history"):
                    review.published(changed, CHECKS, "", view["revisions"])

    def test_no_fallback_to_valid_legacy_or_independent_migration(self):
        old = TEXT.split("## Шаг invalid-page")[0].replace("evidence: md-v1\n", "") + """## Шаги выполнения

1. **Действие:** Проверить журнал <!-- step:invalid-page -->
   **Тестовые данные:** 150
   **Ожидаемый результат:** Отказ отражён в журнале. -> nfr-demo#NFR-AUDIT-01 -> tc-flt-validation/FLT-003
"""
        self.assertFalse(CaseIndex(updated(old)).case(CASE).errors)
        with self.assertRaisesRegex(ValueError, "cannot drop md-v1"):
            review.review(DATA, updated(old), CHECKS, "")
        prose = DATA[NFR].replace(b"evidence: md-v1\n", b"").split(b"## ")[0] + b"NFR-AUDIT-01: deadline_s: 5\n"
        self.assertEqual(clauses("nfr-demo", prose), clauses("nfr-demo", DATA[NFR]))
        with self.assertRaisesRegex(ValueError, "cannot drop md-v1"):
            review.review(DATA, {**DATA, NFR: prose}, CHECKS, "")
        unrelated = updated(TEXT.replace("md-v1", "md-v9"))
        self.assertFalse(review.review(unrelated, {**unrelated, "rules-foo.md": b"Note"}, {}, "")["review_required"])
        self.assertTrue(check_changes(DATA, updated(TEXT.replace("- audit", "> - audit")), ""))


class ObservationReviewTest(unittest.TestCase):
    def test_branching_dependencies_are_invariant_to_order_but_not_to_rebinding(self):
        # A separate graph, independent of the two-result review corpus.
        header = TEXT.split("- response:")[0]
        items = ("- request: Получен ответ. -> fn-list#AC-06",
                 "- log (зависит от request): Запись добавлена. -> nfr-demo#NFR-AUDIT-01",
                 "- reason (зависит от request): Указан размер. -> alg-page#rule-9",
                 "- match (зависит от reason, log): Причины совпали. -> tc-flt-validation/FLT-003")

        def view(lines):
            step, = steps(Document(header + "\n".join(lines)))
            return review.describe("tc-int-demo", step, str)

        original = view(items)
        for order in permutations(items):
            with self.subTest(order=order):
                result = review.compare(original, view(order))
                self.assertEqual(result["review_required"], {})
                self.assertFalse(result["errors"])
        for a, b in combinations(range(len(items)), 2):
            swapped = list(items)
            swapped[a] = items[a].partition(" -> ")[0] + " -> " + items[b].partition(" -> ")[2]
            swapped[b] = items[b].partition(" -> ")[0] + " -> " + items[a].partition(" -> ")[2]
            with self.subTest(swap=(a, b)):
                self.assertEqual(len(review.compare(original, view(swapped))["errors"]), 2)
        for i, impacted in enumerate(({"request", "log", "reason", "match"}, {"log", "match"},
                                      {"reason", "match"}, {"match"})):
            changed = list(items)
            changed[i] = items[i].replace(". -> ", " по запросу 42. -> ")
            delta = review.compare(original, view(changed))
            with self.subTest(changed=i):
                self.assertEqual(set(delta["review_required"]), {LINK + "/" + key for key in impacted})
                self.assertFalse(delta["errors"])

    def test_pointers_are_not_proof_and_free_prose_about_links_needs_a_decision(self):
        prefix = "---\ntype: function\nslug: fn-card\nfactory: demo\n---\n## Критерии приёмки\n"
        key = "fn-card#AC-01"
        path = "01-requirements/02-functions/fn-card.md"
        check = {"D1": plan.Check((key,), "блокер", "Перейдите по ссылке", "Цвет изменился")}
        for text in ("в меню становится красной.", "в документе становится красной.",
                     "в разделе 3 открывает карточку клиента.", "в документе «Заказы» открывает карточку.",
                     "в протоколе встречи от 12 мая, при нажатии открывает карточку клиента.",
                     "в разделе 3.2 документа «Заказы» видна только владельцу.",
                     "в разделе 3 (открывает карточку клиента).", "в разделе 3\n  открывает карточку клиента.",
                     "в документе. Результат: копия появляется у инициатора.",
                     "в карточке клиента меняет цвет на красный."):
            data = {path: (prefix + "- AC-01: Ссылка на AC-01 " + text).encode()}
            result = review.review(data, data, check, "")
            self.assertEqual(list(result["review_required"]), [key])
            self.assertIn(text.replace("\n  ", "\n"), result["acceptance_review"][key]["expect"])
            with self.assertRaisesRegex(ValueError, "AC-01"):
                plan.check_review("Подтверждено.", result["review_required"])
            with self.assertRaisesRegex(ValueError, "AC-01"):
                review.published(data, check, "", {})
        for text in ("[Архив](old.md)", "Ссылка на AC-01 в протоколе встречи от 12 мая, копия приложена.",
                     "Ссылка на AC-01 в протоколе заседания комиссии.",
                     "Ссылка на AC-01 в документе «Как ссылка открывает карточку».",
                     "Ссылка на AC-01 в протоколе встречи, стр. 3.",
                     "Ссылка на AC-01 в протоколе от 12 мая, копия хранится в архиве.",
                     "Ссылка на AC-01 в п. 3 протокола, который содержит список критериев.",
                     "Ссылка на AC-01 — раздел 3 протокола встречи от 12 мая.",
                     "Ссылка на AC-01 в п. 3 протокола встречи от 12 мая [копия доступна в архиве].",
                     "Ссылка на AC-01 согласно пункту 3 протокола.", "\n<div hidden>\n\nЕсть запись.\n\n</div>"):
            data = (prefix + "### AC-01\n" + text).encode()
            self.assertIsNotNone(definition_error(key, clauses("fn-card", data)[key]), text)
        self.assertEqual(clauses("fn-card", (prefix + "<div hidden>\n\n- AC-01: Ответ\n\n</div>").encode()), {})

    def test_hidden_tables_do_not_attest_success_and_run_links_are_not_observation_facts(self):
        hidden = RESULTS.replace("\n| ID", "\n\n<div hidden>\n\n| ID") + "\n</div>"
        for body in (hidden, RESULTS.replace("Оба исхода установлены", "<span hidden>Есть запись</span>")):
            with self.assertRaises(ValueError):
                plan.check_results(body, CHECKS)
        plan.check_results(RESULTS.replace("Оба исхода установлены", "[Протокол 12](run.md#step-2)"), CHECKS)
        with self.assertRaisesRegex(ValueError, "actual evidence"):
            plan.check_results(RESULTS + FACTS.replace("Отказ 403 из-за размера", "[Архив](old.md)"),
                               CHECKS, route="implementation", facts=review.review(DATA, SLOWER, CHECKS, "")["facts"])

    def test_comparisons_links_literals_and_line_breaks_are_not_hidden_markup(self):
        for data in ("page_size < 1", "x < 10 и y > 20"):
            with self.subTest(data=data):
                self.assertEqual(steps(Document(TEXT.replace("page_size=150", data)))[0].data, data)
        facts = review.review(DATA, SLOWER, CHECKS, "")["facts"]
        for text in ("Условия x < 10 и y > 20 выполнены.", "Причина указана, см. <https://example.org/run/42>",
                     "Ответ содержит `<status>OK</status>`", "Запрос выполнен, код 200.<br>Ответ сохранён."):
            with self.subTest(text=text):
                plan.check_results(RESULTS.replace("Оба исхода установлены", text), CHECKS)
                plan.check_results(RESULTS + FACTS.replace("Отказ 403 из-за размера", text),
                                   CHECKS, route="implementation", facts=facts)
        for text in ("<https://example.org/run/42>", "<br/>", "<span hidden>Получен ответ</span>",
                     'Результат<br style="display:none">записан', "<i>403</i>"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                plan.check_results(RESULTS + FACTS.replace("Отказ 403 из-за размера", text),
                                   CHECKS, route="implementation", facts=facts)

    def test_report_keeps_receipts_and_code_but_requires_a_fact_beyond_statuses(self):
        facts = review.review(DATA, DATA, CHECKS, "")["facts"]

        def fact(text):
            body = FACTS.replace("Отказ 403 из-за размера", text).replace("elapsed_s=6", "elapsed_s=4")
            plan.check_results(RESULTS + body, CHECKS, route="implementation", facts=facts)

        for text in ("[Успешно](runs/42.md)", "[OK](run.md#response)", "<https://example.org/run/42>"):
            with self.subTest(receipt=text):
                plan.check_results(RESULTS.replace("Оба исхода установлены", text), CHECKS)
                with self.assertRaisesRegex(ValueError, "actual evidence"):
                    fact(text)
        for text in ("`<status>OK</status>` получен", "`<status>403</status>`", "PASS<br/>Ответ 403",
                     '`<response code="403"/>`', "`<empty/>` получен", "Получен `<empty/>`",
                     "Заявка перешла в статус OPEN.", "SUCCESS<br>Получено 13 записей"):
            with self.subTest(literal=text):
                plan.check_results(RESULTS.replace("Оба исхода установлены", text), CHECKS)
                fact(text)
        for text in ("PASS<br>OK", "PASS<br /> **OK**", "OK, PASS", "OK<br>Успешно", "PASS; FAIL",
                     "PASS<br>ПРОЙДЕНО", "PASS<br>PASSED", "PASS<br>SUCCESS", "ОК, ПРОЙДЕН", "SUCCESS<br>FAILED",
                     '`<response code=/>`', '<response code="403"/>',
                     "PASS<br>OK<br/>[Протокол](run.md#42)", "OK и OK", "OK<br/>N/A", "`OK`. PASS"):
            with self.subTest(empty=text), self.assertRaisesRegex(ValueError, "actual evidence"):
                fact(text)
        for text in ("[Успешно]()", "Успешно", "`<факт>`", "<span hidden>Данные</span>[OK](run.md)"):
            with self.subTest(invalid=text), self.assertRaises(ValueError):
                plan.check_results(RESULTS.replace("Оба исхода установлены", text), CHECKS)

    def test_measurement_is_a_single_complete_decimal_literal(self):
        facts = review.review(DATA, DATA, CHECKS, "")["facts"]

        def verify(measurement):
            body = RESULTS + FACTS.replace("elapsed_s=6", "elapsed_s=" + measurement)
            plan.check_results(body, CHECKS, route="implementation", facts=facts)

        for value in ("0", "4,999", "5,000", "5.0.", "5,0, замер один", "5; запись найдена", "5. Причина верна.",
                      "4.25. 100% записей сохранены.", "4,25. 100% записей сохранены.", "4.25. 1-я запись создана.",
                      "4,25. 1‑й запрос.", "4.25. 100 % записей сохранены.",
                      "4.25. 1 запись по запросу 42.", "4,25. 1 запись", "4.25, 403 получен по запросу 42"):
            with self.subTest(value=value):
                verify(value)
        for value in ("5,9", "5.9", "5,000000000000000000001", "5,9.1", "5.0,9", "5, 9", "5,",
                      "5..9", "5e2", "5 с, elapsed_s=4", "5[,9](result.md)", "5,9 с", "5,9, факт",
                      "5. 9", "5 , 9", "5 . 9", "5[,0](result.md)", "5,\u00a09", "5,0. 9", "5.0 9 с",
                      "5.00001. 1 запись", "5,9, 403 получен", "5.0,<br>9", "5, 9%", "5.0. 9-0", "5.01. 1-я запись"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "elapsed_s"):
                verify(value)

    def test_html_break_is_a_boundary_between_outcomes(self):
        text = ("## Шаги выполнения\n1. **Действие:** Запрос. <!-- step:invalid-page -->\n"
                "   **Тестовые данные:** 150\n   **Ожидаемый результат:** ")
        self.assertEqual(resolvable_evidence(text + "успешно<br>корректно"), {})
        self.assertTrue(check_step({CASE: (text + "Отказ<h2>Пример</h2> -> " + FAULT).encode()}, LINK))
        value = text + "Отклонено.\n\n   | Отказ | -> " + FAULT + " |\n   |---|---|\n   | 403 | Проверено |\n"
        pending = set()
        self.assertEqual(resolvable_evidence(value, unassigned=pending), {})
        self.assertEqual(pending, {FAULT})
        linked = value.replace("-> " + FAULT, "Основание").replace("Проверено", "-> " + FAULT)
        self.assertEqual(resolvable_evidence(linked), {"invalid-page": [FAULT]})

    def test_move_preserves_both_pairs_even_when_forward_dependency(self):
        first, second = TEXT.splitlines()[-2:]
        moved = updated(TEXT.replace(first + "\n" + second, second + "\n" + first))
        result = review.review(DATA, moved, CHECKS, "")
        self.assertEqual(result["review_required"], {})
        self.assertEqual(result["errors"], [])
        pair = result["observations"][AUDIT]
        self.assertNotEqual(pair["before"]["line"], pair["after"]["line"])
        self.assertEqual(pair["before"]["revision"], pair["after"]["revision"])
        self.assertEqual(review.published(DATA, CHECKS, "", result["revisions"]), result["facts"])

    def test_swapping_or_moving_a_basis_cannot_hide_behind_the_step_union(self):
        first = steps(Document(TEXT))[0]
        swapped = TEXT.replace(FAULT, "TEMP").replace(LIMIT, FAULT).replace("TEMP", LIMIT)
        with self.assertRaisesRegex(ValueError, "supporting observations"):
            steps(Document(TEXT.replace(FAULT + " -> " + RULE, "—").replace(LIMIT, LIMIT + " -> " + FAULT)))
        moved = TEXT.replace(" -> " + RULE, "").replace(LIMIT, LIMIT + " -> " + RULE)
        for original, text in ((first, swapped), (first, moved)):
            second = steps(Document(text))[0]
            self.assertEqual(original.references, second.references)
            result = review.compare(review.describe("tc-int-demo", original, str),
                                    review.describe("tc-int-demo", second, str))
            self.assertIn("moved between existing observations", " ".join(result["errors"]))
            self.assertEqual(set(result["review_required"]), {RESPONSE, AUDIT})
        # Without the diagnostic keyword the structural check must still stop the swap.
        before = updated(TEXT.replace("В журнале", "В истории"))
        after = updated(swapped.replace("В журнале", "В истории"))
        self.assertTrue(review.review(before, after, CHECKS, "")["errors"])

    def test_changed_norm_only_invalidates_its_consumer(self):
        result = review.review(DATA, SLOWER, {}, "")
        self.assertEqual(set(result["review_required"]), {AUDIT})
        pair = result["observations"][AUDIT]
        self.assertEqual(pair["changes"], ["sources"])
        self.assertEqual(pair["before"]["sources"][LIMIT], {"deadline_s": 5})
        self.assertEqual(pair["after"]["sources"][LIMIT], {"deadline_s": 8})
        self.assertEqual(result["observations"][RESPONSE]["changes"], [])
        with self.assertRaisesRegex(ValueError, "audit"):
            review.published(DATA, CHECKS, "", result["revisions"])

    def test_source_only_edit_requires_checks_for_all_affected_cases_even_after_sync(self):
        path = CASE.replace("demo", "other")
        other = TEXT.replace("tc-int-demo", "tc-int-other").replace(" -> " + FAULT, "").encode()
        before, after = {**DATA, path: other}, {**SLOWER, path: other}
        link = "tc-int-other#invalid-page"
        changed = link + "/audit"
        for partial in (CHECKS, {**CHECKS, "O": plan.Check((link,), "наблюдение", "Сверить", "Отказ")}):
            view = review.review(before, after, partial, "")
            self.assertEqual(set(view["review_required"]), {AUDIT, changed})
            self.assertIn(changed, " ".join(view["errors"]))
            with self.assertRaisesRegex(ValueError, changed):
                review.published(after, partial, "", view["revisions"], view["full_cases"],
                                 required=view["review_required"])
        checks = {**CHECKS, "D2": plan.Check((link,), "важное", "Сверить", "Отказ")}
        view = review.review(before, after, checks, "")
        self.assertFalse(view["errors"])
        self.assertEqual(view["facts"][changed], {"deadlines": {LIMIT: 8}, "checks": ["D2"]})
        self.assertEqual(review.published(after, checks, "", view["revisions"], view["full_cases"],
                                          required=view["review_required"]), view["facts"])

    def test_cause_requires_review_of_dependents_even_if_status_and_addresses_match(self):
        for cause in ("отсутствия прав", "превышения допустимого размера страницы"):
            changed = updated(TEXT.replace("недопустимого размера страницы", cause))
            result = review.review(DATA, changed, CHECKS, "")
            self.assertEqual(result["errors"], [])
            self.assertEqual(set(result["review_required"]), {RESPONSE, AUDIT})
            self.assertEqual(result["observations"][RESPONSE]["changes"], ["expect"])
            self.assertEqual(result["observations"][AUDIT]["changes"], ["depends_on"])
            with self.assertRaisesRegex(ValueError, "audit"):
                review.published(changed, CHECKS, "", review.review(DATA, DATA, CHECKS, "")["revisions"])

    def test_indirect_source_action_and_data_are_in_the_revision(self):
        for path, old, new in ((ALG, "100", "120"), (MATRIX, "403", "401"),
                               (CASE, "правом чтения", "явно подтверждённым правом чтения"),
                               (CASE, "150", "160"), (CASE, "Запросите", "Откройте")):
            changed = {**DATA, path: DATA[path].replace(old.encode(), new.encode())}
            with self.subTest(path=path):
                self.assertEqual(set(review.review(DATA, changed, CHECKS, "")["review_required"]), {RESPONSE, AUDIT})

    def test_literal_change_invalidates_the_result_and_its_dependent_after_publication(self):
        for old, new in ((b"`client__id`", b"`clientid`"), (b"`10**2`", b"`102`")):
            with self.subTest(old=old):
                before = {**DATA, ALG: DATA[ALG].replace(b"100", old)}
                after = {**DATA, ALG: DATA[ALG].replace(b"100", new)}
                prior = review.review(before, before, CHECKS, "")["revisions"]
                changed = review.review(before, after, CHECKS, "")
                self.assertEqual(coverage_keys(before, after), [RULE])
                self.assertEqual(set(changed["review_required"]), {RESPONSE, AUDIT})
                self.assertEqual(changed["observations"][AUDIT]["changes"], ["depends_on"])
                with self.assertRaisesRegex(ValueError, "audit"):
                    review.published(after, CHECKS, "", prior)
                self.assertEqual(review.published(after, CHECKS, "", changed["revisions"]), changed["facts"])

    def test_change_via_catalog_only_is_discovered_without_a_direct_link(self):
        baseline = updated(TEXT.replace("-> alg-page/rule-9", "-> fn-list").replace(" -> " + RULE, ""))
        self.assertNotIn(b"alg-page", baseline[CASE])
        changed = {**baseline, ALG: DATA[ALG].replace(b"100", b"120")}
        result = review.review(baseline, changed, {}, "")
        self.assertEqual(set(result["review_required"]), {RESPONSE, AUDIT})
        self.assertFalse(result["errors"])
        owner_only = {"D": plan.Check(("alg-page",), "блокер", "Сверить", "Отказ")}
        errors = " ".join(review.review(baseline, changed, owner_only, "")["errors"])
        self.assertIn(AUDIT, errors)
        self.assertIn(RESPONSE, errors)

    def test_acceptance_profile_binds_participant_context_without_leaking_implementation(self):
        path = CaseIndex(DATA).source("tc-acc-list")
        link = "tc-acc-list#limit"
        checks = {"A": plan.Check((link,), "блокер", "Запросить", "Отказ")}
        text = DATA[path].decode()
        self.assertEqual(CaseIndex(DATA).case(path).errors, [])
        different = {**DATA, path: text.replace("инициатора есть", "инициатора отсутствует").encode()}
        review_data = review.review(DATA, different, checks, "")
        self.assertEqual(review_data["observations"][link + "/reason"]["changes"], ["context"])
        for technical in ("HTTP 403", "В журнале логов", "-> alg-page#rule-9", "Стенд ИФТ"):
            altered = {**DATA, path: text.replace("Инициатор видит отказ", technical).encode()}
            self.assertTrue(CaseIndex(altered).case(path).errors, technical)

    def test_new_results_need_a_check_at_the_external_step_address(self):
        before = {p: d for p, d in DATA.items() if p != CASE}
        for check in (plan.Check(("tc-int-demo",), "блокер", "Запросить", "Отказ"),
                      plan.Check((LINK,), "наблюдение", "Запросить", "Отказ")):
            result = review.review(before, DATA, {"Q1": check}, "")
            self.assertIn(RESPONSE, " ".join(result["errors"]))
        self.assertFalse(review.review(before, DATA, CHECKS, "")["errors"])

    def test_changed_observation_requires_an_exact_explained_review(self):
        required = review.review(DATA, SLOWER, CHECKS, "")["review_required"]
        row = f"| {AUDIT} | {required[AUDIT]} | PASS | Срок в норме допускает запись на шестой секунде. |"
        title = "## Вычитка оснований\n\n| Адрес | Редакция | Решение | Обоснование |\n|---|---|---|---|\n"
        plan.check_review(title + row, required)
        for wrong in ("", row.replace("PASS", "FAIL"), row + "\n" + row, row.replace(AUDIT, RESPONSE),
                      row.replace(required[AUDIT], "old"), row.rsplit("|", 2)[0] + "| TODO |",
                      row.rsplit("|", 2)[0] + "| [акт](url) |", "> " + row, "```\n" + row + "\n```"):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                plan.check_review(title + wrong, required)

    def test_each_fact_is_bound_to_step_check_route_and_current_deadline(self):
        facts = review.review(DATA, SLOWER, CHECKS, "")["facts"]

        def check(data, route="implementation", expected=facts):
            plan.check_results(RESULTS + data, CHECKS, facts=expected, route=route)

        check(FACTS)
        check(FACTS.replace("исполнение", "сверка").replace(", elapsed_s=6", ""), "spec-only")
        check(FACTS.replace("elapsed_s=6", "elapsed_s=8.00"))
        check(FACTS.replace("elapsed_s=6", "`elapsed_s=7.95`."))
        with self.assertRaisesRegex(ValueError, "elapsed_s"):
            check(FACTS, expected=review.review(DATA, DATA, CHECKS, "")["facts"])
        for wrong in ("", FACTS.replace("D1", "E2"), FACTS.replace("исполнение", "сверка"),
                      FACTS.replace(AUDIT, RESPONSE), FACTS.replace("PASS", "FAIL"),
                      FACTS.replace("elapsed_s=6", "elapsed_s=8.01"), FACTS.replace("elapsed_s=6", "измерено"),
                      FACTS.replace("elapsed_s=6", "elapsed_s=1, elapsed_s=10"),
                      FACTS.replace("elapsed_s=6", "[elapsed_s=1](run.md)"),
                      FACTS.replace("elapsed_s=6", "https://example.test/?elapsed_s=1"),
                      FACTS.replace("elapsed_s=6", "elapsed_s=1.5.9"),
                      FACTS.replace("В журнале та же причина", "TODO"), FACTS + FACTS):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                check(wrong)
