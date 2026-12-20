"""The optional evidence migration can leave a whole document untouched for its owner."""
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "tests"))
import test_workflow_v4 as fixtures
import case_migration
from case_index import CaseIndex, case_ledger, read_snapshot
from evidence_commands import Problem, decode
from evidence_migration import inventory, migrate

EXAMPLES = SCRIPTS.parent / "examples"
FACTORY = EXAMPLES / "operational-envelope-factory"
DEMO = EXAMPLES / "evidence-md-v1"
ACCEPT = "tc-acc-checksum"
CASE = f"01-requirements/08-test-cases/{ACCEPT}.md"
INT = "tc-int-send-notification"
SEND = f"02-specifications/08-test-cases/{INT}.md"
NFR = "01-requirements/03-nfr/nfr-demo.md"
LIMIT = "nfr-demo#NFR-AUDIT-01"


class ConversionTests(unittest.TestCase):
    def test_current_files_are_not_normalized(self):
        records, changes = inventory(read_snapshot(DEMO))
        self.assertEqual([r["action"] for r in records], ["current"] * 3)
        self.assertEqual(changes, {})

    def test_preserves_grouped_outcomes_surface_order_and_case_context(self):
        src = read_snapshot(FACTORY)
        # Owner supplies the missing basis, never the converter.
        src[SEND] = src[SEND].replace("ещё нет.".encode(), "ещё нет. -> fn-send-notification#AC-01".encode())
        rows, changes = inventory(src, [INT])
        self.assertEqual(rows[0]["action"], "draft", rows)
        new = CaseIndex({**src, **changes})
        self.assertEqual(new.case(SEND).errors, [])
        self.assertEqual(new.case(SEND).surfaces, CaseIndex(src).case(SEND).surfaces)
        results = new.case(SEND).observed_steps["status"].observations
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].refs, ("fn-send-notification#AC-02", "tc-flt-send-notification/FLT-000"))
        self.assertEqual(results[0].depends_on, ())
        self.assertIn("Условия и границы проверки", new.case(SEND).preconditions)

    def test_cannot_disappear_inside_a_hidden_comment_table_or_after_a_step(self):
        src = read_snapshot(FACTORY)
        text = src[CASE].decode("utf-8-sig")
        for extra in ("<!-- Ручное уточнение -->", "| Сумма | Повтор |", "    Ещё один исход.", "### Уточнение"):
            changed = text.replace("## Постусловия", extra + "\n\n## Постусловия")
            with self.subTest(extra=extra):
                rows, files = inventory({**src, CASE: changed.encode()}, [ACCEPT])
                self.assertEqual((rows[0]["action"], files), ("review", {}))

    def test_only_explicit_deadlines_can_be_converted_and_all_values_must_roundtrip(self):
        data = read_snapshot(DEMO)
        header = data[NFR].decode().split("# Срок")[0].replace("evidence: md-v1", "")
        first = "- NFR-AUDIT-01: deadline_s: 5\n"
        data[NFR] = (header + first + "- NFR-LAG-01. deadline_s: 8").encode()
        rows, changes = inventory(data, ["nfr-demo"])
        self.assertEqual(rows[0]["action"], "draft", rows)
        self.assertEqual(decode("nfr-demo", changes[NFR]).values,
                         {LIMIT: {"deadline_s": 5}, "nfr-demo#NFR-LAG-01": {"deadline_s": 8}})
        self.assertFalse(changes[NFR].endswith(b"\n"))
        for title in ("# Нефункциональные требования", "# НФТ", "# NFR", "# nfr-demo"):
            with self.subTest(title=title):
                src = (header + title + "\n\n" + first).replace("\n", "\r\n").encode("utf-8-sig")
                rows, changes = inventory({**data, NFR: src}, ["nfr-demo"])
                self.assertEqual(rows[0]["action"], "draft", rows)
                self.assertIn((title + "\r\n\r\n## НФТ NFR-AUDIT-01").encode(), changes[NFR])
        for bad in ("5 с", "deadline_s: 0", "deadline_s: 8\r\n  для новых клиентов", "через 5 минут",
                    "deadline_s: 3\n- NFR-LAG-01: deadline_s: 4"):
            data[NFR] = (header + first + "- NFR-LAG-01: " + bad).encode()
            with self.subTest(bad=bad):
                rows, changes = inventory(data, ["nfr-demo"])
                self.assertEqual((rows[0]["action"], changes), ("review", {}))

    def test_deadlines_must_not_leave_their_scope(self):
        data = read_snapshot(DEMO)
        header = data[NFR].decode().split("# Срок")[0].replace("evidence: md-v1", "")
        first = "- NFR-AUDIT-01: deadline_s: 5\n"
        other = "- NFR-LAG-01: deadline_s: 8\n"
        for extra in ("## Только для повторного запроса", "### Retries", "# Только для А", "# НФТ: при отказе",
                      "Другие клиенты\n---", "# NFR\n\n# NFR", "Условие.", "<!-- retry -->",
                      "## НФТ", "> Условие", "## A\n\n### B", "<h2>On retry</h2>"):
            for body in (extra + "\n\n" + first, first + "\n" + extra + "\n",
                         first + "\n" + extra + "\n\n" + other):
                with self.subTest(body=body):
                    src = (header + body).encode()
                    rows, changes = inventory({**data, NFR: src}, ["nfr-demo"])
                    self.assertEqual((rows[0]["action"], changes), ("review", {}))


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.c = fixtures.WorkflowTest()
        self.addCleanup(self.c.doCleanups)
        self.c.fixture(open_release=False)
        self.root, self.specs = self.c.root, self.c.specs
        shutil.copytree(FACTORY, self.specs, dirs_exist_ok=True)
        self.case = self.specs / CASE
        src = self.case.read_text(encoding="utf-8").replace("status: draft", "status: actual")
        self.case.write_bytes(src.replace("\n", "\r\n").encode("utf-8-sig"))
        self.c.commit("Before migration")

    def test_conditional_scope_blocks_the_whole_selected_batch(self):
        src = read_snapshot(DEMO)[NFR].decode().split("## НФТ")[0].replace("evidence: md-v1", "")
        src = src.replace("# Срок регистрации причины отказа", "# Нефункциональные требования")
        src += "## Только для повторного запроса\n\n- NFR-AUDIT-01: deadline_s: 5\n"
        (self.specs / NFR).write_bytes(src.encode())
        self.c.commit("Add a conditional deadline")
        before = read_snapshot(self.specs)
        selection = ["nfr-demo", ACCEPT]
        report = migrate(self.root, selection)
        self.assertEqual((report["status"], report["manual"], report["changed"]), ("review", ["nfr-demo"], 1))
        row = next(x for x in report["files"] if x["slug"] == "nfr-demo")
        self.assertIn(f"line {src.splitlines().index('## Только для повторного запроса') + 1}: review deadline scope",
                      row["reason"])
        with self.assertRaises(Problem) as exc:
            migrate(self.root, selection, report["fingerprint"])
        self.assertEqual(exc.exception.detail["code"], "manual_review")
        self.assertEqual(read_snapshot(self.specs), before)

    def test_owner_selection_mandatory_and_second_inventory_is_empty(self):
        before = read_snapshot(self.specs)
        report = migrate(self.root)
        self.assertEqual(len(report["manual"]), 6)
        self.assertEqual(report["changed"], 5)
        self.assertEqual(len(report["review_required"]), 12)
        self.assertEqual(report["status"], "review")
        with self.assertRaisesRegex(Problem, "inspected"):
            migrate(self.root, approval=report["fingerprint"])
        self.assertEqual(read_snapshot(self.specs), before)
        selection = [row["slug"] for row in report["files"] if row["action"] == "draft"]
        subset = migrate(self.root, selection)
        self.assertTrue(subset["reindex_required"])
        self.assertEqual(subset["status"], "planned")
        result = migrate(self.root, selection, subset["fingerprint"])
        self.assertEqual(result["status"], "migrated")
        self.assertEqual(len(result["published"]), 5)
        after = read_snapshot(self.specs)
        ledger = case_ledger(CaseIndex(before), CaseIndex(after))
        self.assertEqual(len(ledger), 5)
        for entry in ledger.values():
            self.assertEqual(entry["before"], entry["after"])
        self.assertTrue(after[CASE].startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"status: draft\r\n", after[CASE])
        self.assertNotIn(b"\n", after[CASE].replace(b"\r\n", b""))
        second = migrate(self.root, selection)
        self.assertEqual((second["changed"], second["status"]), (0, "unchanged"))
        self.assertEqual(migrate(self.root, selection, second["fingerprint"]), second)
        self.assertEqual(read_snapshot(self.specs), after)

    def test_wrong_ticket_registered_release_and_failed_second_write(self):
        selection = [ACCEPT, "tc-acc-notification-retry"]
        before = read_snapshot(self.specs)
        token = migrate(self.root, selection)["fingerprint"]
        with self.assertRaisesRegex(Problem, "changed"):
            migrate(self.root, [ACCEPT], token)
        original = case_migration.replace_file

        def fail_second(path, expected, prepared):
            if path.name.endswith("-retry.md"):
                raise OSError("second write interrupted")
            original(path, expected, prepared)

        with patch.object(case_migration, "replace_file", side_effect=fail_second):
            with self.assertRaisesRegex(OSError, "second write interrupted"):
                migrate(self.root, selection, token)
        self.assertFalse(list(self.specs.rglob(".mspx-cases-*")))
        self.assertEqual(read_snapshot(self.specs), before)
        fixtures.flow.release.start(self.root, "one")
        self.assertIn("before release start", migrate(self.root, selection)["preview_only"])
        with self.assertRaisesRegex(ValueError, "before release start"):
            migrate(self.root, selection, token)
        self.assertEqual(read_snapshot(self.specs), before)
