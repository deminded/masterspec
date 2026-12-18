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
    except ImportError as exc:
        requirements = Path(__file__).resolve().with_name("requirements.txt")
        raise ValueError(f'Markdown parser unavailable ({exc}). Run python -m pip install -r "{requirements}"') from exc
    return MarkdownIt("commonmark").enable("table")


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
        self.list_items = set()
        self.headings = set()
        # A fence can be indented relative to a list item or a quotation.
        # Remove code before looking for comments, checkboxes and headings.
        for token in parser().parse("\n".join(lines) + "\n", self.env):
            if token.type == "heading_open" and not token.level:
                self.headings.add(token.map[0])
            elif token.type == "list_item_open":
                self.list_items.add(token.map[0])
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
