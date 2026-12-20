"""End-to-end authoring on real Git features and reader invariants on the shipped fixtures."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "tests"))
import test_change_test_plan as suite
import case_migration
import evidence_commands as commands
import evidence_edit as editor
from change_projection import diff_blocks

DEMO = SCRIPTS.parent / "examples/evidence-md-v1"
NFR = "01-requirements/03-nfr/nfr-demo.md"
CASE = "02-specifications/08-test-cases/tc-int-demo.md"
LIMIT = "nfr-demo#NFR-AUDIT-01"
STEP = "tc-int-demo#invalid-page"
AUDIT, RESPONSE = STEP + "/audit", STEP + "/response"
FAULT = "tc-flt-validation/FLT-003"


def parsed(op, target, rev="a" * 64, **values):
    return commands.parse_request(json.dumps(dict(op=op, target=target, base_revision=rev, **values)).encode())


class ContractTests(unittest.TestCase):
    def test_initialization_only_accepts_an_empty_physical_section_and_typed_children(self):
        slug = "tc-int-new"
        action = dict(id="read", action="Сверить ответ.", data="Номер запроса.")
        item = dict(id="reason", expect="Совпала причина.", refs=[LIMIT], depends_on=[])
        for steps in ([], [action], [dict(action, observations=[])],
                      [dict(action, observations=[item, item])],
                      [dict(action, observations=[dict(item, expect=False)])],
                      [dict(action, observations=[dict(item, refs=[LIMIT, LIMIT])])],
                      [dict(action, observations=[item])] * 2):
            with self.subTest(steps=steps), self.assertRaises(commands.Problem):
                parsed("initialize", slug, steps=steps)
        with self.assertRaisesRegex(commands.Problem, "positive integer") as exc:
            parsed("initialize", "nfr-other", norms=[{"id": "NFR-A", "deadline_s": True}])
        self.assertEqual(exc.exception.detail["field"], "norms[0].deadline_s")
        for content in ("<!-- Исходное пояснение -->", "Проверка.", "1. Ранее записанный кейс.", "## Шаг other"):
            with self.subTest(content=content), self.assertRaises(commands.Problem):
                commands.initial_slot(slug, ("# Заголовок\n## Шаги выполнения\n" + content).encode())

    def test_types_fields_addresses_and_duplicates_are_closed(self):
        for value in (None, 0, -1, "5", True, 1.0, [1], {}, float("nan"), float("inf")):
            with self.subTest(value=value), self.assertRaises(commands.Problem):
                parsed("set_deadline", LIMIT, deadline_s=value)
        for op, target, fields in (
            ("delete", LIMIT, {}), ("set_deadline", "../" + LIMIT, dict(deadline_s=8)),
            ("set_step", STEP, dict(action=2)), ("set_step", STEP, dict(action="\t")),
            ("set_deadline", STEP, dict(deadline_s=8)),
            ("set_observation", STEP, dict(expect="HTTP 200")),
            ("set_observation", AUDIT, dict(expect="A\nB")),
            ("set_observation", AUDIT, dict(expect="Норма -> " + LIMIT)),
            ("set_observation", AUDIT, dict(refs=[LIMIT, LIMIT])),
            ("set_observation", AUDIT, dict(refs=[{"ref": LIMIT}])),
            ("set_observation", AUDIT, dict(refs=[STEP])),
            ("set_observation", AUDIT, dict(depends_on=[RESPONSE])),
            ("add_observation", AUDIT, dict(expect="Записано.", refs=[LIMIT])),
            ("set_deadline", LIMIT, dict(deadline_s=8, approved=True)),
            ("set_step", STEP, {}), ("set_observation", AUDIT, dict(expect="\ud800")),
        ):
            with self.subTest(op=op, fields=fields), self.assertRaises(commands.Problem):
                parsed(op, target, **fields)
        for data in (b"{", b"[]", b"null", b'{"api":"next"}', b'{"op":"x","op":"y"}', b"\xff"):
            with self.subTest(data=data), self.assertRaises(commands.Problem):
                commands.parse_request(data)

    def test_roundtrip_is_semantic_and_preserves_sibling_bytes(self):
        for newline in (b"\n", b"\r\n"):
            source = (DEMO / CASE).read_text(encoding="utf-8").encode().replace(b"\n", newline)
            suffix = newline.join(["## Постусловия".encode(), b"Status.", b""])
            data = b"\xef\xbb\xbf" + source + newline + suffix
            records = commands.decode("tc-int-demo", data)
            req = parsed("set_observation", AUDIT, expect="Причина сохранена в журнале.")
            out, _ = commands.rewrite(CASE, data, records, req)
            self.assertEqual(out, data.replace(records.values[AUDIT]["expect"].encode(), req["expect"].encode()))
            with patch.object(commands, "render_step", return_value=commands.render_step(
                    "Другая команда.", records.values[STEP]["data"], ["- audit: Иное. -> " + LIMIT])):
                with self.assertRaisesRegex(commands.Problem, "meaning"):
                    commands.rewrite(CASE, data, records, req)

    def test_rejects_loss_even_while_sibling_checks_survive(self):
        body = (DEMO / CASE).read_bytes()
        records = commands.decode("tc-int-demo", body)
        for op, target, fields, error in (
            ("set_observation", RESPONSE, dict(refs=[FAULT]), "would_drop"),
            ("set_observation", AUDIT, dict(depends_on=[]), "would_drop"),
            ("set_observation", RESPONSE, dict(depends_on=["audit"]), "invalid_evidence"),
            ("set_observation", RESPONSE, dict(depends_on=["missing"]), "invalid_evidence"),
            ("set_observation", AUDIT, dict(expect="Ожидание DEFERRED"), "invalid_evidence"),
            ("set_observation", AUDIT, dict(expect="PASS<br>OK"), "invalid_evidence"),
            ("set_observation", AUDIT, dict(expect="Журнал -status: OK"), "invalid_evidence"),
            ("set_observation", STEP + "/lost", dict(expect="Есть запись."), "unknown_target"),
            ("add_observation", AUDIT, dict(expect="Другое.", refs=[LIMIT], depends_on=[]), "already_exists"),
            ("add_observation", STEP + "/more", dict(expect="Подготовка.", refs=[], depends_on=[]), "invalid_evidence"),
        ):
            with self.subTest(target=target, fields=fields), self.assertRaises(commands.Problem) as exc:
                commands.rewrite(CASE, body, records, parsed(op, target, **fields))
            self.assertEqual(exc.exception.detail["code"], error)


class DraftTests(unittest.TestCase):
    def setUp(self):
        sample = suite.PlanWorkflowTests()
        sample.c = self.c = suite.fixtures.WorkflowTest()
        self.addCleanup(self.c.doCleanups)
        sample.prepare_observations()
        self.c.staged()
        self.root = self.c.root
        self.change = self.c.change / "change.md"

    def snapshot(self):
        return {f.relative_to(self.root): f.read_bytes() for f in self.c.specs.parent.rglob("*") if f.is_file()}

    def req(self, op="set_deadline", target=LIMIT, **fields):
        rev = editor.read(self.root, "send", target.split("#")[0])["base_revision"]
        return parsed(op, target, rev, **(fields or {"deadline_s": 8}))

    def submit(self, req):
        preview = editor.edit(self.root, "send", req)
        result = editor.edit(self.root, "send", req, preview["fingerprint"])
        self.assertEqual(result, dict(preview, status="applied"))
        return result

    def add_shell(self, original, slug, kind, initial, tail):
        source = DEMO / original
        new = original.replace(source.stem, slug)
        text = self.change.read_text(encoding="utf-8").replace(
            "### 2.3.", f"| 1 | {kind} | {slug} | {new} | Новый документ |\n### 2.3.").replace(
                "## 5. ADDED\n", f"## 5. ADDED\n- `new/{slug}.md`\n")
        self.c.write(self.change, text.replace("Нет изменений.\n", ""))
        staged = self.c.change / "new" / (slug + ".md")
        body = source.read_text(encoding="utf-8").split(initial)[0].replace("evidence: md-v1\n", "")
        self.c.write(staged, body.replace(source.stem, slug) + tail)
        return staged

    def test_new_norms_and_dependent_observations_need_no_handwritten_profile(self):
        norm = self.add_shell(NFR, "nfr-other", "nfr", "## НФТ", "## SLA / SLO\n")
        title = "# НФТ: регистрация отказа"
        self.c.write(norm, norm.read_text(encoding="utf-8").replace("# Срок регистрации причины отказа", title))
        self.assertTrue(editor.read(self.root, "send", "nfr-other")["can_initialize"])
        other = "nfr-other#NFR-AUDIT-02"
        first = self.req("initialize", "nfr-other", norms=[dict(id="NFR-AUDIT-02", deadline_s=3),
                                                         dict(id="NFR-SYNC-03", deadline_s=8)])
        result = self.submit(first)
        self.assertEqual(result["clauses"], {other: "added", "nfr-other#NFR-SYNC-03": "added"})
        self.assertEqual(result["after"][other], dict(deadline_s=3))
        self.assertEqual(norm.read_text(encoding="utf-8").count(title), 1)
        self.assertTrue(norm.read_text(encoding="utf-8").endswith(
            "## НФТ NFR-AUDIT-02\n\ndeadline_s: 3\n\n## НФТ NFR-SYNC-03\n\ndeadline_s: 8\n"))
        self.assertTrue(editor.edit(self.root, "send", first, result["fingerprint"])["replay"])
        self.assertIn(b"evidence: md-v1", norm.read_bytes())
        new = "tc-int-other"
        case = self.add_shell(CASE, new, "test-integration", "## Шаг ", "## Шаги выполнения\n\n## Связи\n")
        prior = self.change.read_bytes()
        obs = [dict(id="response", expect="Отказ HTTP 403 за размер.", refs=["alg-page#rule-9"], depends_on=[]),
               dict(id="audit", expect="Причина в журнале аудита.", refs=[other], depends_on=["response"])]
        step = dict(id="invalid-page", action="Запросите список.", data="page_size=151", observations=obs)
        req = self.req("initialize", new, steps=[step])
        result = self.submit(req)
        addresses = {new + "#invalid-page/" + item["id"] for item in obs}
        self.assertEqual(set(result["impact"]), addresses)
        self.assertEqual(set(result["review_required"]), addresses)
        self.assertEqual(self.change.read_bytes(), prior)
        manual = ("## Шаг invalid-page\n\nДействие: Запросите список.\n\nДанные: page_size=151\n\n"
                  "- response: Отказ HTTP 403 за размер. -> alg-page#rule-9\n"
                  "- audit (зависит от response): Причина в журнале аудита. -> nfr-other#NFR-AUDIT-02\n\n## Связи\n")
        self.assertTrue(case.read_text(encoding="utf-8").endswith(manual))
        self.assertFalse(editor.read(self.root, "send", new)["can_initialize"])
        with self.assertRaises(commands.Problem) as exc:
            editor.edit(self.root, "send", self.req("initialize", new, steps=[step]))
        self.assertEqual(exc.exception.detail["code"], "already_exists")

    def test_initial_acceptance_preserves_postconditions_and_blocks_implementation_details(self):
        slug = "tc-acc-other"
        source = "01-requirements/08-test-cases/tc-acc-list.md"
        path = self.add_shell(source, slug, "test-acceptance", "## Шаг ", "## Шаги выполнения\n\n## Постусловия\nИтог.\n")
        observation = dict(id="reason", expect="Получен HTTP 403.", refs=["fn-list#AC-06"], depends_on=[])
        item = dict(id="limit", action="Запросите список.", data="150 записей.", observations=[observation])
        before = path.read_bytes()
        with self.assertRaisesRegex(commands.Problem, "acceptance"):
            editor.edit(self.root, "send", self.req("initialize", slug, steps=[item]))
        self.assertEqual(before, path.read_bytes())
        observation.update(expect="Инициатор видит причину отказа.")
        candidate = self.submit(self.req("initialize", slug, steps=[item]))
        self.assertEqual(list(candidate["review_required"]), [slug + "#limit/reason"])
        self.assertEqual(path.read_text(encoding="utf-8").split("## Постусловия")[1], "\nИтог.\n")

    def test_initialization_never_hides_a_legacy_deadline_or_overwrites_an_existing_owner(self):
        body = "## Другие сроки\n- NFR-X: За 10 секунд.\n\n## SLA / SLO\n"
        self.add_shell(NFR, "nfr-other", "nfr", "## НФТ", body)
        before = self.snapshot()
        with self.assertRaisesRegex(commands.Problem, "already exists"):
            editor.read(self.root, "send", "nfr-other")
        with self.assertRaisesRegex(commands.Problem, "empty ADDED"):
            editor.edit(self.root, "send", self.req("initialize", "nfr-demo",
                                                    norms=[dict(id="NFR-Y", deadline_s=1)]))
        self.assertEqual(self.snapshot(), before)

    def test_preview_apply_and_replay_invalidate_only_audit(self):
        before = self.snapshot()
        req = self.req()
        preview = editor.edit(self.root, "send", req)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(preview["impact"], {AUDIT: ["sources"]})
        self.assertEqual(preview["clauses"], {LIMIT: "modified"})
        self.assertEqual(preview["consumer_steps"], {LIMIT: [STEP]})
        self.assertEqual(preview["before"]["deadline_s"], 5)
        self.assertEqual(preview["after"]["deadline_s"], 8)
        self.assertEqual(set(preview["review_required"]), {AUDIT})
        result = self.submit(req)
        written = self.snapshot()
        self.assertEqual([p for p, b in before.items() if written[p] != b], [self.change.relative_to(self.root)])
        repeat = editor.edit(self.root, "send", req, result["fingerprint"])
        self.assertEqual((repeat["status"], repeat["replay"]), ("unchanged", True))
        self.assertEqual(editor.edit(self.root, "send", self.req())["status"], "unchanged")
        self.assertEqual(written, self.snapshot())

    def test_recorded_plan_cannot_survive_an_edit_and_is_not_regenerated(self):
        c = self.c
        c.write_route()
        plan = c.change / "test-plan.md"
        c.write(plan, suite.fixtures.PLAN)
        self.assertEqual(c.cli("record", "test-plan")["checks"]["test_plan"], "pass")
        journal = c.change / ".mspx-state.json"
        original = (plan.read_bytes(), journal.read_bytes())
        self.submit(self.req())
        self.assertEqual(original, (plan.read_bytes(), journal.read_bytes()))
        status = c.cli("status")
        self.assertEqual(status["checks"]["test_plan"], "stale")
        self.assertEqual(status["next"], "test-plan")
        c.cli("begin", "review", ok=False)

    def test_mixed_factory_includes_numbered_steps_without_inventing_observations(self):
        old = (DEMO / CASE).read_text(encoding="utf-8").split("## Шаг invalid-page")[0]
        old = old.replace("tc-int-demo", "tc-int-old").replace("evidence: md-v1\n", "")
        old += ("## Шаги выполнения\n1. **Действие:** Сверьте причину. <!-- step:invalid-page -->\n"
                "   **Тестовые данные:** Номер запроса.\n"
                f"   **Ожидаемый результат:** Причина в журнале аудита. -> {LIMIT}\n")
        self.c.write(self.c.specs / CASE.replace("tc-int-demo", "tc-int-old"), old)
        preview = editor.edit(self.root, "send", self.req())
        self.assertEqual(preview["consumer_steps"], {LIMIT: [STEP, "tc-int-old#invalid-page"]})
        self.assertEqual(list(preview["review_required"]), [AUDIT])

    def test_verdict_only_observation_cannot_be_written_by_the_editor(self):
        before = self.snapshot()
        for value in ("PASS", "OK", "ПРОЙДЕНО"):
            with self.subTest(value=value):
                req = self.req("set_observation", RESPONSE, expect=value)
                with self.assertRaises(commands.Problem) as exc:
                    self.submit(req)
                self.assertEqual(exc.exception.detail["code"], "invalid_evidence")
                self.assertEqual(self.snapshot(), before)

    def test_manual_paste_after_typed_edit_cannot_merge_two_observations(self):
        text = "Метаданные: идентификатор принят, статус OPEN."
        applied = self.submit(self.req("set_observation", RESPONSE, expect=text))
        self.assertEqual(applied["impact"], {AUDIT: ["depends_on"], RESPONSE: ["expect"]})
        original = self.change.read_bytes()
        self.assertEqual(original.count(text.encode()), 1)
        for tail in (" - request_id: Получен номер.", " – status: HTTP 403."):
            with self.subTest(tail=tail):
                req = self.req("set_observation", RESPONSE, expect=text + tail)
                with self.assertRaises(commands.Problem) as exc:
                    editor.edit(self.root, "send", req)
                self.assertEqual(exc.exception.detail["code"], "invalid_evidence")
                self.assertEqual(self.change.read_bytes(), original)
                self.change.write_bytes(original.replace(text.encode(), (text + tail).encode()))
                snapshot = self.snapshot()
                with self.assertRaisesRegex(ValueError, "each field or observation"):
                    editor.read(self.root, "send", "tc-int-demo")
                report = self.c.cli("coverage", ok=False)
                self.assertRegex(json.dumps(report), r"md-v1 line \d+: start each field or observation")
                self.assertEqual(snapshot, self.snapshot())
                self.change.write_bytes(original)

    def test_repeated_operations_reuse_the_section_and_track_cumulative_impact(self):
        self.submit(self.req())
        response = self.submit(self.req("set_observation", RESPONSE, expect="HTTP 403 за неверный размер."))
        self.assertEqual(response["impact"], {AUDIT: ["depends_on"], RESPONSE: ["expect"]})
        extra = STEP + "/reason"
        result = self.submit(self.req("add_observation", extra, expect="Причина совпала с правилом.",
                                      refs=["alg-page#rule-9"], depends_on=["response"]))
        self.assertEqual(result["impact"], {extra: ["added"]})
        self.assertEqual(set(result["review_required"]), {RESPONSE, AUDIT, extra})
        last = self.submit(self.req("set_step", STEP, data="page_size=160"))
        self.assertEqual(set(last["impact"]), {extra, RESPONSE, AUDIT})
        new = "nfr-demo#NFR-SECOND-02"
        gap = self.submit(self.req("add_deadline", new, deadline_s=3))
        self.assertEqual(gap["consumer_steps"], {new: []})
        self.submit(self.req("set_deadline", new, deadline_s=9))
        blocks = diff_blocks(self.change.read_text(encoding="utf-8"))
        self.assertEqual([b["path"] for b in blocks], [suite.fixtures.TARGET, NFR, CASE, NFR])
        self.assertEqual(blocks[-1]["after"], "## НФТ NFR-SECOND-02\n\ndeadline_s: 9")

    def test_stale_edit_changed_request_and_concurrent_change_never_overwrite(self):
        req = self.req()
        ticket = editor.edit(self.root, "send", req)["fingerprint"]
        for path in (self.change, self.c.specs / CASE, self.c.specs / NFR):
            old = path.read_bytes()
            path.write_bytes(old + b"\n")
            before = self.snapshot()
            with self.subTest(path=path), self.assertRaises(commands.Problem) as exc:
                editor.edit(self.root, "send", req, ticket)
            self.assertEqual(exc.exception.detail["code"], "stale_revision")
            self.assertEqual(self.snapshot(), before)
            path.write_bytes(old)
        before = self.snapshot()
        with self.assertRaises(commands.Problem) as exc:
            editor.edit(self.root, "send", dict(req, deadline_s=10), ticket)
        self.assertEqual(exc.exception.detail["code"], "wrong_preview")
        self.assertEqual(self.snapshot(), before)
        original = case_migration.stage

        def race(*args):
            prepared = original(*args)
            self.change.write_bytes(b"Other author")
            return prepared

        with patch.object(case_migration, "stage", side_effect=race), self.assertRaisesRegex(ValueError, "changed"):
            editor.edit(self.root, "send", req, ticket)
        self.assertEqual(self.change.read_bytes(), b"Other author")
        self.assertFalse(list(self.c.change.glob(".mspx-cases-*")))

    def before_first_apply(self):
        # Use the same persistent lock files before and after the attempted edit.
        with (editor.workflow.exclusive(self.c.change.parent, ".mspx-sync.lock"),
              editor.workflow.exclusive(self.c.change)):
            pass
        return self.snapshot()

    def test_change_saved_after_the_last_read_is_restored(self):
        request = self.req()
        preview = editor.edit(self.root, "send", request)
        swap = case_migration.exchange
        before = self.before_first_apply()
        other = self.change.read_bytes() + b"\nOther editor\n"
        calls = []

        def save(source, dest):
            if not calls:
                dest.write_bytes(other)
            calls.append(dest)
            return swap(source, dest)

        with (patch.object(case_migration, "exchange", side_effect=save),
              self.assertRaisesRegex(ValueError, "concurrent save restored")):
            editor.edit(self.root, "send", request, preview["fingerprint"])
        self.assertEqual(calls, [self.change, self.change])
        self.assertEqual(self.snapshot(), {**before, self.change.relative_to(self.root): other})

    def test_extra_consumer_while_staging_or_publishing_invalidates_the_entire_edit(self):
        request = self.req()
        preview = editor.edit(self.root, "send", request)
        self.assertEqual(list(preview["review_required"]), [AUDIT])
        case = self.c.specs / CASE
        before = self.before_first_apply()
        original = case.read_bytes()
        nl = b"\r\n" if b"\r\n" in original else b"\n"
        extra = original.rstrip() + nl + f"- extra: Подтверждение записано. -> {LIMIT}".encode() + nl
        stage, exchange = case_migration.stage, case_migration.exchange
        for phase in ("stage", "exchange"):
            calls = []

            def prepare(*args):
                item = stage(*args)
                if phase == "stage":
                    case.write_bytes(extra)
                return item

            def publish(src, dest):
                saved = exchange(src, dest)
                if not calls:
                    case.write_bytes(extra)
                calls.append(dest)
                return saved

            with (self.subTest(phase=phase),
                  patch.object(case_migration, "stage", side_effect=prepare),
                  patch.object(case_migration, "exchange", side_effect=publish),
                  self.assertRaises(commands.Problem) as raised):
                editor.edit(self.root, "send", request, preview["fingerprint"])
            self.assertEqual(raised.exception.detail["code"], "stale_revision")
            self.assertEqual(calls, [] if phase == "stage" else [self.change, self.change])
            self.assertEqual(self.snapshot(), {**before, case.relative_to(self.root): extra})
            fresh = editor.edit(self.root, "send", self.req())
            self.assertEqual(set(fresh["review_required"]), {AUDIT, STEP + "/extra"})
            case.write_bytes(original)

    def test_invalid_sources_acceptance_and_failed_projection_never_change_files(self):
        before = self.snapshot()
        for req in (self.req("set_observation", AUDIT, refs=[LIMIT, "alg-page#rule-101"]),
                    self.req("set_observation", "tc-acc-list#limit/reason", expect="Получен HTTP 403.")):
            with self.assertRaises(commands.Problem) as exc:
                editor.edit(self.root, "send", req)
            self.assertEqual(exc.exception.detail["code"], "invalid_evidence")
            self.assertIsInstance(exc.exception.detail["line"], int)
        req = self.req()
        with patch.object(editor, "amend", return_value=self.change.read_bytes()):
            with self.assertRaisesRegex(commands.Problem, "projected draft"):
                editor.edit(self.root, "send", req)
        self.assertEqual(self.snapshot(), before)

    def test_first_edit_from_empty_delta_reaches_plan_and_requires_human_review(self):
        c = self.c
        text = self.change.read_text(encoding="utf-8")
        skeleton = (text.split("| #", 1)[0] + "Нет изменений.\n### 2.2." +
                    text.split("### 2.2.")[1].split("### 4.1.")[0] + "Нет изменений.\n## 5. ADDED\n")
        self.change.write_bytes(b"\xef\xbb\xbf" + skeleton.replace("\n", "\r\n").encode())
        result = self.submit(self.req())
        self.assertTrue(self.change.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\n", self.change.read_bytes().replace(b"\r\n", b""))
        self.assertEqual(c.cli("status")["next"], "test-plan")
        route = c.write_route("nfr-demo")
        c.write(route, route.read_text(encoding="utf-8") +
                f"\n## Покрытие норм\n| {LIMIT} | {STEP} | Отказ и аудит. | {FAULT} |\n")
        c.start_review(", ".join([LIMIT, STEP, FAULT]))
        review = c.cli("coverage", "--test-plan")["evidence"]
        self.assertEqual(review["review_required"], result["review_required"])
        self.assertEqual(review["facts"][AUDIT]["deadlines"], {LIMIT: 8})
        c.write_review()
        self.assertIn(AUDIT, c.cli("record", "review", ok=False)["error"])
        with self.assertRaises(commands.Problem) as exc:
            self.req()
        self.assertEqual(exc.exception.detail["code"], "not_draft")

    def test_added_file_only_and_second_edit_to_an_existing_manual_delta(self):
        new = NFR.replace("nfr-demo", "nfr-second")
        text = self.change.read_text(encoding="utf-8").replace(
            "### 2.3.", f"| 1 | nfr | nfr-second | {new} | Новый срок |\n### 2.3.").replace(
                "Нет изменений.", "- `new/nfr-second.md` — Новый срок")
        self.c.write(self.change, text)
        staged = self.c.change / "new/nfr-second.md"
        self.c.write(staged, (DEMO / NFR).read_text(encoding="utf-8").replace("nfr-demo", "nfr-second"))
        initial = self.change.read_bytes()
        target = "nfr-second#NFR-AUDIT-01"
        result = self.submit(self.req("set_deadline", target, deadline_s=20))
        self.assertEqual(result["destination"], "new/nfr-second.md")
        self.assertEqual(self.change.read_bytes(), initial)
        self.assertFalse((self.c.specs / new).exists())
        self.assertIn("deadline_s: 20", staged.read_text(encoding="utf-8"))
        manual = text.replace(suite.fixtures.TARGET, NFR).replace("function | fn-send", "nfr | nfr-demo").replace(
            "## Delivery", "## НФТ NFR-AUDIT-01").replace("\nSent\n", "\ndeadline_s: 6\n")
        self.c.write(self.change, manual)
        self.assertEqual(self.submit(self.req())["before"], {"deadline_s": 6})
        self.assertEqual(self.change.read_text(encoding="utf-8"), manual.replace("deadline_s: 6", "deadline_s: 8"))

    def test_cli_json_and_error_coordinate(self):
        path = self.root / "edit.json"

        def invoke(*args, code=0):
            out, err = StringIO(), StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = editor.main(["--root", str(self.root), *args])
            self.assertEqual(rc, code, out.getvalue() + err.getvalue())
            self.assertFalse(out.getvalue() if code else err.getvalue())
            return json.loads(err.getvalue() if code else out.getvalue())

        read = invoke("read", "send", "tc-int-demo")
        args = ["edit", "send", "--request", str(path)]
        req = parsed("set_observation", AUDIT, read["base_revision"], depends_on=[])
        path.write_text(json.dumps(req), encoding="utf-8")
        report = invoke(*args, code=1)
        self.assertEqual(report["target"], AUDIT)
        error = report["error"]
        self.assertEqual([error[k] for k in ("code", "field", "line", "path", "next")],
                         ["would_drop", "depends_on", read["lines"][AUDIT], CASE, "review_change"])
        req.pop("depends_on")
        path.write_text(json.dumps(dict(req, expect="Сохранена причина.")), encoding="utf-8")
        preview = invoke(*args)
        self.assertEqual(invoke(*args, "--apply", preview["fingerprint"])["status"], "applied")
        self.assertEqual(invoke("read", "send", "tc-int-demo")["base_revision"], preview["after_revision"])
