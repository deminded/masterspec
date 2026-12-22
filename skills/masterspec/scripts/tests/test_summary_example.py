"""Check the distributed example and template, without imposing prose rules on projects."""
from pathlib import Path
import re
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from change_projection import diff_blocks
from evidence_markdown import inline_text, parser
sys.path.pop(0)

SUMMARY = SCRIPTS.parents[1] / "summary"
TEMPLATE = SUMMARY / "templates/summary.md"
EXAMPLE = SUMMARY / "examples/pagination.md"
SOURCE = EXAMPLE.with_name("pagination-change.md")


def sections(path):
    tokens = parser().parse(path.read_text(encoding="utf-8"))
    starts = [i for i, t in enumerate(tokens) if t.type == "heading_open" and t.tag == "h2"]
    return [tokens[a:b] for a, b in zip([0] + starts, starts + [len(tokens)])]


class SummaryExampleTests(unittest.TestCase):
    def test_template_and_example_have_the_same_reading_order(self):
        titles = ["Что меняется в поведении", "Компонентная схема", "AS IS — TO BE по компонентам",
                  "Добавленные или исправленные тест-кейсы", "Затрагиваемые компоненты и существо изменений",
                  "Перечень изменённых артефактов и diff", "Оговорки к текущей редакции change.md"]
        for path in (TEMPLATE, EXAMPLE):
            with self.subTest(path=path):
                parts = sections(path)
                self.assertEqual([inline_text(p[1].content) for p in parts[1:]],
                                 [f"{i}. {title}" for i, title in enumerate(titles, 1)])
                self.assertTrue(any(t.tag == "h1" for t in parts[0]))
                self.assertEqual([parts[3][i + 1].content for i, t in enumerate(parts[3]) if t.type == "th_open"],
                                 ["Компонент / контракт", "AS IS", "TO BE"])
                self.assertEqual([parts[4][i + 1].content for i, t in enumerate(parts[4])
                                  if t.type == "heading_open" and t.tag == "h3"],
                                 ["Параметры развертывания", "Тест-кейсы"])
                self.assertFalse(any(c.type == "code_inline" for p in parts for t in p for c in t.children or []))
                self.assertEqual([(i, t.info) for i, p in enumerate(parts) for t in p
                                  if t.type in ("fence", "code_block") and i != 6], [(2, "mermaid")])
        self.assertEqual([t.content.strip() for t in sections(TEMPLATE)[6][3:]], ["<!-- mspx-diff -->"])

    def test_diagrams_use_distinct_colours_and_put_the_endpoint_on_an_edge(self):
        for path in (TEMPLATE, EXAMPLE):
            with self.subTest(path=path):
                diagram, = [t.content for t in sections(path)[2] if t.type == "fence" and t.info == "mermaid"]
                self.assertRegex(diagram, r"^flowchart\s")
                self.assertRegex(diagram, r'-->\|"[^"]+"\|\s*\w+\(\("\s*"\)\)')
                fills = re.findall(r"classdef\s+\w+\s+fill:(#[0-9a-f]{6})", diagram.lower())
                self.assertEqual(len(set(fills)), 3)

    def test_example_quotes_every_edit_verbatim_and_lists_only_changed_cases(self):
        edits = diff_blocks(SOURCE.read_text(encoding="utf-8"))
        self.assertEqual(len(edits), 6)
        parts = sections(EXAMPLE)
        slugs = [Path(edit["path"]).stem for edit in edits]
        cases = [slug for slug in slugs if slug.startswith("tc-")]
        self.assertCountEqual([case for t in parts[4] for case in re.findall(r"\btc-[a-z0-9-]+", t.content)], cases)
        fences = [t for t in parts[6] if t.type == "fence" and t.info == "diff"]
        self.assertEqual(len(fences), len(edits))
        for edit, fence in zip(edits, fences):
            with self.subTest(path=edit["path"]):
                expected = ["-" + line for line in edit["before"].splitlines()]
                expected.extend("+" + line for line in edit["after"].splitlines())
                self.assertEqual(fence.content.splitlines(), expected)
        paths = [path for t in parts[6] if t.type == "inline" for path in re.findall(r"\*\*([^*]+\.md)\*\*", t.content)]
        self.assertEqual(paths, [e["path"] for e in edits])
