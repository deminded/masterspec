"""Summary is a projection for people. Its receipt is separate from the approval chain."""
from importlib.util import module_from_spec, spec_from_file_location
from io import BytesIO, TextIOWrapper
from pathlib import Path
import json
import unittest
from unittest.mock import patch


spec = spec_from_file_location("summary_fixture", Path(__file__).with_name("test_workflow_v4.py"))
fixtures = module_from_spec(spec)
spec.loader.exec_module(fixtures)
flow = fixtures.flow
summary = flow.change_summary
EXAMPLE = summary.TEMPLATE.parents[1] / "examples/summary/pagination.md"


def draft():
    # The reference example contributes only the authored parts. §6 belongs to the kernel.
    parts = summary.fragments(EXAMPLE.read_text(encoding="utf-8"), summary.headings())
    del parts["diff"]
    return parts


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.c = fixtures.WorkflowTest()
        self.addCleanup(self.c.doCleanups)
        self.c.fixture()
        self.path = self.c.change / "summary.md"

    def run_summary(self, *args, text="", ok=True):
        with patch("sys.stdin", TextIOWrapper(BytesIO(text.encode()), encoding="utf-8")):
            return self.c.cli("summary", *args, ok=ok)

    def save(self, fields=None, token=None, ok=True, reconcile=False):
        token = token or self.c.cli("status")["summary"]["token"]
        flags = ["--reconcile"] if reconcile else []
        return self.run_summary("--patch", token, *flags, text=json.dumps(draft() if fields is None else fields), ok=ok)

    def test_summary_patch_persists_legacy_trail_once(self):
        self.c.staged()
        self.c.planned()
        state = self.save()
        path = self.c.change / ".mspx-state.json"
        journal = json.loads(path.read_bytes())
        del journal["trail"]
        flow.write_json(path, journal)
        restored = self.c.cli("status")
        self.assertNotIn("trail", json.loads(path.read_bytes()))
        self.assertEqual(restored["checks"], state["checks"])
        self.assertEqual(restored["summary"], state["summary"])
        self.save()
        persisted = path.read_bytes()
        self.assertEqual(json.loads(persisted)["trail"], restored["trail"])
        self.save()
        self.assertEqual(path.read_bytes(), persisted)

    def test_first_draft_only_needs_a_proposal(self):
        c = self.c
        c.cli("new")
        c.write(c.change / "proposal.md", "# Why\nDeliver messages.")
        state = self.save({"intro": "# Send", "behavior": "- Deliver messages."})
        self.assertEqual(state["next"], "change")
        self.assertEqual(state["summary"]["state"], "draft")
        self.assertFalse(state["pr_ready"])
        text = self.path.read_text(encoding="utf-8")
        self.assertEqual(text, "# Send\n\n## 1. Что меняется в поведении\n\n- Deliver messages.\n")
        self.save({"diagram": draft()["diagram"]}, ok=False)
        self.run_summary("--pr-body", ok=False)
        self.assertEqual(text, self.path.read_text(encoding="utf-8"))
        self.save({"questions": "Есть ли срок?"})
        self.assertIn("Есть ли срок?", self.path.read_text(encoding="utf-8"))
        self.assertFalse((c.change / "change.md").exists())

    def test_accumulation_and_selective_refresh_across_steps(self):
        c = self.c
        c.staged()
        fields = draft()
        initial = {k: v for k, v in fields.items() if k not in ("cases", "deployment")}
        state = self.save(initial)
        self.assertCountEqual(state["summary"]["pending"], ("cases", "deployment"))
        partial = self.path.read_text(encoding="utf-8")
        self.assertNotIn("## 4.", partial)
        self.assertIn("-Pending\n+Sent", partial)
        c.planned()
        self.assertFalse(c.cli("status")["pr_ready"])
        self.save({"cases": "—"})
        self.run_summary("--pr-body", ok=False)
        self.assertIn("### Тест-кейсы\n\n—", self.path.read_text(encoding="utf-8"))
        state = self.save({"deployment": "—", "questions": "—"})
        self.assertTrue(state["pr_ready"])
        text = self.path.read_text(encoding="utf-8")
        self.assertLess(text.index("### Параметры"), text.index("### Тест-кейсы"))
        for k in ("intro", "behavior", "diagram", "comparison", "artifacts"):
            self.assertIn(fields[k], text)
        tasks = c.change / "tasks.md"
        c.write(tasks, tasks.read_text(encoding="utf-8").replace("Delivery", "Publish"))
        c.cli("record", "tasks")
        status = c.cli("status")
        self.assertCountEqual(status["summary"]["pending"], ("deployment", "questions"))
        state = self.save({"questions": "—"})
        self.assertEqual(state["summary"]["state"], "stale")
        self.assertEqual(state["summary"]["pending"], ["deployment"])
        self.assertFalse(state["pr_ready"])
        self.assertTrue(self.save({"deployment": "Опубликовать."})["pr_ready"])

    def test_author_can_refresh_stale_parts_before_showing_the_approval_draft(self):
        c = self.c
        c.staged(outcome="5 секунд")
        fields = draft()
        del fields["deployment"]  # The owner sees the draft before implementation planning.
        fields["behavior"] = "- Срок доставки — 5 секунд."
        self.save(fields)
        source = c.change / "change.md"
        c.write(source, source.read_text(encoding="utf-8").replace("5 секунд", "8 секунд"))
        c.write_route()
        c.start_review()
        c.write_review()
        status = c.cli("record", "review")
        self.assertEqual(status["next"], "approval")
        self.assertEqual(status["summary"]["state"], "stale")
        self.assertIn("behavior", status["summary"]["pending"])
        self.assertIn("5 секунд", self.path.read_text(encoding="utf-8"))

        # Follow the author step in mspx:continue. Do not register any consent yet.
        fields.update(behavior="- Срок доставки — 8 секунд.", questions="—")
        status = self.save({k: fields[k] for k in status["summary"]["pending"] if k in fields})
        self.assertEqual(status["next"], "approval")
        self.assertEqual(status["summary"]["state"], "draft")
        self.assertEqual(status["summary"]["pending"], ["deployment"])
        shown = self.path.read_text(encoding="utf-8")
        self.assertNotIn("5 секунд", shown)
        self.assertIn("Срок доставки — 8 секунд.", shown)
        self.assertIn("+8 секунд", shown)

    def test_create_update_and_pr_are_separate_from_consent(self):
        c = self.c
        c.staged()
        c.planned()
        state = c.cli("status")
        self.assertFalse(state["pr_ready"])
        self.assertEqual(state["summary"]["state"], "missing")
        self.run_summary("--pr-body", ok=False)
        saved = self.save()
        self.assertTrue(saved["pr_ready"])
        self.assertEqual(saved["checks"], state["checks"])
        self.assertEqual(saved["approval_basis"], state["approval_basis"])
        before = self.path.read_text(encoding="utf-8")
        self.assertIn("-Pending\n+Sent", before)
        self.assertNotIn("<!-- mspx-diff -->", before)
        self.assertEqual((c.specs / fixtures.TARGET).read_text(encoding="utf-8"), fixtures.ORIGINAL)
        journal = c.change / ".mspx-state.json"
        times = [p.stat().st_mtime_ns for p in (journal, self.path)]
        self.save()
        self.assertEqual([p.stat().st_mtime_ns for p in (journal, self.path)], times)
        body = self.run_summary("--pr-body")["body"]
        excerpt = (before[before.index("**Суть в одной фразе.**"):before.index("## 2.")]
                   + before[before.index("## 3."):before.index("## 5.")] + before[before.index("## 7."):])
        self.assertEqual(body.split("\n", 2)[2].removesuffix("<!-- mspx-summary:send:end -->"), excerpt)
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        self.save({"artifacts": "Список изменился"})
        self.assertEqual(self.run_summary("--pr-body")["body"], body)
        question = "Какой размер страницы выбрать для партнёров?"
        updated = self.save({"questions": question})
        self.assertEqual(updated["checks"], state["checks"])
        previous = "Авторский текст\n\n" + body + "\n\nЗависимости"
        result = self.run_summary("--update-pr", text=previous)["body"]
        self.assertEqual(result, previous.replace(body, self.run_summary("--pr-body")["body"]))
        self.assertIn(excerpt.replace(draft()["questions"], question), result)
        self.assertNotIn(draft()["questions"], result)
        self.assertNotEqual(result, previous)
        self.assertEqual(self.run_summary("--update-pr", text=result)["body"], result)
        self.run_summary("--update-pr", text=result + body, ok=False)
        self.run_summary("--update-pr", text=body.split("<!-- mspx-summary:send:end")[0], ok=False)
        self.run_summary("--update-pr", text=previous.replace(excerpt, excerpt + "Ручной комментарий\n"), ok=False)

    def test_pr_includes_only_the_authored_gist_and_sections_1_3_4_7(self):
        full = EXAMPLE.read_text(encoding="utf-8")
        gist = "**Суть в одной фразе.** Первая строка\nи **вторая**."
        intro = ("# Заголовок\n\n> **Суть в одной фразе.** Ложная цитата.\n\n"
                 "```md\n**Суть в одной фразе.** Пример.\n```\n\n"
                 + gist + "\n\nДругой абзац.\n\n")
        source = intro + full[full.index("## 1."):]
        expected = (gist + "\n\n" + full[full.index("## 1."):full.index("## 2.")]
                    + full[full.index("## 3."):full.index("## 5.")] + full[full.index("## 7."):])
        self.assertEqual(summary.pr_excerpt(source), expected)
        with self.assertRaisesRegex(ValueError, "Missing summary content"):
            summary.pr_excerpt(source[:source.index("## 7.")])
        for invalid in ("", "**Суть в одной фразе.**", gist + "\n\n" + gist):
            with self.subTest(gist=invalid), self.assertRaises(ValueError):
                summary.pr_excerpt(source.replace(gist, invalid))

    def test_new_sidecar_destination_must_stay_free(self):
        c = self.c
        c.staged()
        base = "02-specifications/04-apis/external/"
        path = c.change / "change.md"
        row = f"| 1 | api | api-send | {base}api-send.md | Send |\n"
        c.write(path, path.read_text(encoding="utf-8").replace("### 2.3.", row + "### 2.3.").replace(
            "Нет изменений.", "- `new/api-send.md` — API\n- `new/api-send.openapi.yaml` — schema"))
        c.write(c.change / "new/api-send.md", "---\ntype: api\nslug: api-send\nscope: external\n"
                "sidecar: api-send.openapi.yaml\nsidecar_format: openapi\n---\n# Send\n")
        c.write(c.change / "new/api-send.openapi.yaml", "openapi: 3.0.0\n")
        token = self.save()["summary"]["token"]
        self.assertIn("+openapi: 3.0.0", self.path.read_text(encoding="utf-8"))
        c.write(c.specs / base / "api-send.openapi.yaml", "openapi: 3.1.0\n")
        self.assertEqual(c.cli("status")["summary"]["state"], "stale")
        self.assertIn("changed", self.save(token=token, ok=False)["error"])
        self.assertIn("ADDED sidecar already exists", self.save(ok=False)["error"])

    def test_change_during_projection_does_not_stamp_the_wrong_revision(self):
        c = self.c
        c.staged()
        original = summary.render

        def edit(*args):
            output = original(*args)
            c.write(c.change / "proposal.md", "Updated by another author")
            return output

        with patch.object(summary, "render", side_effect=edit):
            self.assertIn("changed", self.save(ok=False)["error"])
        self.assertFalse(self.path.exists())

    def test_stale_sources_and_manual_edits_are_not_silently_overwritten(self):
        c = self.c
        c.staged("implementation")
        c.planned("implementation")
        token = self.save()["summary"]["token"]
        original = self.path.read_bytes()
        for path in [c.change / f for f in ("change.md", "proposal.md", "test-plan.md", "design.md",
                                             "tasks.md", "verify-report.md", "new/added.md")] + [
                c.specs / "00-glossary.md", c.specs / fixtures.TARGET]:
            with self.subTest(path=path):
                data = path.read_bytes() if path.exists() else None
                path.parent.mkdir(exist_ok=True)
                path.write_bytes((data or b"") + b"\nExtra\n")
                self.assertEqual(c.cli("status")["summary"]["state"], "stale")
                self.run_summary("--pr-body", ok=False)
                self.save(token=token, ok=False)
                self.assertEqual(self.path.read_bytes(), original)
                if data is None:
                    path.unlink()
                else:
                    path.write_bytes(data)
        self.assertTrue(c.cli("status")["pr_ready"])
        edited = original + b"\nOwner note\n"
        self.path.write_bytes(edited)
        current = c.cli("status")
        self.assertEqual(current["summary"]["state"], "edited")
        self.assertEqual(current["checks"]["approval"], "pass")
        self.run_summary("--pr-body", ok=False)
        self.save(token=token, ok=False)
        self.assertEqual(self.path.read_bytes(), edited)
        self.save({"cases": "—"}, ok=False)
        self.assertTrue(self.save({"cases": "—"}, reconcile=True)["pr_ready"])
        self.assertIn("Owner note", self.path.read_text(encoding="utf-8"))

    def test_refresh_replaces_the_diff_but_cannot_approve_a_new_change(self):
        c = self.c
        c.staged()
        self.assertFalse(self.save()["pr_ready"])
        self.run_summary("--pr-body", ok=False)
        c.planned()
        self.save()
        change = c.change / "change.md"
        c.write(change, change.read_text(encoding="utf-8").replace("Sent", "Queued"))
        self.assertEqual(c.cli("status")["summary"]["state"], "stale")
        state = self.save()
        self.assertFalse(state["pr_ready"])
        self.assertEqual(state["checks"]["approval"], "stale")
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("-Pending\n+Queued", text)
        self.assertNotIn("+Sent", text)

    def test_missing_canon_or_broken_draft_does_not_replace_the_file(self):
        c = self.c
        c.cli("new")
        self.save(ok=False)
        self.assertFalse(self.path.exists())
        c.staged()
        self.save()
        previous = self.path.read_bytes()
        for invalid in ("", {}, {"behavior": " "}, {"comparison": []}, {"intro": "# <KEY>"},
                        {"diagram": "```text\nchart\n```"}, {"comparison": "Без таблицы"},
                        {"questions": "<!-- mspx-summary:send:start -->"}, {"questions": "## 5. Заголовок"},
                        {"diff": "Fake"}, {"behavior": "```"}):
            with self.subTest(fields=invalid):
                self.save(invalid, ok=False)
                self.assertEqual(previous, self.path.read_bytes())

    def test_manual_changes_cannot_erase_required_parts_on_an_unrelated_patch(self):
        c = self.c
        c.staged()
        c.planned()
        self.save()
        old = self.path.read_text(encoding="utf-8")
        for field in ("intro", "behavior", "artifacts"):
            with self.subTest(field=field):
                edited = old.replace(draft()[field], "")
                self.path.write_text(edited, encoding="utf-8")
                self.save({"questions": "—"}, reconcile=True, ok=False)
                self.assertEqual(self.path.read_text(encoding="utf-8"), edited)
                self.run_summary("--pr-body", ok=False)

    def test_summary_is_read_only_after_sync_and_not_a_release_gate(self):
        c = self.c
        c.staged()
        c.planned()
        self.save()
        c.integrate()
        c.publish()
        previous = self.path.read_bytes()
        self.assertEqual(c.cli("status")["summary"]["state"], "frozen")
        self.save(ok=False)
        self.run_summary("--pr-body", ok=False)
        self.assertEqual(previous, self.path.read_bytes())
        c.verified()
        self.assertEqual(c.certified()["next"], "release-complete")

    def test_added_removed_and_nested_backticks_are_quoted_as_data(self):
        old = {"removed.md": "До\n".encode(), "old.md": b"old\n", "same.md": b"untouched"}
        new = {"added.md": "После\n".encode(), "old.md": b"```sql\nselect 1\n```\n", "same.md": b"untouched"}
        patch_text = summary.changes(old, new)
        self.assertIn("**removed.md** — REMOVED", patch_text)
        self.assertIn("**added.md** — ADDED", patch_text)
        self.assertIn("+После", patch_text)
        self.assertIn("-До", patch_text)
        self.assertIn("````diff", patch_text)
        self.assertNotIn("same.md", patch_text)
        self.assertEqual([t.info for t in summary.parser().parse(patch_text) if t.type == "fence"], ["diff"] * 3)
