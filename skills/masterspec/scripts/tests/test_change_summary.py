"""Summary is a projection for people. Its receipt is separate from the approval chain."""
from importlib.util import module_from_spec, spec_from_file_location
from io import BytesIO, TextIOWrapper
from pathlib import Path
import unittest
from unittest.mock import patch


spec = spec_from_file_location("summary_fixture", Path(__file__).with_name("test_workflow_v4.py"))
fixtures = module_from_spec(spec)
spec.loader.exec_module(fixtures)
flow = fixtures.flow
summary = flow.change_summary
EXAMPLE = summary.TEMPLATE.parents[1] / "examples/pagination.md"


def draft():
    # Keep the authored headings and replace only the teaching example's quotes.
    source = EXAMPLE.read_text(encoding="utf-8")
    return source[:source.index("\n", source.index("## 6."))] + "\n\n<!-- mspx-diff -->\n\n" + source[source.index("## 7."):]


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.c = fixtures.WorkflowTest()
        self.addCleanup(self.c.doCleanups)
        self.c.fixture()
        self.path = self.c.change / "summary.md"

    def run_summary(self, *args, text="", ok=True):
        with patch("sys.stdin", TextIOWrapper(BytesIO(text.encode()), encoding="utf-8")):
            return self.c.cli("summary", *args, ok=ok)

    def save(self, text=None, token=None, ok=True):
        token = token or self.c.cli("status")["summary"]["token"]
        return self.run_summary("--save", token, text=draft() if text is None else text, ok=ok)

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
        self.assertNotIn(summary.DIFF, before)
        self.assertEqual((c.specs / fixtures.TARGET).read_text(encoding="utf-8"), fixtures.ORIGINAL)
        journal = c.change / ".mspx-state.json"
        times = [p.stat().st_mtime_ns for p in (journal, self.path)]
        self.save()
        self.assertEqual([p.stat().st_mtime_ns for p in (journal, self.path)], times)
        body = self.run_summary("--pr-body")["body"]
        self.assertIn(before, body)
        updated = self.save(draft().replace("покупателю", "пользователю"))
        self.assertEqual(updated["checks"], state["checks"])
        previous = "Авторский текст\n\n" + body + "\n\nЗависимости"
        result = self.run_summary("--update-pr", text=previous)["body"]
        self.assertEqual(result, previous.replace(body, self.run_summary("--pr-body")["body"]))
        self.assertIn(self.path.read_text(encoding="utf-8"), result)
        self.assertNotEqual(result, previous)
        self.assertEqual(self.run_summary("--update-pr", text=result)["body"], result)
        self.run_summary("--update-pr", text=result + body, ok=False)
        self.run_summary("--update-pr", text=body.split("<!-- mspx-summary:send:end")[0], ok=False)
        self.run_summary("--update-pr", text=previous.replace(before, before + "Ручной комментарий\n"), ok=False)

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
        self.assertTrue(self.save(draft() + "\nOwner note\n")["pr_ready"])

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
        for invalid in ("", summary.TEMPLATE.read_text(encoding="utf-8"),
                        summary.TEMPLATE.read_text(encoding="utf-8").replace("<KEY>", "send"),
                        draft().replace("## 3.", "## 5."), draft().replace(summary.DIFF, ""),
                        draft().replace("```mermaid", "```text"), draft().replace("|---|---|---|", ""),
                        draft().replace("### Тест-кейсы", ""), draft().replace(summary.DIFF, "```\n" + summary.DIFF + "\n```")):
            with self.subTest(prefix=invalid[:25]):
                self.save(invalid, ok=False)
                self.assertEqual(previous, self.path.read_bytes())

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
