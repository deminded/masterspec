"""Markdown structure for test evidence. Preserve source lines for strict row and ID checks."""
from __future__ import annotations

from functools import cache
from html.parser import HTMLParser
from pathlib import Path
import re
from typing import NamedTuple

from change_projection import body_start, require, visible_lines


@cache
def parser():
    try:
        from markdown_it import MarkdownIt
        from markdown_it.rules_inline import html_inline
    except ImportError as exc:
        requirements = Path(__file__).resolve().with_name("requirements.txt")
        raise ValueError(f'Markdown parser unavailable ({exc}). Run python -m pip install -r "{requirements}"') from exc

    def located_html(state, silent):
        # Inline tokens lack line maps, and a code span can swallow a line
        # break. Capture the position while the original paragraph is available.
        pos = state.pos
        if not html_inline(state, silent):
            return False
        if not silent:
            state.tokens[-1].meta["first_line"] = state.src.find("\n", 0, pos) == -1
        return True

    md = MarkdownIt("commonmark").enable("table")
    md.inline.ruler.at("html_inline", located_html)
    return md


def inline_text(text: str, env=None, *, omit_links=False) -> str:
    """Read displayed IDs across emphasis, code spans, entities and link labels."""
    parts = []
    linked = False
    for token in parser().parseInline(text, env)[0].children:
        if token.type in ("link_open", "link_close"):
            linked = token.type == "link_open"
        elif token.type in ("text", "code_inline") and not (linked and omit_links):
            parts.append(token.content)
    return "".join(parts)


class _InlineHTML(HTMLParser):
    """Track code and hidden containers across the inline HTML tags of a paragraph."""

    def __init__(self):
        super().__init__()
        self.hidden = []
        self.code_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == "code":
            self.code_depth += 1
        if (tag in ("pre", "script", "style", "textarea", "template", "title")
                or (self.hidden and self.hidden[-1] == tag) or "hidden" in dict(attrs)):
            self.hidden.append(tag)

    def handle_endtag(self, tag):
        if tag == "code" and self.code_depth:
            self.code_depth -= 1
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()


class Paragraph(NamedTuple):
    end: int
    text: str
    prose: str  # Link labels masked at the same offsets as in text.


def _step_paragraph(token) -> tuple[Paragraph, list[str]]:
    """Read fields and anchors from the same inline tokens.

    Lists and quotations supply paragraphs without container punctuation.
    Links supply their visible labels for address resolution, but a link
    alone cannot be the observation. Keep only the field labels in bold.
    """
    parts, prose, comments = [], [], []
    html = _InlineHTML()
    linked = False
    children = token.children
    for i, child in enumerate(children):
        if child.type == "html_inline":
            if child.content.startswith("<!--"):
                if not html.hidden and not html.code_depth and child.meta["first_line"]:
                    comments.append(child.content)
            elif re.match(r"</?[a-zA-Z]", child.content):
                html.feed(child.content)
            continue
        if child.type in ("link_open", "link_close"):
            linked = child.type == "link_open"
            continue
        if html.hidden:
            continue
        if child.type in ("softbreak", "hardbreak"):
            value = "\n"
        elif child.type in ("text", "code_inline"):
            value = child.content
            if (value in ("Действие:", "Тестовые данные:", "Ожидаемый результат:")
                    and i and i + 1 < len(children) and children[i - 1].type == "strong_open"
                    and children[i - 1].markup == "**" and children[i + 1].type == "strong_close"):
                value = "**" + value + "**"
        else:
            continue
        parts.append(value)
        prose.append(" " * len(value) if linked else value)
    return Paragraph(token.map[1], "".join(parts), "".join(prose)), comments


class Document:
    def __init__(self, text: str):
        lines = text.splitlines()
        start = body_start(lines)
        lines[:start] = [""] * start
        self.env = {}
        self.nested_tables = set()
        self.table_rows = set()
        self.list_items: dict[int, int] = {}  # start -> exclusive end
        self.item_comments: dict[int, list[str]] = {}
        self.headings = set()
        self.sections: dict[int, str] = {}  # top-level H1 resets the current H2
        self.heading_tails = set()
        self.step_lines: set[int] = set()
        self.nested_headings = set()
        self.paragraphs: dict[int, Paragraph] = {}
        # A fence can be indented relative to a list item or a quotation.
        # Remove code before looking for comments, checkboxes and headings.
        tokens = parser().parse("\n".join(lines) + "\n", self.env)
        step_start = None
        for i, token in enumerate(tokens):
            if token.type == "heading_open" and token.level:
                self.nested_headings.add(token.map[0])
            elif token.type == "heading_open":
                begin, end = token.map
                self.headings.add(begin)
                if token.tag in ("h1", "h2"):
                    # The inline content excludes both ATX and Setext delimiters.
                    title = _step_paragraph(tokens[i + 1])[0].text if token.tag == "h2" else ""
                    self.sections[begin] = title.replace("\n", " ").strip()
                    if step_start is not None:
                        self.step_lines.update(range(step_start, begin))
                    step_start = end if self.sections[begin] == "Шаги выполнения" else None
                    self.heading_tails.update(range(begin + 1, end))
            elif token.type == "list_item_open":
                begin, end = token.map
                self.list_items[begin] = end
            elif step_start is not None and token.type == "inline" and tokens[i - 1].type == "paragraph_open":
                begin = token.map[0]
                self.paragraphs[begin], comments = _step_paragraph(token)
                if begin in self.list_items:
                    self.item_comments[begin] = comments
            elif token.type == "table_open" and token.level:
                self.nested_tables.add(token.map[0])
            elif token.type == "tr_open":
                self.table_rows.add(token.map[0])
            elif token.type in ("fence", "code_block") or (
                    token.type == "html_block" and re.match(r"\s*<(?:pre|script|style|textarea)\b", token.content, re.I)):
                begin, end = token.map
                if token.type == "fence":
                    require(end - begin == token.content.count("\n") + 2, "unterminated code fence")
                lines[begin:end] = [""] * (end - begin)
        if step_start is not None:
            self.step_lines.update(range(step_start, len(lines)))
        # Keep the original line count even when the last line was masked.
        self.lines = visible_lines("\n".join(lines) + "\n")[1] if lines else []

    def case_lines(self):
        """Use visible paragraphs in the step section and preserve source indices."""
        for i, line in enumerate(self.lines):
            if i in self.heading_tails:
                yield ""
            elif i in self.step_lines:
                yield self.paragraphs[i].text if i in self.paragraphs else ""
            else:
                yield line
