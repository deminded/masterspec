"""Exercise route and code coverage at the same PASS gates used by the skills."""
import importlib.util
import json
from pathlib import Path
import shutil
import unittest

import yaml


spec = importlib.util.spec_from_file_location("route_fixture", Path(__file__).with_name("test_workflow_v4.py"))
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)
ALG = "02-specifications/03-algorithms/alg-request-validation.md"
TC = "02-specifications/08-test-cases/tc-int-request-validation.md"
STEP = """1. **Действие:** Запросите список. <!-- step:bad-size -->
   **Тестовые данные:** заголовок page_size=150
   **Ожидаемый результат:** обработчик отвечает 403. -> alg-request-validation#rule-7
"""


class MigrationReviewTests(unittest.TestCase):
    def test_repairing_one_step_cannot_hide_loss_of_another_steps_last_nfr(self):
        from change_projection import section_range

        c = fixtures.WorkflowTest()
        self.addCleanup(c.doCleanups)
        c.fixture(open_release=False)
        example = Path(__file__).resolve().parents[2] / "examples/operational-envelope-factory"
        for layer in ("01-requirements", "02-specifications"):
            shutil.copytree(example / layer, c.specs / layer, dirs_exist_ok=True)
        slug = "tc-int-notification-load"
        target = f"02-specifications/08-test-cases/{slug}.md"
        source = c.specs / target
        text = source.read_text(encoding="utf-8")
        nfr = "nfr-notification#NFR-PERF-01"
        start, end, _ = section_range(text, "## Шаги выполнения")
        body = "\n".join(text.splitlines()[start:end]).strip("\n")
        self.assertIn(" -> " + nfr, body)
        damaged = text.replace("20 000 заданий CRM", "После tc-flt-send-notification/FLT-001: 20 000 заданий CRM")
        self.assertNotEqual(damaged, text)
        c.write(source, damaged)
        c.commit("Existing invalid backlog and valid drain")
        fixtures.flow.release.start(c.root, "one")
        c.commit("Open first release")
        fixtures.flow.release.feature(c.root, "send")
        c.staged()
        draft = c.change / "change.md"
        template = (draft.read_text(encoding="utf-8").replace(fixtures.TARGET, target)
                    .replace("function | fn-send", "test-integration | " + slug)
                    .replace("## Delivery", "## Шаги выполнения"))
        c.write(draft, template.replace("\nSent\n", "\n" + body.replace(" -> " + nfr, "") + "\n"))
        c.write_route(slug)
        c.start_review()
        c.write_review()
        for args in (("coverage", "--test-plan"), ("record", "review")):
            with self.subTest(args=args):
                result = c.cli(*args, ok=False)
                self.assertIn(nfr + ": lost the last test step", str(result))
        c.write(draft, template.replace("\nSent\n", "\n" + body + "\n"))
        c.write_route(slug)
        self.assertEqual(c.cli("coverage", "--test-plan")["errors"], [])
        self.assertEqual(source.read_text(encoding="utf-8"), damaged)

    def test_only_changing_a_case_cannot_drop_its_last_evidence_or_hide_a_bad_step(self):
        from change_projection import section_range

        c = fixtures.WorkflowTest()
        self.addCleanup(c.doCleanups)
        c.fixture(open_release=False)
        example = Path(__file__).resolve().parents[2] / "examples/operational-envelope-factory"
        for layer in ("01-requirements", "02-specifications"):
            shutil.copytree(example / layer, c.specs / layer, dirs_exist_ok=True)
        c.commit("Existing case links")
        fixtures.flow.release.start(c.root, "one")
        c.commit("Open first release")
        fixtures.flow.release.feature(c.root, "send")
        c.staged()
        draft = c.change / "change.md"
        template = draft.read_text(encoding="utf-8")
        acc = "tc-acc-checksum"
        load = "tc-int-notification-load"
        contract = "tc-int-notification-contract"
        key = "fn-calculate-checksum#AC-01"
        nfr = "nfr-notification#NFR-PERF-01"

        def propose(slug, old, new):
            layer = "01-requirements" if slug == acc else "02-specifications"
            kind = "test-acceptance" if slug == acc else "test-integration"
            target = f"{layer}/08-test-cases/{slug}.md"
            text = (c.specs / target).read_text(encoding="utf-8")
            section = "## Поверхности" if slug == contract else "## Шаги выполнения"
            start, end, _ = section_range(text, section)
            body = "\n".join(text.splitlines()[start:end]).strip("\n")
            self.assertIn(old, body)
            c.write(draft, template.replace(fixtures.TARGET, target)
                    .replace("function | fn-send", kind + " | " + slug)
                    .replace("## Delivery", section)
                    .replace("\nSent\n", "\n" + body.replace(old, new) + "\n"))
            return target, text, c.write_route(slug)

        for slug, old, new, diagnostic in (
            (load, " -> " + nfr, "", nfr),
            (load, nfr, "NFR-notification#NFR-PERF-01", "reference"),
            (acc, key, key + ".1", "reference"),
            (acc, "контрольные суммы равны.", "DEFERRED", "result"),
            (acc, "контрольные суммы равны.", "-> " + key + ",", "result"),
            (contract, "-> scn-send-notification |", "-> scn-send-notification/NFR-OBS-01 |",
             "unresolved surface point"),
            (acc, "step:equal", "step:same", acc + "#equal"),
        ):
            with self.subTest(slug=slug, new=new):
                target, text, _ = propose(slug, old, new)
                result = c.cli("coverage", ok=False)
                self.assertEqual(result["clauses"], [])
                self.assertIn(diagnostic, " ".join(result["errors"]))
                c.start_review()
                c.write_review()
                self.assertIn(diagnostic, c.cli("record", "review", ok=False)["error"])
                self.assertEqual(text, (c.specs / target).read_text(encoding="utf-8"))
        _, _, route = propose(acc, "step:equal", "step:same")
        c.write(route, route.read_text(encoding="utf-8") +
                "## Перенос шагов\n| tc-acc-checksum#equal | tc-acc-checksum#same | "
                "Сверены планы, внешних ссылок на старый шаг нет. |\n")
        self.assertFalse(c.cli("coverage")["errors"])
        c.start_review()
        c.write_review()
        self.assertEqual(c.cli("record", "review")["next"], "approval")

    def test_registered_release_reviews_exported_sections_and_blocks_open_decisions(self):
        from case_migration import change_section, migrate_cases

        c = fixtures.WorkflowTest()
        self.addCleanup(c.doCleanups)
        c.fixture(open_release=False)
        sample = Path(__file__).resolve().parents[3] / "import-from-openspec/examples/code-factory/after/openspec/specs"
        decisions = Path(__file__).resolve().parents[2] / "examples/pricing-case-decisions.yaml"
        case = "tc-acc-taxed-quote"
        selected = c.root.parent / "decisions.yaml"
        c.write(selected, yaml.safe_dump({case: yaml.safe_load(decisions.read_bytes())[case]}, allow_unicode=True))
        target = f"01-requirements/08-test-cases/{case}.md"
        for path in (target, "01-requirements/08-test-cases/tc-acc-quote-breakdown.md",
                     "01-requirements/02-functions/fn-calculate-quote.md"):
            c.write(c.specs / path, (sample / path).read_text(encoding="utf-8"))
        before = (c.specs / target).read_bytes()
        c.commit("Legacy cases")
        fixtures.flow.release.start(c.root, "one")
        c.commit("Open first release")
        fixtures.flow.release.feature(c.root, "send")
        c.staged()
        draft = c.change / "change.md"
        intro = draft.read_text(encoding="utf-8").split("## 4. MODIFIED")[0]
        intro = intro.replace(fixtures.TARGET, target).replace("function | fn-send", "test-acceptance | " + case)
        for reviewed in (False, True):
            preview = migrate_cases(fixtures.flow, c.root, [case], decisions=selected if reviewed else None)
            c.write(draft, intro + change_section(preview) + "\n## 5. ADDED\nНет изменений.\n")
            c.write_route(case)
            coverage = c.cli("coverage", ok=reviewed)
            self.assertEqual(coverage["clauses"], [])
            c.start_review()
            c.write_review()
            result = c.cli("record", "review", ok=reviewed)
            if reviewed:
                self.assertEqual(result["next"], "approval")
            else:
                self.assertIn("decision required", "\n".join(coverage["errors"]))
                self.assertIn("decision required", result["error"])
            self.assertEqual(before, (c.specs / target).read_bytes())


