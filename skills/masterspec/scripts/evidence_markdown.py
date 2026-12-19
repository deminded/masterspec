"""Markdown structure for test evidence. Preserve source lines for strict row and ID checks."""
from __future__ import annotations

from functools import cache
from pathlib import Path
import re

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
        # A fence can be indented relative to a list item or a quotation.
        # Remove code before looking for comments, checkboxes and headings.
        for token in parser().parse("\n".join(lines) + "\n", self.env):
            if token.type == "heading_open" and not token.level:
                self.headings.add(token.map[0])
            elif token.type == "list_item_open":
                begin, end = token.map
                self.list_items[begin] = end
            elif token.type == "inline" and token.map and token.map[0] in self.list_items:
                self.item_comments[token.map[0]] = [
                    child.content for child in token.children
                    if child.type == "html_inline" and child.meta["first_line"] and child.content.startswith("<!--")
                ]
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
        # Keep the original line count even when the last line was masked.
        self.lines = visible_lines("\n".join(lines) + "\n")[1] if lines else []
