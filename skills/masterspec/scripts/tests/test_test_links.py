"""Use real Git history to check release, submodule and external test diffs."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import test_links
sys.path.pop(0)


CASE = """# Validation
## Шаги выполнения
1. **Действие:** Запросите список. <!-- step:invalid-size -->
   **Тестовые данные:** page_size=150
   **Ожидаемый результат:** HTTP 403
"""
LINK = "// mspx:tc tc-int-validation#invalid-size\n"
LEGACY = 'func TestLegacy(t *testing.T) { t.Log("before") }\n'
TEST = '''func TestPage(t *testing.T) {
    // } and func TestFake(t *testing.T) {}
    t.Log(`}`, '{', "}", "quoted \\" brace }") /* { */
    t.Run("reject", func(t *testing.T) { checkSize(t, 150) })
}
'''


class TestLinks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name).resolve() / "parent"
        self.project = self.repo / "tenant"
        self.case = self.project / "openspec/specs/02-specifications/08-test-cases/tc-int-validation.md"
        self.case.parent.mkdir(parents=True)
        self.case.write_text(CASE, encoding="utf-8")
        self.source = self.repo / "page size_test.go"
        self.source.write_text(LEGACY)
        self.git(self.repo, "init", "-q")
        self.fork = self.commit(self.repo)
        self.bases = test_links.capture_bases(self.project, [".."], self.fork)

    @staticmethod
    def git(root, *args):
        return subprocess.check_output(["git", "-C", str(root), "-c", "user.name=Tester",
                                        "-c", "user.email=test@example.invalid", *args],
                                       stderr=subprocess.DEVNULL, text=True).strip()

    def commit(self, root):
        self.git(root, "add", "-A")
        self.git(root, "commit", "-qm", "test change")
        return self.git(root, "rev-parse", "HEAD")

    def check(self, bases=None, **options):
        bases = self.bases if bases is None else bases
        return "\n".join(test_links.check(self.project, list(bases), bases, **options))

    def test_typescript_template_and_python_source_encoding(self):
        (self.repo / "sample.test.ts").write_text(
            "const sample = `\n" + LINK + "`;\n/*\n" + LINK + "*/\n" + LINK + "it('real', () => {});\n")
        (self.repo / "test_size.py").write_bytes(
            ("# coding: cp1251\n# mspx:tc tc-int-validation#invalid-size\n"
             "def test_size():\n    assert 'лимит'\n").encode("cp1251"))
        base = self.commit(self.repo)
        markers = {}
        self.assertEqual(self.check({"..": base}, tests_by_step=markers), "")
        self.assertEqual(set(markers["tc-int-validation#invalid-size"]), {"../sample.test.ts:7", "../test_size.py:2"})

    def test_javascript_inventory_distinguishes_nested_templates_and_regex_literals(self):
        fake = LINK.replace("invalid-size", "example")
        (self.repo / "nested.test.ts").write_text(
            "const s = `outer ${`inner\n" + fake + "`}`;\n"
            "const t = `outer ${{value: `\\`\n" + fake + "`}.value}\n" + fake + "`;\n"
            + LINK + "it('real', () => {});\n", encoding="utf-8")
        (self.repo / "sample.test.js").write_text(
            "const token = /`/;\n" + LINK + "require('node:assert').ok(token.test('`'));\n",
            encoding="utf-8")
        self.commit(self.repo)
        expected = {"tc-int-validation#invalid-size": ["../nested.test.ts:9", "../sample.test.js:2"]}
        self.assertEqual(test_links.inventory(self.project, [".."]), expected)
        markers = {}
        self.assertEqual(self.check(tests_by_step=markers), "")
        self.assertEqual(markers, expected)

    def test_javascript_marker_positions_after_division_regex_and_template_expressions(self):
        fake = LINK.replace("invalid-size", "example")
        for before in (r"const re = /[`/]/gi;", r"const re = /a\/`/;", "function re() { return /`/; }",
                       "if (valid(x)) /`/.test(x);", "const n = count(x) / 2;", "const n = 10 / 2 / 1;", "const c = `${/`/.test('`')}`;",
                       "const c = `${(() => { /* } */ return '}'; })()}`;"):
            with self.subTest(before=before):
                code = before + "\nconst s = `\n" + fake + "`;\n" + LINK
                self.assertEqual(list(test_links._markers(Path("suite.tsx"), code)),
                                 [("suite.tsx:5", "tc-int-validation#invalid-size")])

    def test_only_changed_tests_and_subtests_including_later_commits(self):
        self.source.write_text(LEGACY + TEST)
        self.assertIn("commit test changes", self.check())
        self.commit(self.repo)
        (self.repo / "note").write_text("no tests in this commit")
        self.commit(self.repo)
        errors = self.check()
        self.assertIn("TestPage: missing", errors)
        self.assertNotIn("TestLegacy", errors)
        self.assertNotIn("TestFake", errors)
        baseline = {"..": self.git(self.repo, "rev-parse", "HEAD")}
        self.source.write_text(LEGACY + TEST.replace("150", "101"))
        self.commit(self.repo)
        self.assertIn("TestPage: missing", self.check(baseline))

    def test_links_resolve_only_to_published_actions(self):
        self.source.write_text(LEGACY + LINK + TEST)
        self.commit(self.repo)
        self.assertEqual(self.check(), "")
        self.case.write_text(CASE.replace("invalid-size", "other"), encoding="utf-8")
        self.assertIn("invalid-size", self.check())
        self.case.unlink()
        self.assertIn("missing test case", self.check())
        self.source.write_text(LEGACY + LINK.replace("#invalid-size", "") + TEST)
        self.commit(self.repo)
        self.assertIn("expected tc-int", self.check())

    def test_suite_methods_are_compared_per_receiver(self):
        self.source.write_text("func (s *HeaderSuite) TestInvalidPage() {}\n"
                               + LINK + "func (s *BodySuite) TestInvalidPage() {}\n")
        self.commit(self.repo)
        errors = self.check()
        self.assertIn("HeaderSuite.TestInvalidPage: missing", errors)
        self.assertNotIn("BodySuite.TestInvalidPage", errors)

    def test_unit_only_requires_reason_and_marker_is_scoped_to_its_function(self):
        for reason, blocked in [("", True), ("TODO later", True), ("Checks mock cleanup", False)]:
            self.source.write_text("// mspx:unit-only " + reason + "\n" + TEST + LEGACY)
            self.commit(self.repo)
            self.assertEqual("requires a specific reason" in self.check(), blocked)
        self.source.write_text(LINK + LEGACY + TEST)
        self.commit(self.repo)
        self.assertIn("TestPage: missing", self.check())

    def test_empty_external_repo_and_opt_in_markers(self):
        external = self.repo.parent / "other"
        external.mkdir()
        self.git(external, "init", "-q")
        bases = test_links.capture_bases(self.project, ["../../other"], self.fork)
        (external / "main.txt").write_text("pending")
        self.assertEqual(self.check(bases), "")
        (external / "PageTests.kt").write_text(LINK.replace("invalid-size", "unknown"))
        self.commit(external)
        self.assertEqual(test_links.capture_bases(self.project, list(bases), self.fork, bases), bases)
        self.assertIn("unknown", self.check(bases))

    def test_cli_uses_workflow_roots_and_emits_reverse_index(self):
        change = self.project / "openspec/changes/size"
        change.mkdir(parents=True)
        metadata = change / ".openspec.yaml"
        metadata.write_text(json.dumps({"schema": "masterspec-v4", "mspx_code_roots": [".."],
                                        "mspx_test_bases": self.bases}))
        self.source.write_text(LEGACY + LINK + TEST)
        (self.repo / "Validation.kt").write_text("package test\n" + LINK)
        self.commit(self.repo)
        cmd = [sys.executable, "-X", "utf8", str(SCRIPTS / "test_links.py"), "--root", str(self.project), "size"]
        report = json.loads(subprocess.check_output(cmd))
        self.assertEqual(report["tests_by_step"], {
            "tc-int-validation#invalid-size": ["../Validation.kt:2", "../page size_test.go::TestPage"]})
        metadata.write_text("schema: legacy\n")
        result = subprocess.run(cmd, capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("MasterSpec 4", json.loads(result.stdout)["errors"][0])

    def test_selected_or_implicit_gitlink_diff_uses_release_pin(self):
        service = self.repo / "service"
        service.mkdir()
        self.git(service, "init", "-q")
        (service / "page_test.go").write_text(LEGACY)
        pin = self.commit(service)
        fork = self.commit(self.repo)
        (service / "page_test.go").write_text(LEGACY + TEST)
        self.commit(service)
        self.git(self.repo, "add", "service")
        self.assertIn("commit the submodule pin", self.check({"..": fork}))
        self.commit(self.repo)
        bases = test_links.capture_bases(self.project, ["..", "../service"], fork)
        self.assertEqual(bases["../service"], pin)
        self.assertEqual(self.check(bases).count("TestPage: missing"), 1)
        self.assertIn("TestPage: missing", self.check({"..": fork}))
        service.rename(self.repo.parent / "parked")
        warnings = []
        self.assertEqual(self.check({"..": fork}, warnings=warnings), "")
        self.assertIn("tests not checked", warnings[0])

    def test_inventory_preserves_unchanged_sources_and_warns_about_older_broken_links(self):
        self.source.write_text(LEGACY + LINK + TEST)
        python = ('"""\n# mspx:tc tc-int-validation#example\n"""\n'
                  '# mspx:tc tc-int-validation#invalid-size\ndef test_size(): pass\n')
        (self.repo / "test_size.py").write_text(python)
        (self.repo / "size_test.ts").write_text("// valid test\n" + LINK)
        (self.repo / "older.kt").write_text(LINK.replace("invalid-size", "old"))
        (self.project / "openspec/probe.py").write_text(python)
        base = self.commit(self.repo)
        (self.repo / "unrelated.txt").write_text("no tests changed")
        self.commit(self.repo)
        tests, warnings = {}, []
        self.assertEqual(self.check({"..": base}, tests_by_step=tests, warnings=warnings), "")
        self.assertEqual(tests, {"tc-int-validation#invalid-size": [
            "../page size_test.go::TestPage", "../size_test.ts:2", "../test_size.py:4"]})
        self.assertEqual(len(warnings), 1)
        self.assertIn("tc-int-validation#old", warnings[0])

    def test_full_inventory_reads_implicit_gitlink_at_its_pin_and_selected_root_at_its_head(self):
        service = self.repo / "service"
        service.mkdir()
        self.git(service, "init", "-q")
        source = service / "page_test.go"
        source.write_text(LINK + TEST)
        self.commit(service)
        self.commit(self.repo)
        source.write_text(LINK.replace("invalid-size", "changed") + TEST)
        self.commit(service)
        location = ["../service/page_test.go::TestPage"]
        self.assertEqual(test_links.inventory(self.project, [".."]),
                         {"tc-int-validation#invalid-size": location})
        self.assertEqual(test_links.inventory(self.project, ["..", "../service"]),
                         {"tc-int-validation#changed": location})


if __name__ == "__main__":
    unittest.main()
