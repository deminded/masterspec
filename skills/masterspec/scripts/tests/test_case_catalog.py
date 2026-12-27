"""Portable case review, traceability, plan selection and command-line behaviour."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from case_catalog import catalogue, main, markdown
from case_index import CaseIndex, check_changes, operations, previous_evidence, read_snapshot
from case_model import mapping, parse_case, sections
from norm_coverage import TC_DIRS, check_coverage, check_step, coverage_keys
sys.path.pop(0)


EXAMPLE = SCRIPTS.parent / "examples/operational-envelope-factory"
PLAN = EXAMPLE.with_name("notification-plan.yaml")
ACCEPTANCE = TC_DIRS[0] + "tc-acc-send-notification.md"
MANUAL = "tc-int-channel-unavailable"
FAULT = TC_DIRS[1] + MANUAL + ".md"
CONTRACT = TC_DIRS[1] + "tc-int-notification-contract.md"
LOAD = TC_DIRS[1] + "tc-int-notification-load.md"
CHECKSUM = TC_DIRS[0] + "tc-acc-checksum.md"
PERFORMANCE = "nfr-notification#NFR-PERF-01"
CATALOG = TC_DIRS[1] + "tc-flt-send-notification.md"
FUNCTION = "01-requirements/02-functions/fn-send-notification.md"
NFR = "01-requirements/03-nfr/nfr-notification.md"
API = "02-specifications/04-apis/external/api-notification-channel.asyncapi.yaml"
KEY = "fn-send-notification#AC-02"


class CaseCatalogTests(unittest.TestCase):
    def test_wrapped_phrases_and_addresses_keep_the_last_obligation(self):
        phrase = "к концу окна множества совпадают. -> " + PERFORMANCE
        lost = self.edited(LOAD, phrase, "Множества совпадают.")
        expected = CaseIndex(self.data).case(LOAD).steps
        for result in ("Обработка 43 000 записей завершена\n   успешно. -> " + PERFORMANCE,
                       "Сверка завершилась\n   успешно.\n   Множества совпадают. -> " + PERFORMANCE,
                       *(f"Множества совпадают. {arrow}{space}{PERFORMANCE}"
                         for arrow in ("->", "→") for space in ("\u00a0", "\u202f", "\n   ", "&nbsp;"))):
            with self.subTest(result=result):
                old = self.edited(LOAD, phrase, result)
                index = CaseIndex(old)
                self.assertEqual(index.case(LOAD).errors, [])
                self.assertEqual(previous_evidence(index, LOAD), {"steps": expected, "unassigned": []})
                self.assertIn(PERFORMANCE + ": lost the last test step", check_changes(old, lost, ""))
                self.assertFalse(check_changes(old, self.data, ""))

    def test_malformed_classified_result_only_protects_the_old_visible_basis(self):
        phrase = "к концу окна множества совпадают. -> " + PERFORMANCE
        lost = self.edited(LOAD, phrase, "Множества совпадают.")
        before = self.edited(LOAD, phrase, "успешно. -> " + PERFORMANCE)
        index = CaseIndex(before)
        self.assertIn(PERFORMANCE, index.trace()["without_step"])
        self.assertIn(PERFORMANCE, previous_evidence(index, LOAD)["unassigned"])
        self.assertIn(PERFORMANCE + ": lost the last test step", check_changes(before, lost, ""))
        for suffix in (f"\n\n   ```\n   -> {PERFORMANCE}\n   ```",
                       f"\n\n## Постусловия\n-> {PERFORMANCE}", f"\n\n   <div hidden> -> {PERFORMANCE}</div>"):
            with self.subTest(suffix=suffix):
                source = self.edited(LOAD, phrase, "успешно.")
                source[LOAD] += suffix.encode()
                self.assertNotIn(PERFORMANCE, previous_evidence(CaseIndex(source), LOAD)["unassigned"])

    def test_unsectioned_legacy_result_cannot_disappear_or_supply_positive_coverage(self):
        body = ("# Очередь\n1. Сверьте события. <!-- step:drain -->\n"
                "   **Тестовые данные:** 100 событий\n"
                "   **Ожидаемый результат:** множества совпадают.\n\n"
                f"   | Окно | Основание |\n   |---|---|\n   | 30 минут | -> {PERFORMANCE} |\n")
        before = {**self.data, LOAD: body.encode()}
        self.assertIn(PERFORMANCE, CaseIndex(before).trace()["without_step"])
        self.assertFalse(check_changes(before, {**before, "notes.md": b"Independent"}, ""))
        self.assertFalse(check_changes(before, self.data, ""))
        for lost in (self.edited(LOAD, " -> " + PERFORMANCE, ""), {p: d for p, d in self.data.items() if p != LOAD}):
            self.assertIn(PERFORMANCE + ": lost the last test step", check_changes(before, lost, ""))

    def test_legacy_table_and_html_protect_the_last_obligation_locally(self):
        data = read_snapshot(EXAMPLE)
        reduced = data[LOAD].decode().replace("-> " + PERFORMANCE + " ", "")
        for extra in (f"   | Окно | Основание |\n   |---|---|\n   | 30 минут | -> {PERFORMANCE} |",
                      f"   <div>Окно 30 минут. -> {PERFORMANCE} </div>"):
            with self.subTest(extra=extra):
                old = {**data, LOAD: (reduced + "\n" + extra + "\n").encode()}
                case = CaseIndex(old).case(LOAD)
                self.assertEqual(case.errors, [])
                self.assertIn(PERFORMANCE, case.steps["drain"])
                self.assertEqual(check_changes(old, {**old, "notes.md": b"Independent"}, ""), [])
                after = {**old, LOAD: reduced.encode()}
                self.assertIn(PERFORMANCE + ": lost the last test step", check_changes(old, after, ""))
                other = LOAD.replace("-load.", "-second.")
                copy = data[LOAD].replace(b"-notification-load", b"-notification-second")
                self.assertEqual(check_changes({**old, other: copy}, {**after, other: copy}, ""), [])

    @classmethod
    def setUpClass(cls):
        cls.data = read_snapshot(EXAMPLE)
        cls.plan = mapping(PLAN.read_text(encoding="utf-8"))

    def edited(self, path, old, new):
        original = self.data[path].decode()
        self.assertIn(old, original)
        return {**self.data, path: original.replace(old, new).encode()}

    def query(self, *tags, plan=True, data=None, **options):
        return catalogue(CaseIndex(self.data if data is None else data),
                         plan=self.plan if plan is True else plan, tags=tags, **options)

    def test_inventory_starts_at_the_basis_and_resolves_points(self):
        report = self.query(plan=None)
        self.assertFalse(report["issues"])
        self.assertEqual((report["matched"], report["active"]), (13, 13))
        inventory = report["inventory"]
        self.assertEqual(len(inventory["by_source"]), 13)
        self.assertFalse(inventory["without_step"])
        self.assertFalse(inventory["without_acceptance"])
        self.assertEqual(inventory["by_source"]["tc-flt-send-notification/FLT-001"], [MANUAL + "#pending"])
        self.assertIn(MANUAL + "#diagnostic", inventory["by_source"]["nfr-notification#NFR-OBS-01"])
        target = "api-notification-channel/publishNotification"
        steps = [v for v in inventory["by_surface"][target] if v["step"].startswith(MANUAL)]
        self.assertEqual([v["role"] for v in steps], ["control", "restore"])
        self.assertEqual(self.query(surface=target)["matched"], 2)
        self.assertEqual(self.query(surface="api-notification-channel")["matched"], 3)
        self.assertIn("План не задан", markdown(report))
        self.assertFalse(any(path.startswith("03-") for path in self.data))

    def test_an_integration_step_does_not_close_missing_acceptance(self):
        after = {k: v for k, v in self.data.items() if not k.startswith(TC_DIRS[0])}
        report = self.query(data=after, plan=None)
        self.assertIn(KEY, report["inventory"]["without_acceptance"])
        self.assertNotIn(KEY, report["inventory"]["without_step"])
        self.assertIn("нет приёмочного шага", markdown(report))

    def test_inventory_and_step_resolution_share_setext_boundaries(self):
        source = self.data[CHECKSUM].decode()
        for header in ("Постусловия\n---", "Итог\n===", "После\nвыполнения\n---"):
            with self.subTest(header=header):
                text = source.replace("## Шаги выполнения", "## Шаги выполнения\n\n" + header + "\n")
                self.assertFalse(sections(text)["Шаги выполнения"])
                self.assertFalse(parse_case(CHECKSUM, text.encode()).steps)
                self.assertTrue(check_step({CHECKSUM: text.encode()}, "tc-acc-checksum#equal"))
        setext = source.replace("## Шаги выполнения", "Шаги выполнения\n---")
        self.assertEqual(parse_case(CHECKSUM, setext.encode()).steps, {"equal": ["fn-calculate-checksum#AC-01"]})
        with self.assertRaisesRegex(ValueError, "duplicate section"):
            sections(source + "\nШаги выполнения\n---\n")

    def test_unrelated_hidden_faults_do_not_change_case_sources_or_bindings(self):
        original = self.data[FAULT].decode()
        case = parse_case(FAULT, original.encode())
        extra = "-> tc-flt-other/FLT-999 в версии 4.1"
        for tail in (f' [архив](./old.md "{extra}")', f'\n\n   [архив]: ./old.md "{extra}"',
                     f"\n\n   <div><pre><code>{extra}</code></pre></div>"):
            with self.subTest(tail=tail):
                edited = parse_case(FAULT, (original.rstrip() + tail).encode())
                self.assertEqual(edited.sources, case.sources)
                self.assertEqual(edited.steps, case.steps)
                self.assertFalse(edited.errors)

    def test_acceptance_excludes_mechanics_but_allows_a_participant_audit(self):
        for phrase in ("-> scn-send-notification", "api-notification-channel", "Заглушку канала",
                       "Fidelity: synthetic", "Проверьте диагностический журнал", "HTTP 200",
                       "Проверьте логи", "Выполните SQL", "Запись в БД", "POST /jobs", "Внутренний журнал",
                       "На ИФТ", "curl localhost", "~~~sh\nrun\n~~~",
                       "## Поверхности", "## Ограничения воздействия"):
            with self.subTest(phrase=phrase):
                case = parse_case(ACCEPTANCE, self.data[ACCEPTANCE] + ("\n" + phrase).encode())
                self.assertTrue(case.errors)
        case = parse_case(ACCEPTANCE, self.data[ACCEPTANCE] + "\nКлиент видит журнал своих обращений.".encode())
        self.assertFalse(case.errors)

    def test_configuration_and_commands_stay_out_of_spec(self):
        for phrase in ("kubectl scale", "docker exec", "WireMock", "https://example.org",
                       "На стенде DEV", "SELECT id FROM jobs"):
            with self.subTest(phrase=phrase):
                case = parse_case(FAULT, self.data[FAULT] + ("\n" + phrase).encode())
                self.assertTrue(any("implementation" in error for error in case.errors))

    def test_profile_requires_one_stable_step_one_binding_and_unconditional_cleanup(self):
        for old, new, diagnostic in (
            ("step:pending", "step:isolate", "duplicate step"),
            ("<!-- step:pending -->", "", "stable step ID"),
            ("| pending | observe |", "| absent | observe |", "unknown or duplicate"),
            ("| pending | observe |", "| release | observe |", "duplicate surface"),
            ("| pending | observe |", "| pending | OPEN |", "expected role"),
            ("| release | restore |", "| release | observe |", "restore"),
            ("| release | restore | -> api-notification-channel/publishNotification",
             "| release | restore | -> scn-send-notification", "without paired restore"),
            ("| pending | observe |", "| pending | restore |", "come last"),
            ("| isolate | control |", "| isolate | prepare |", "needs explicit control"),
            ("- Остановка:", "- Причина:", "Остановка"),
            ("- techniques: [fault-injection]", "- techniques: [fault-injection, fault-injection]", "duplicate"),
            ("- impact: disruptive", "- impact: isolated\n- impact: destructive", "duplicate"),
            ("- scope: integration", "- scope: DEV", "invalid"),
            ("- objectives: [resilience, observability]", "- objectives: []", "invalid"),
            ("- path: fault", "- path: happy", "FLT reference disagree"),
            ("-> nfr-notification#NFR-OBS-01", "", "diagnostic assertion"),
            ("-> tc-flt-send-notification/FLT-001", "", "FLT reference disagree"),
            ("## Шаги выполнения", "## Шаги выполнения\n## Шаги выполнения", "duplicate section"),
            ("## Классификация", "## Классификация\n## Классификация", "duplicate section"),
        ):
            with self.subTest(old=old, new=new):
                after = self.edited(FAULT, old, new)
                self.assertIn(diagnostic, "\n".join(check_changes(self.data, after, "")))

    def test_resolved_result_not_reference_or_hidden_example(self):
        data = self.data[CONTRACT].decode()
        before = data.rsplit("**Ожидаемый результат:**", 1)[0] + "**Ожидаемый результат:** "
        for outcome in ("-> " + KEY, "TODO -> " + KEY, "<статус> -> " + KEY,
                        "всё работает корректно. -> " + KEY, "успешно -> " + KEY):
            with self.subTest(outcome=outcome):
                case = parse_case(CONTRACT, (before + outcome).encode())
                self.assertIn("not an observable result", " ".join(case.errors))
        case = parse_case(CONTRACT, (before + "принято <!-- -> " + KEY + " -->\n").encode())
        self.assertNotIn(KEY, case.references)
        data = self.edited(ACCEPTANCE, "-> " + KEY, "обработка завершена")
        self.assertIn("AC-02", " ".join(check_changes(self.data, data, "")))

    def test_code_sample_does_not_add_a_duplicate_step_or_owner_to_inventory(self):
        sample = ("## Шаги выполнения\n\n    1. **Действие:** Образец. <!-- step:equal -->\n"
                  "       **Тестовые данные:** 1.\n       **Ожидаемый результат:** Отказ. -> fn-absent#AC-01\n")
        data = self.edited(CHECKSUM, "## Шаги выполнения", sample)
        case = CaseIndex(data).case(CHECKSUM)
        self.assertEqual(case.errors, [])
        self.assertEqual(case.steps, {"equal": ["fn-calculate-checksum#AC-01"]})
        self.assertNotIn("fn-absent", case.sources)

    def test_local_criterion_id_does_not_substitute_for_another_function(self):
        path = TC_DIRS[0] + "tc-acc-checksum.md"
        original = self.data[path].decode().replace("criticality: low", "criticality: medium")
        other = "fn-send-notification#AC-01"
        qualified = "-> " + other + ", -> fn-calculate-checksum#AC-01"
        for claim in ("-> fn-send-notification, AC-01", qualified):
            with self.subTest(claim=claim):
                text = original.replace("-> fn-calculate-checksum, AC-01", claim)
                case = CaseIndex({**self.data, path: text.encode()}).case(path)
                self.assertEqual(case.errors, [other + ": acceptance claim without a step result"])
        both = original.replace("-> fn-calculate-checksum, AC-01", qualified)
        both = both.replace("равны. ->", "равны. -> " + other + " ->")
        self.assertFalse(CaseIndex({**self.data, path: both.encode()}).case(path).errors)

    def test_unfinished_criterion_stays_uncovered_despite_following_lines(self):
        first = "- AC-02: история отличает принятие от конечной доставки и отказа."
        for value in ("TODO", "OPEN", "\n  TBD", "placeholder"):
            with self.subTest(value=value):
                data = self.edited(FUNCTION, first, "- AC-02: " + value)
                report = self.query(data=data, plan=None)
                self.assertIn("incomplete acceptance criterion: " + KEY, " ".join(report["issues"]))
                self.assertIn(KEY, report["inventory"]["without_acceptance"])
                self.assertNotIn("fn-send-notification#AC-01", report["inventory"]["without_acceptance"])
        wrapped = self.edited(FUNCTION, first, first.replace(": ", ":\n  "))
        self.assertFalse(self.query(data=wrapped, plan=None)["issues"])

    def test_internal_fault_can_reference_a_requirement_without_an_external_call(self):
        body = self.data[FAULT].decode().replace("api-notification-channel/publishNotification",
                                               "cmp-notifications/cap-schedule")
        body = body.replace("-> tc-flt-send-notification/FLT-001 ", "")
        component = "02-specifications/01-components/cmp-notifications.md"
        data = {**self.data, FAULT: body.encode(), component: (
            "---\ntype: component\nslug: cmp-notifications\n---\n"
            "## Возможности\n### cap-schedule\nНазначить повтор.\n").encode()}
        self.assertFalse(CaseIndex(data).case(FAULT).errors)
        data[component] = data[component].replace(b"### cap-schedule", b"mention cap-schedule")
        self.assertIn("unresolved surface point", " ".join(CaseIndex(data).case(FAULT).errors))

    def test_incomplete_norms_do_not_turn_into_evidence(self):
        body = self.data[NFR].decode().split("- NFR-OBS-01.")[0]
        obs = "nfr-notification#NFR-OBS-01"
        for value in ("OPEN", "TODO", "...", "\x60DEFERRED\x60", "<заполнить>\n  Комментарий."):
            with self.subTest(value=value):
                data = {**self.data, NFR: (body + "- NFR-OBS-01. " + value + "\n").encode()}
                report = self.query(data=data, plan=None)
                self.assertEqual(report["inventory"]["by_source"][obs], [])
                self.assertIn(obs, " ".join(check_changes(self.data, data, "")))
        for folder, slug, kind, section, label, point in (
            ("02-specifications/03-algorithms", "alg-sample", "algorithm", "Правила", "7.", "rule-7"),
            ("02-specifications/02-scenarios", "scn-sample", "scenario", "Ветвления", "- В3.", "branch-3"),
            ("01-requirements/04-rules", "rules-sample", "rules", "Правила", "- R-01:", "R-01"),
        ):
            with self.subTest(kind=kind):
                path = f"{folder}/{slug}.md"
                key = slug + "#" + point
                data = self.edited(LOAD, "-> " + PERFORMANCE, "-> " + PERFORMANCE + " -> " + key)
                route = ("## Покрытие норм\n| " + key + " | tc-int-notification-load#drain | Ответ за 30 минут |\n")
                doc = f"---\ntype: {kind}\nslug: {slug}\n---\n## {section}\n{label} "
                data[path] = (doc + "OPEN\n").encode()
                self.assertIn(key, " ".join(check_coverage(self.data, data, route) +
                                            check_changes(self.data, data, route)))
                self.assertIn(key, self.query(data=data, plan=None)["inventory"]["without_step"])
                data[path] = (doc + "Проверить срок разбора очереди.\n").encode()
                self.assertFalse(check_changes(self.data, data, route))
                self.assertNotIn(key, self.query(data=data, plan=None)["inventory"]["without_step"])

    def test_ac_must_have_its_own_text(self):
        fn = "01-requirements/02-functions/fn-calculate-checksum.md"
        key = "fn-calculate-checksum#AC-01"
        header = self.data[fn].decode().split("- AC-01:")[0]
        for tail in ("\n- Примечание для редактора.", "\nПосторонний абзац.", "<заполнить>\n  Пояснение.",
                     "\n\n- См. описание расчёта.", "\n### Комментарий\nЧто-то ещё.",
                     "\n- Дано: один вход.\n- Тогда: OPEN"):
            with self.subTest(tail=tail):
                data = {**self.data, fn: (header + "- AC-01:" + tail).encode()}
                self.assertIn(key, self.query(data=data, plan=None)["inventory"]["without_acceptance"])
                self.assertIn(key, " ".join(check_changes(self.data, data, "")))
        for item in ("- AC-01:\n  Результат неизменен.", "### AC-01\nРезультат неизменен.",
                     "- AC-01:\n  - Дано: один вход.\n  - Тогда: одно значение."):
            self.assertFalse(check_changes(self.data, {**self.data, fn: (header + item).encode()}, ""))

    def test_feasible_fault_needs_an_outcome_and_source(self):
        key = "tc-flt-send-notification/FLT-001"
        result = "История показывает «ожидает повтора» и причину недоступности"
        source = "-> scn-send-notification"
        for outcome, basis in (("<!-- TC-TODO -->", "—"), ("...", source), (result, "—"),
                               (result, "-> scn-missing"), (result, "-> api-notification-channel/missing"),
                               (result, source + "#branch-99"), ("TODO", source), ("-> scn-send-notification", source)):
            with self.subTest(outcome=outcome, basis=basis):
                data = self.edited(CATALOG, result + " | " + source, outcome + " | " + basis)
                report = self.query(data=data, plan=None)
                self.assertEqual(report["inventory"]["by_source"][key], [])
                self.assertIn(key, " ".join(report["issues"]))
                self.assertIn(key, " ".join(check_changes(self.data, data, "")))
        for basis in ("-> api-notification-channel/publishNotification.", "→ scn-send-notification."):
            with self.subTest(basis=basis):
                data = self.edited(CATALOG, result + " | " + source, result + " | " + basis)
                self.assertFalse(check_changes(self.data, data, ""))
                self.assertEqual(self.query(data=data, plan=None)["inventory"]["by_source"][key],
                                 [MANUAL + "#pending"])

    def test_legacy_route_resolves_the_selected_api_operation_without_migrating_the_case(self):
        owner = API.removesuffix(".asyncapi.yaml") + ".md"
        basis = "-> api-notification-channel/publishNotification"
        data = self.edited(CATALOG, "-> scn-send-notification | feasible | -> " + MANUAL,
                           basis + " | feasible | -> " + MANUAL)
        before = {path: data[path] for path in (API, owner, CATALOG, FAULT, FUNCTION)}
        before[FAULT] = before[FAULT].replace("## Классификация".encode(), b"## Legacy")
        self.assertTrue(CaseIndex(before).case(FAULT).legacy)
        after = {**before, FUNCTION: before[FUNCTION].replace(b"- AC-02:", "- AC-02: Теперь".encode())}
        route = (f"## Покрытие норм\n| {KEY} | {MANUAL}#pending | История доступна. "
                 "| tc-flt-send-notification/FLT-001 |\n")
        self.assertEqual(check_coverage(before, after, route), [])
        for path, old, new, reason in (
            (API, b"operationId: publishNotification", b"operationId: other", "unresolved API operation"),
            (owner, b"factory: oe-example", b"factory: other", "foreign fault outcome source"),
            (owner, b"status: draft", b"status: deprecated", "retired or foreign"),
        ):
            with self.subTest(reason=reason):
                projected = {**after, path: before[path].replace(old, new)}
                self.assertIn(reason, " ".join(check_coverage(before, projected, route)))

    def test_step_rejects_marker_or_punctuation_after_removing_all_references(self):
        key = "fn-calculate-checksum#AC-01"
        address = "tc-acc-checksum#equal"
        for old, new in (("контрольные суммы равны.", "DEFERRED"), ("контрольные суммы равны.", "..."),
                         ("контрольные суммы равны.", "-> " + key + ","), ("контрольные суммы равны.", "…"),
                         ("Сравните результаты двух расчётов.", "\x60TODO\x60"),
                         ("последовательность байтов 1, 2, 3 в обоих расчётах.", "**OPEN**")):
            with self.subTest(old=old, new=new):
                data = self.edited(CHECKSUM, old, new)
                self.assertTrue(check_step(data, address))
                self.assertTrue(check_changes(self.data, data, ""))
                self.assertIn(key, self.query(data=data, plan=None)["inventory"]["without_step"])

    def test_step_transfer_uses_individually_resolvable_actions_in_a_damaged_case(self):
        source = "tc-acc-checksum#equal"
        renamed = self.edited(CHECKSUM, "step:equal", "step:same")
        route = f"## Перенос шагов\n| {source} | tc-acc-checksum#same | Ссылки сверены. |\n"
        for neighbour in ("2. Устаревший пункт.", "2. **Действие:** Старый шаг. <!-- step:broken -->"):
            before = self.edited(CHECKSUM, "## Постусловия", neighbour + "\n\n## Постусловия")
            with self.subTest(neighbour=neighbour):
                self.assertFalse(check_step(before, source))
                self.assertTrue(CaseIndex(before).case(CHECKSUM).errors)
                self.assertIn(source + ": missing consumer decision", " ".join(check_changes(before, renamed, "")))
                self.assertFalse(check_changes(before, self.data, ""))
                self.assertFalse(check_changes(before, renamed, route))

    def test_ambiguous_or_invalid_old_address_does_not_require_a_fictitious_transfer(self):
        source = "tc-acc-checksum#equal"
        for old, new in (("## Постусловия", "2. **Действие:** Дубль. <!-- step:equal -->\n## Постусловия"),
                         ("<!-- step:equal -->", "<!-- step:equal --> <!-- step:other -->"),
                         ("контрольные суммы равны.", "OPEN")):
            with self.subTest(new=new):
                before = self.edited(CHECKSUM, old, new)
                self.assertTrue(check_step(before, source))
                self.assertFalse(check_changes(before, self.edited(CHECKSUM, "step:equal", "step:same"), ""))

    def test_reference_tokens_are_checked_in_full_even_when_optional(self):
        for key in (KEY + ".1", KEY + "_extra", KEY + "/extra", KEY + "#extra", "Fn-send-notification#AC-02",
                    "fn-send-notification#", KEY + "-"):
            with self.subTest(key=key):
                data = self.edited(CONTRACT, KEY, key)
                case = CaseIndex(data).case(CONTRACT)
                self.assertIn("reference", " ".join(case.errors))
                self.assertNotIn(KEY, case.references)
                self.assertTrue(check_changes(self.data, data, ""))
        for suffix in (".", ",", ")", "!", "…"):
            self.assertFalse(check_changes(self.data, self.edited(CONTRACT, KEY, KEY + suffix), ""))
        self.assertFalse(check_changes(self.data, self.edited(CONTRACT, KEY, "\x60" + KEY + "\x60."), ""))

    def test_surface_point_requires_a_definition_and_explicit_conditions(self):
        data = self.edited(CONTRACT, "-> scn-send-notification |", "-> scn-send-notification/NFR-OBS-01 |")
        self.assertIn("unresolved surface point", " ".join(check_changes(self.data, data, "")))
        for path, old, new in ((FAULT, "Исходный режим группы G", "..."),
                               (FAULT, "Исходный режим группы G", "\x60TODO\x60"),
                               (CONTRACT, "-> scn-send-notification |", "-> scn-send-notification/NFR-OBS-01 |")):
            with self.subTest(new=new):
                data = self.edited(path, old, new)
                plan = deepcopy(self.plan)
                case = CaseIndex(data).case(path)
                for row in plan["variants"]:
                    if row["case"] == case.slug:
                        row["revision"] = case.revision
                self.assertNotIn(case.slug, [c["slug"] for c in self.query("ready", plan=plan, data=data)["cases"]])
                self.assertTrue(check_changes(self.data, data, ""))

    def test_surface_points_resolve_at_the_owner_once(self):
        source = "02-specifications/02-scenarios/scn-send-notification.md"
        target = "scn-send-notification/submission"
        data = self.edited(CONTRACT, "-> scn-send-notification |", "-> " + target + " |")
        for heading in ("### submission", "### **submission** — приём", "### `submission`. Приём"):
            explicit = {**data, source: data[source] + ("\n" + heading + "\nВход принят.\n").encode()}
            self.assertFalse(check_changes(self.data, explicit, ""))
            explicit[source] += b"\n### submission\n"
            self.assertIn("unresolved surface point", " ".join(check_changes(self.data, explicit, "")))
        for text in ("Описание submission", "### submission.extra", "~~~\n### submission\n~~~",
                     "<!--\n### submission\n-->"):
            missing = {**data, source: data[source] + ("\n" + text + "\n").encode()}
            self.assertIn("unresolved surface point", " ".join(check_changes(self.data, missing, "")))

    def test_invalid_claims_and_malformed_steps_cannot_be_hidden_by_another_valid_step(self):
        for path, old, new, error in (
            (ACCEPTANCE, "2. **Действие:**", "2. Другой шаг:", "unrecognized numbered step"),
            (ACCEPTANCE, "step:received -->", "step:received --> <!-- step:BAD -->", "malformed step marker"),
            (ACCEPTANCE, "**Тестовые данные:**", "**Тестовые данные:** повтор **Тестовые данные:**", "exactly once"),
            (FUNCTION, "- AC-01:", "- AC-01: Другая норма.\n- AC-01:", "ambiguous clause"),
            (CATALOG, "| feasible |", "| infeasible |", "with a reason"),
            (CATALOG, "FLT-001", "FLT-002", "duplicate or malformed"),
        ):
            with self.subTest(path=path, old=old):
                after = self.edited(path, old, new)
                self.assertIn(error, "\n".join(check_changes(self.data, after, "")))

    def test_stale_basis_breaks_linked_cases_without_gating_unrelated_legacy(self):
        legacy = self.edited(ACCEPTANCE, "## Классификация", "## Старый раздел")
        self.assertTrue(check_changes(self.data, legacy, ""))
        self.assertEqual(check_changes(legacy, {**legacy, "00-glossary.md": b"one"}, ""), [])
        for path, old, new, error in (
            (FUNCTION, "AC-02:", "AC-22:", "unresolved clause"),
            (FUNCTION, "status: draft", "status: deprecated", "retired source"),
            (FUNCTION, "criticality: medium", "criticality: high", "criticality below"),
            (NFR, "NFR-OBS-01.", "NFR-OBS-02.", "unresolved surface point"),
            (API, "operationId: publishNotification", "operationId: other", "unresolved API operation"),
            (CATALOG, "-> " + MANUAL, "-> tc-int-unknown", "tc-int-unknown"),
            (FAULT, "factory: oe-example", "factory: other", "foreign source"),
            (CONTRACT, "-> " + KEY, "-> fn-absent#AC-01", "missing or ambiguous owner"),
            (CONTRACT, "/consumeDeliveryReceipt", "/absent", "unresolved API operation"),
        ):
            with self.subTest(path=path, old=old):
                after = self.edited(path, old, new)
                self.assertIn(error, "\n".join(check_changes(self.data, after, "")))
        after = dict(self.data)
        del after[FAULT]
        self.assertIn(MANUAL, "\n".join(check_changes(self.data, after, "")))
        self.assertIn("tc-flt-send-notification/FLT-001", self.query(plan=None, data=after)["inventory"]["without_step"])

    def test_named_route_must_match_the_actual_step(self):
        row = "## Покрытие норм\n| " + KEY + " | " + MANUAL + "#pending | статус виден |\n"
        self.assertFalse(check_changes(self.data, self.data, row))
        self.assertIn("expected ->", " ".join(check_changes(self.data, self.data, row.replace("#pending", "#submit"))))
        ref = "tc-flt-send-notification/FLT-001"
        row = row.rstrip() + " " + ref + " |\n"
        self.assertFalse(check_changes(self.data, self.data, row))
        moved = self.edited(FAULT, "-> " + ref + " -> " + KEY, "-> " + KEY)
        moved[FAULT] = moved[FAULT].replace("N2 принята.".encode(), ("N2 принята. -> " + ref).encode())
        self.assertIn("expected -> " + ref, " ".join(check_changes(self.data, moved, row)))
        after = self.edited(NFR, "ровно одна", "хотя бы одна")
        self.assertEqual(coverage_keys(self.data, after), ["nfr-notification#NFR-OBS-01"])

    def test_old_cases_visible_without_counting_as_step_coverage(self):
        old = self.edited(FAULT, "## Классификация", "## Архив")
        report = self.query("legacy", data=old)
        self.assertEqual(report["matched"], 1)
        self.assertIn("tc-flt-send-notification/FLT-001", report["inventory"]["without_step"])
        self.assertTrue(all(v["readiness"] != "ready" for v in report["cases"][0]["variants"]))
        retired = self.edited(ACCEPTANCE, "status: draft", "status: deprecated")
        self.assertEqual(self.query(data=retired, plan=None)["matched"], 12)
        self.assertEqual(self.query(data=retired, plan=None, include_deprecated=True)["matched"], 13)
        with self.assertRaises(ValueError):
            self.query(data=retired)

    def test_filters_match_one_execution_variant_and_one_case(self):
        tags = ("критический", "регресс", "интеграционный", "ручной", "ИФТ", "blocked")
        report = self.query(*tags)
        self.assertEqual(report["matched"], 1)
        self.assertEqual(report["cases"][0]["slug"], MANUAL)
        row, = report["cases"][0]["variants"]
        self.assertEqual(row["stand"], "ИФТ")
        self.assertIn("release", " ".join(row["blockers"]))
        self.assertIn("explicit permit required", row["blockers"])
        self.assertIn("tc-acc-checksum", report["without_variant"])
        records = report["inventory"]["by_surface"]["api-notification-channel/publishNotification"]
        confirmations = {s["step"]: v["confirmation"] for s in records for v in s["variants"]
                         if s["step"].startswith(MANUAL) and v["stand"] == "ИФТ"}
        self.assertEqual(confirmations, {MANUAL + "#isolate": "confirmed", MANUAL + "#release": "missing"})
        for tags in (("ИФТ", "automated"), ("АТ", "manual"), ("НТ", "critical"),
                     ("ИФТ", "manual", "ready"), ("DEV", "ИФТ")):
            with self.subTest(tags=tags):
                self.assertEqual(self.query(*tags)["matched"], 0)
        self.assertEqual(self.query("НТ", "inapplicable")["matched"], 1)
        self.assertEqual(self.query("ИФТ", "unassessed")["matched"], 1)
        self.assertEqual(self.query("load", "NT", "assisted", "ready")["matched"], 1)
        self.assertEqual(self.query("контрактный", "suite:smoke", "DEV")["matched"], 1)
        self.assertEqual(self.query("сквозной", "функциональный")["matched"], 2)
        self.assertEqual(self.query("приёмочный", "сквозной", "happy-path")["matched"], 1)
        self.assertEqual(self.query("нфт", "наблюдаемость", "сбой", "tc-int")["matched"], 2)
        self.assertEqual(self.query("нфт", "функциональный", "восстановление")["matched"], 1)
        self.assertEqual(self.query("негативный")["matched"], 3)
        self.assertEqual(self.query("регресс", plan=None)["matched"], 0)
        self.assertEqual(self.query("нагрузочный", plan=None)["matched"], 1)
        self.assertEqual(self.query("manual", plan=None)["matched"], 0)
        with self.assertRaisesRegex(ValueError, "unknown tag"):
            self.query("typo")

    def test_ready_depends_on_revision_purpose_and_permissions(self):
        self.assertEqual(self.query("DEV", "ready", purpose="representative")["matched"], 0)
        self.assertEqual(self.query("DEV", "ready")["matched"], 3)
        self.assertEqual(self.query("AT", "ready", purpose="representative")["matched"], 1)
        changed = self.edited(FAULT, "impact: disruptive", "impact: destructive")
        picked = self.query("деструктивный", "АТ", data=changed)["cases"][0]
        self.assertIn("missing or stale case revision", picked["variants"][0]["blockers"])
        plan = deepcopy(self.plan)
        row = next(item for item in plan["variants"] if item["stand"] == "АТ")
        row.update(permit=False, revision=picked["revision"])
        self.assertEqual(self.query("АТ", "ready", data=changed, plan=plan)["matched"], 0)
        row.update(permit=True)
        self.assertEqual(self.query("АТ", "ready", data=changed, plan=plan)["matched"], 1)
        row["confirmed_steps"].append("obsolete")
        self.assertEqual(self.query("АТ", "ready", data=changed, plan=plan)["matched"], 0)

    def test_invalid_criticality_cannot_impersonate_a_plan_tag(self):
        edited = self.edited(FAULT, "criticality: high", "criticality: manual")
        self.assertEqual(self.query("ручной", "АТ", data=edited)["matched"], 0)
        for value in ("manual", "automated", "ready", "blocked", "applicable", "smoke", "regression",
                      "suite:extra", "DEV", "ИФТ", "destructive", "critical"):
            with self.subTest(value=value):
                data = self.edited(FAULT, "criticality: high", "criticality: " + value)
                case = self.query("invalid", plan=None, data=data)["cases"][0]
                self.assertIn("missing or invalid criticality", case["errors"])
                self.assertNotIn(value, case["tags"])
                self.assertNotIn(MANUAL, [c["slug"] for c in self.query(value, plan=None, data=data)["cases"]])

    def test_surface_confirmation_and_reason_are_independent_blockers(self):
        changed = self.edited(FAULT, "Исходный режим группы G", "Режим группы G до пробы")
        report = self.query(data=changed)
        records = report["inventory"]["by_surface"]["api-notification-channel/publishNotification"]
        statuses = [v["confirmation"] for item in records if item["step"] == MANUAL + "#isolate"
                    for v in item["variants"] if v["stand"] == "АТ"]
        self.assertEqual(statuses, ["unverified"])
        plan = deepcopy(self.plan)
        row = next(item for item in plan["variants"] if item["stand"] == "АТ")
        self.assertEqual(self.query("АТ", "ready", plan=plan)["matched"], 1)
        row["reason"] = "Закрыто окно испытаний"
        self.assertEqual(self.query("АТ", "ready", plan=plan)["matched"], 0)
        self.assertEqual(self.query("АТ", "blocked", plan=plan)["cases"][0]["variants"][0]["blockers"],
                         [row["reason"]])

    def test_a_valid_step_in_a_broken_case_still_protects_its_evidence(self):
        lost = self.edited(LOAD, " -> " + PERFORMANCE, "")
        elsewhere = self.edited(CONTRACT, "-> " + KEY, "-> " + KEY + " -> " + PERFORMANCE)
        for old, new in (("20 000 заданий CRM", "После tc-flt-send-notification/FLT-001: 20 000 заданий CRM"),
                         ("step:backlog", "step:peak"), ("1. **Действие:**", "1. **Проверка:**")):
            with self.subTest(old=old):
                before = self.edited(LOAD, old, new)
                self.assertTrue(CaseIndex(before).case(LOAD).errors)
                self.assertIn(PERFORMANCE + ": lost the last test step", check_changes(before, lost, ""))
                self.assertFalse(check_changes(before, self.data, ""))
                self.assertFalse(check_changes(before, {**lost, CONTRACT: elsewhere[CONTRACT]}, ""))
        ambiguous = self.edited(LOAD, "step:backlog", "step:drain")
        self.assertFalse(check_changes(ambiguous, lost, ""))

    def test_lost_last_evidence_is_distinct_from_existing_gaps_and_removed_norms(self):
        lost = self.edited(LOAD, " -> " + PERFORMANCE, "")
        self.assertIn(PERFORMANCE, self.query(plan=None, data=lost)["inventory"]["without_step"])
        self.assertIn(PERFORMANCE, " ".join(check_changes(self.data, lost, "")))
        # A long-standing gap elsewhere must not turn a new change into a full migration.
        self.assertFalse(check_changes(lost, {**lost, CHECKSUM: lost[CHECKSUM] + b"\n"}, ""))
        elsewhere = self.edited(CONTRACT, "-> " + KEY, "-> " + KEY + " -> " + PERFORMANCE)
        self.assertFalse(check_changes(self.data, {**lost, CONTRACT: elsewhere[CONTRACT]}, ""))
        without_norm = dict(lost)
        body = self.data[NFR].decode()
        without_norm[NFR] = (body[:body.index("## Производительность")] +
                             body[body.index("## Трассируемость"):]).encode()
        self.assertFalse(check_changes(self.data, without_norm, ""))
        # Two acceptance cases cover AC-02. Withdrawing the first leaves
        # acceptance intact. Withdrawing the second only leaves integrations.
        single = dict(self.data)
        del single[TC_DIRS[0] + "tc-acc-notification-retry.md"]
        self.assertNotIn(KEY, self.query(data=single, plan=None)["inventory"]["without_acceptance"])
        self.assertNotIn(KEY, " ".join(check_changes(self.data, single, "")))
        for retired in (False, True):
            with self.subTest(retired=retired):
                after = dict(single)
                if retired:
                    after[ACCEPTANCE] = after[ACCEPTANCE].replace(b"status: draft", b"status: deprecated")
                else:
                    del after[ACCEPTANCE]
                self.assertNotIn(KEY, self.query(data=after, plan=None)["inventory"]["without_step"])
                self.assertIn(KEY, self.query(data=after, plan=None)["inventory"]["without_acceptance"])
                error = " ".join(check_changes(single, after, ""))
                self.assertIn(KEY, error)
                self.assertIn("acceptance", error)

    def test_address_change_requires_an_explicit_consumer_decision(self):
        old = "tc-acc-checksum#equal"
        new = "tc-acc-checksum#same"
        renamed = self.edited(CHECKSUM, "step:equal", "step:same")
        route = ("## Перенос шагов\n| Старый шаг | Новый шаг | Сверка потребителей |\n|---|---|---|\n"
                 f"| {old} | {new} | Внешних ссылок нет, план обновлён. |\n")
        self.assertIn(old, " ".join(check_changes(self.data, renamed, "")))
        self.assertFalse(check_changes(self.data, renamed, route))
        self.assertFalse(check_changes(self.data, renamed, route.replace(new, "removed")))
        for bad in (route.replace(new, old), route.replace(new, "tc-int-missing#id"),
                    route.replace("#same", "#unknown"), route.replace("Внешних ссылок нет, план обновлён.", "OPEN"),
                    route + route, route.replace("Перенос шагов", "Примечания")):
            with self.subTest(bad=bad):
                self.assertIn(old, " ".join(check_changes(self.data, renamed, bad)))
        self.assertIn(old, " ".join(check_changes(self.data, self.data, route)))
        # A disposition is not an exemption from coverage requirements.
        gone = dict(self.data)
        del gone[CHECKSUM]
        self.assertIn("fn-calculate-checksum#AC-01", " ".join(
            check_changes(self.data, gone, route.replace(new, "removed"))))

    def test_malformed_plans_never_become_ready(self):
        for patch in ({"case": "tc-int-absent"}, {"stand": "PROD"}, {"permit": "false"},
                      {"mode": "guess"}, {"applicability": "yes"}, {"fidelity": ["stub"]},
                      {"confirmed_steps": ["x", "x"]}, {"applicability": "inapplicable"},
                      {"unsupported": True}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                plan = deepcopy(self.plan)
                plan["variants"][0].update(patch)
                self.query(plan=plan)
        for patch in ({"factory": "other"}, {"version": True}, {"suites": {"smoke": ["absent"]}},
                      {"variants": [self.plan["variants"][0]] * 2}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                self.query(plan={**self.plan, **patch})
        with self.assertRaisesRegex(ValueError, "unique"):
            mapping("version: 1\nversion: 2")

    def test_operations_are_not_found_in_examples_or_arbitrary_properties(self):
        document = {"openapi": "3.1.0", "paths": {"/x": {"get": {"operationId": "getX"}}},
                    "examples": [{"operationId": "notAnOperation"}]}
        self.assertEqual(list(operations(document)), ["getX"])
        self.assertEqual(list(operations({"asyncapi": "3.0.0", "operations": {"send": {}}})), ["send"])
        self.assertEqual(list(operations({"openapi": "3.0.0", "paths": []})), [])
        numeric = mapping("openapi: 3.1.0\npaths: {/jobs: {get: {operationId: on, responses: {200: {}}}}}",
                          contract=True)
        self.assertEqual(list(operations(numeric)), ["on"])

    def test_markdown_explains_blockers_and_separates_the_inventory_from_the_selection(self):
        output = markdown(self.query("регресс", "ИФТ", "ручной"))
        for text in ("Отобрано 1.", "Активных в фабрике 13.", "Недоступность публикации",
                     "не подтверждены шаги release", "нет допуска", "нет подтверждения (channel-owner)",
                     "Оснований без шага — 0 из 13.", "Критериев без приёмочного шага — 0."):
            self.assertIn(text, output)

    def test_cli_handles_layer_boundaries_status_and_empty_inputs(self):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main([str(EXAMPLE), "--layer", "req", "--strict", "--tag", "критический"]), 0)
        report = json.loads(out.getvalue())
        self.assertEqual(report["active"], 5)
        self.assertFalse(report["inventory"]["by_surface"])
        with tempfile.TemporaryDirectory() as tmp:
            with redirect_stderr(io.StringIO()) as err:
                self.assertEqual(main([tmp, "--strict"]), 2)
            self.assertIn("no specifications", err.getvalue())
            path = Path(tmp) / ACCEPTANCE
            path.parent.mkdir(parents=True)
            path.write_bytes(self.data[ACCEPTANCE])
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main([tmp, "--strict"]), 1)
                self.assertEqual(main([tmp]), 0)


if __name__ == "__main__":
    unittest.main()