class CoverageGateTests(unittest.TestCase):
    def setUp(self):
        self.c = fixtures.WorkflowTest()
        self.addCleanup(self.c.doCleanups)
        self.c.fixture(open_release=False)
        self.c.write(self.c.specs / TC, "## Шаги выполнения\n" + STEP)
        self.c.commit("Existing test case")
        fixtures.flow.release.start(self.c.root, "one")
        self.c.commit("Open first release")
        fixtures.flow.release.feature(self.c.root, "send")
        self.c.staged()

    def test_removed_rule_can_use_a_live_step_pointing_to_the_remaining_rule(self):
        c = self.c
        rule = "7. При превышении лимита отказ 403."
        removed = "alg-request-validation#rule-9"
        link = "tc-int-request-validation#bad-size"
        c.write(c.specs / ALG, "---\ntype: algorithm\nslug: alg-request-validation\n---\n"
                f"## Правила\n{rule}\n9. Разрешить исключение для второго запроса.\n")
        c.write(c.specs / TC, "---\ntype: test-integration\nslug: tc-int-request-validation\n"
                "factory: demo\nstatus: draft\ncriticality: low\n---\n"
                "## Классификация\n- scope: function\n- objectives: [functional]\n- path: rejection\n"
                "- techniques: [boundary-values]\n- impact: isolated\n"
                "## Поверхности\n| Шаг | Роль | Поверхность | Условие |\n|---|---|---|---|\n"
                "| bad-size | stimulate | -> alg-request-validation | Заголовок сверх лимита |\n"
                "## Проверяет\n-> alg-request-validation\n## Шаги выполнения\n" + STEP)
        draft = c.change / "change.md"
        c.write(draft, draft.read_text(encoding="utf-8").replace(fixtures.TARGET, ALG)
                .replace("function | fn-send", "algorithm | alg-request-validation")
                .replace("## Delivery", "## Правила").replace("\nSent\n", f"\n{rule}\n"))
        route = c.write_route("alg-request-validation")
        c.write(route, route.read_text(encoding="utf-8")
                + f"\n## Покрытие норм\n| {removed} | {link} | После снятия исключения отказ 403. |\n")
        c.start_review(removed + ", " + link)
        self.assertEqual(c.cli("coverage", "--test-plan")["clauses"], [removed])
        c.write_review()
        self.assertEqual(c.cli("record", "review")["next"], "approval")

    def test_sign_change_and_empty_duplicate_block_both_review_gates(self):
        c = self.c
        draft = c.change / "change.md"
        template = draft.read_text(encoding="utf-8")
        ac = "- AC-01: Баланс карты равен 10."
        for target, kind, section, before, after, key, reason in (
            (ALG, "algorithm", "Правила", "7. -5 °C — нижняя граница.", "7. 5 °C — нижняя граница.",
             "alg-request-validation#rule-7", "changed clause"),
            (fixtures.TARGET, "function", "Критерии приёмки", ac, ac + "\n- AC-01:",
             "fn-send#AC-01", "ambiguous clause"),
            (fixtures.TARGET, "function", "Критерии приёмки", "1. AC-01 -5 °C.", "1. AC-01 -8 °C.",
             "fn-send#AC-01", "separator"),
        ):
            with self.subTest(key=key):
                slug = Path(target).stem
                c.write(c.specs / target, f"---\ntype: {kind}\nslug: {slug}\n---\n## {section}\n{before}\n")
                c.write(draft, template.replace(fixtures.TARGET, target)
                        .replace("function | fn-send", kind + " | " + slug)
                        .replace("## Delivery", "## " + section).replace("\nSent\n", "\n" + after + "\n"))
                c.write_route(slug)
                result = c.cli("coverage", ok=False)
                self.assertEqual(result["clauses"], [key])
                self.assertIn(reason, " ".join(result["errors"]))
                c.start_review()
                c.write_review()
                self.assertIn(reason, c.cli("record", "review", ok=False)["error"])

    def test_missing_audit_blocks_pass_not_failure(self):
        c = self.c
        self.assertEqual(c.cli("coverage", ok=False)["route_run"]["state"], "missing")
        c.start_review()
        c.write_review()
        self.assertIn("Missing route-run", c.cli("record", "review", ok=False)["error"])
        c.write_review("no")
        self.assertEqual(c.cli("record", "review", "--verdict", "fail")["checks"]["review"], "fail")
        approved = c.approved()
        self.assertEqual(approved["route_run"]["state"], "current")
        self.assertEqual(c.cli("status")["checks"]["approval"], "pass")

    def test_same_slug_changed_behavior_and_replaced_audit_invalidate_approval(self):
        c = self.c
        approved = c.approved()
        draft = c.change / "change.md"
        c.write(draft, draft.read_text(encoding="utf-8").replace("\nSent\n", "\nQueued\n"))
        stale = c.cli("status")
        self.assertNotEqual(stale["route_run"]["input"], approved["route_run"]["input"])
        self.assertEqual(stale["route_run"]["state"], "stale")
        c.start_review()
        c.write_review()
        self.assertIn("expected route_input", c.cli("record", "review", ok=False)["error"])
        current = c.approved()
        route = c.change / current["route_run"]["file"]
        self.assertTrue(route.name.endswith("-2.md"))
        c.write(route, route.read_text(encoding="utf-8") + "\n## Scope-fence\nNew assessment\n")
        checks = c.cli("status")["checks"]
        self.assertEqual((checks["review"], checks["approval"]), ("stale", "stale"))
        c.cli("record", "approve", "--basis", "old audit", ok=False)

    def test_duplicate_unexpected_missing_and_numeric_collision(self):
        c = self.c
        first = c.write_route()
        second = c.write_route("fn-bad", "fn-bad")
        result = c.cli("coverage", ok=False)
        self.assertEqual(result["route_run"]["file"], second.name)
        self.assertIn("Missing: ['fn-send'], extra: ['fn-bad'], duplicates: ['fn-bad']", result["errors"][0])
        last = first.with_name(first.stem + "-10.md")
        c.write(last, first.read_text(encoding="utf-8"))
        self.assertEqual(c.cli("coverage")["route_run"]["file"], last.name)
        c.start_review()
        c.write_review()
        c.write(last, last.read_text(encoding="utf-8").replace("flow: change", "flow: generation"))
        self.assertIn("Inputs changed", c.cli("record", "review", ok=False)["error"])
        self.assertEqual(c.cli("coverage", ok=False)["route_run"]["state"], "stale")

    def test_replay_changed_rule_without_case_then_repair_in_projected_layer(self):
        c = self.c
        c.write(c.specs / ALG, "---\ntype: algorithm\nslug: alg-request-validation\n---\n"
                "## Правила\n7. Размер страницы не меньше 1.\n")
        c.write(c.specs / TC, "---\ntype: test-integration\nslug: tc-int-request-validation\n"
                "factory: demo\nstatus: draft\ncriticality: low\n---\n"
                "## Классификация\n- scope: function\n- objectives: [functional]\n- path: rejection\n"
                "- techniques: [boundary-values]\n- impact: isolated\n"
                "## Поверхности\n| Шаг | Роль | Поверхность | Условие |\n|---|---|---|---|\n"
                "| bad-size | stimulate | -> alg-request-validation | Заголовок сверх лимита |\n"
                "## Проверяет\n-> alg-request-validation\n## Шаги выполнения\n"
                "1. **Действие:** Отправьте невалидное тело JSON.\n")
        draft = c.change / "change.md"
        change = (draft.read_text(encoding="utf-8").replace(fixtures.TARGET, ALG)
                  .replace("function | fn-send", "algorithm | alg-request-validation")
                  .replace("## Delivery", "## Правила")
                  .replace("\nSent\n", "\n7. Размер страницы от 1 до 100, иначе отказ 403.\n"))
        c.write(draft, change)
        c.write_route("alg-request-validation")
        c.start_review()
        c.write_review()
        error = c.cli("record", "review", ok=False)["error"]
        self.assertIn("alg-request-validation#rule-7", error)
        self.assertIn("tc-int-request-validation: missing Scope-fence", error)
        case_delta = (f"### 4.2. case\n**Файл**: `{TC}`\n**Раздел**: `## Шаги выполнения`\n"
                      f"**Тип правки**: replace-section\nПОСЛЕ:\n```\n{STEP}```\n")
        c.write(draft, change.replace("### 2.2.", f"| 2 | test-integration | tc-int-request-validation | "
                                     f"`{TC}` | Отказ |\n### 2.2.").replace("## 5.", case_delta + "## 5."))
        self.assertIn("1 rows vs 2 slugs", " ".join(c.cli("coverage", ok=False)["errors"]))
        mapping = """
## Покрытие норм
| Пункт | Шаг | Вход и ожидаемый результат или обоснование |
|---|---|---|
| alg-request-validation#rule-7 | tc-int-request-validation#bad-size | page_size=150 → 403 |
"""
        resolved = draft.read_text(encoding="utf-8")
        c.write(draft, resolved.replace(" -> alg-request-validation#rule-7", ""))
        route = c.write_route("alg-request-validation", "tc-int-request-validation")
        c.write(route, route.read_text(encoding="utf-8") + mapping)
        reason = "expected -> alg-request-validation#rule-7"
        self.assertIn(reason, " ".join(c.cli("coverage", ok=False)["errors"]))
        c.start_review("alg-request-validation#rule-7, tc-int-request-validation#bad-size")
        c.write_review()
        self.assertIn(reason, c.cli("record", "review", ok=False)["error"])
        c.write(draft, resolved)
        route = c.write_route("alg-request-validation", "tc-int-request-validation")
        c.write(route, route.read_text(encoding="utf-8") + mapping)
        self.assertEqual(c.cli("coverage")["clauses"], ["alg-request-validation#rule-7"])
        c.start_review("alg-request-validation#rule-7, tc-int-request-validation#bad-size")
        c.write_review()
        self.assertEqual(c.cli("record", "review")["next"], "approval")
        self.assertNotIn("step:bad-size", (c.specs / TC).read_text(encoding="utf-8"))

    def test_go_links_are_required_on_verify_and_bound_to_the_published_step(self):
        c = self.c
        c.planned()
        # A metadata rewrite after planning cannot silently turn off test checks.
        meta = c.change / ".openspec.yaml"
        data = fixtures.flow.yaml.safe_load(meta.read_text(encoding="utf-8"))
        pinned = data.pop("mspx_test_bases")
        c.write(meta, fixtures.flow.yaml.safe_dump(data))
        self.assertEqual(c.cli("status")["test_bases"], pinned)
        c.integrate()
        c.publish()
        source = c.root / "page_test.go"
        test = 'func TestPageSize(t *testing.T) { t.Log("page_size") }\n'
        c.write(source, 'package page\nimport "testing"\n' + test)
        c.commit("Add an unlinked behavior test")
        ticket = c.cli("begin", "verify")["report_inputs"]["verify"]
        c.write_verification(ticket, "PASS", "Tested invalid page size")
        self.assertIn("TestPageSize", c.cli("record", "verify", ok=False)["error"])
        c.write(source, 'package page\nimport "testing"\n// mspx:tc tc-int-request-validation#bad-size\n' + test)
        c.commit("Link the test to the exact published step")
        self.assertEqual(c.verified("pass")["next"], "certify")
        c.write(c.specs / TC, "## Шаги выполнения\n" + STEP.replace("bad-size", "different"))
        self.assertEqual(c.cli("status")["checks"]["verify"], "stale")

    def test_existing_format_two_approval_survives_until_reopened(self):
        c = self.c
        c.approved()
        engine = fixtures.flow.Workflow(c.root, c.change.name)
        engine.load()
        engine.state["review_format"] = 2
        del engine.state["test-plan"]
        (c.change / "test-plan.md").unlink()
        engine.inputs()
        historical = fixtures.flow.key(engine.review_input, engine.report_hash("review"))
        engine.state["approve"]["inputs"] = engine.state["review"]["inputs"] = historical
        c.write(engine.state_file, json.dumps(engine.state))
        for route in c.change.glob("route-run-*.md"):
            route.unlink()
        self.assertEqual(c.cli("status")["route_run"]["state"], "legacy")
        self.assertEqual(c.cli("status")["checks"]["approval"], "pass")
        # A pre-upgrade PASS still awaiting consent is the original regression.
        del engine.state["approve"]
        c.write(engine.state_file, json.dumps(engine.state))
        c.set_status("На согласовании")
        self.assertEqual(c.cli("status")["next"], "test-plan")
        c.cli("record", "approve", "--basis", "old audit without a route", ok=False)
        c.start_review()
        c.write_review()
        self.assertIn("Missing route-run", c.cli("record", "review", ok=False)["error"])
