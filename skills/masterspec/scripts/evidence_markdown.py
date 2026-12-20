"""Markdown structure for test evidence. Preserve source lines for strict row and ID checks."""
from __future__ import annotations

from functools import cache
from html.parser import HTMLParser
from itertools import accumulate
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


class ReportCell(NamedTuple):
    visible: str
    prose: str
    receipt: bool


def report_cell(text, env) -> ReportCell:
    """Keep a run reference distinct from the author's actual observation."""
    visible, prose = [], []
    linked = receipt = False
    for token in parser().parseInline(text, env)[0].children:
        if token.type == "link_open":
            linked = True
            href = token.attrGet("href") or ""
            receipt |= bool(href.strip("#./ "))
        elif token.type == "link_close":
            linked = False
        elif token.type == "html_inline":
            if not re.fullmatch(r"<br\s*/?>", token.content, re.I):
                return ReportCell("", "", False)
            visible.append("\n")
            prose.append("\n")
        elif token.type in ("text", "code_inline"):
            visible.append(token.content)
            if not linked:
                prose.append(token.content)
    return ReportCell("".join(visible).strip(), "".join(prose).strip(), receipt)


class Paragraph(NamedTuple):
    end: int
    text: str
    prose: str  # Links and table headings masked at the same offsets as in text.
    rows: tuple[tuple[int, int], ...] = ()  # assertion spans: labels, individual cells and whole rows


def basis_column(title: str) -> bool:
    """Only an explicit basis column shares the outcome of the whole row."""
    return title.casefold().strip(" .:") in {
        "основание", "основания", "норма", "нормы", "ссылка", "ссылки",
        "basis", "bases", "source", "sources", "reference", "references", "refs",
    }


def result_column(title: str) -> bool:
    """Only an explicit outcome or measurement column can support a row's references."""
    name = " ".join(title.casefold().strip(" .:").split())
    return bool(re.fullmatch(
        r"(?:(?:ожидаемый|фактический|expected|actual) )?(?:итог|исход|результат|ответ|статус|отказ|"
        r"код(?: ответа| ошибки)?|http[- ](?:код|статус)|result|outcome|response|status|code|http status)"
        r"|ожидание|ожидается|наблюдение|факт|expected|actual|(?:ожидаемое |фактическое )?значение"
        r"|(?:число|количество|кол-во|count)(?: [\w-]+){0,3}"
        r"|(?:срок|окно|длительность|время(?: ответа| обработки)?|duration|elapsed_s)(?:,? (?:мс|с|сек|мин|ms|s))?", name))


class _HTML(HTMLParser):
    """Keep the visibility of a container across Markdown block boundaries."""

    VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())

    def __init__(self):
        super().__init__()
        self.hidden = []
        self.code_depth = 0
        self.links = 0
        self.headers = 0
        self.columns = set()
        self.bases = set()
        self.column = 0
        self.unmeasured = False
        self.spanned = False
        self.cell_start = None
        self.fragment()

    def fragment(self):
        # Container visibility carries over between blocks. The projection
        # and the row coordinates belong to this fragment only.
        self.boundary = False
        self.parts = []
        self.prose = []
        self.rows = []
        self.row_start = None
        self.header_start = 0 if self.headers else None
        if self.cell_start is not None:
            self.cell_start = 0

    def newline(self):
        if not self.hidden:
            self.parts.append("\n")
            self.prose.append("\n")

    def finish_row(self):
        if self.row_start is not None:
            self.rows.append((self.row_start, len(self.parts)))
            self.row_start = None

    def finish_cell(self):
        if self.cell_start is None:
            return
        column = self.column - 1
        if self.headers:
            title = "".join(self.parts[self.cell_start:])
            if result_column(title):
                self.columns.add(column)
            if basis_column(title):
                self.bases.add(column)
        elif self.spanned or column not in self.bases:
            self.rows.append((self.cell_start, len(self.parts)))
        self.cell_start = None
        self.unmeasured = False

    def paragraph(self, end):
        # Raw HTML can be interrupted by a Markdown block. Keep the column
        # context across fragments but never lend an outcome across them.
        if self.cell_start is not None and not self.headers and (self.spanned or self.column - 1 not in self.bases):
            self.rows.append((self.cell_start, len(self.parts)))
        self.finish_row()
        if self.header_start is not None:
            self.rows.append((self.header_start, len(self.parts)))
        rows = ()
        if self.rows:
            offsets = list(accumulate(map(len, self.parts), initial=0))
            rows = tuple((offsets[a], offsets[b]) for a, b in self.rows)
        return Paragraph(end, "".join(self.parts), "".join(self.prose), rows)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ("h1", "h2"):
            self.boundary = True
        if tag in self.VOID:
            if tag in ("br", "hr"):
                self.newline()
            return
        if tag == "table":
            self.columns.clear()
            self.bases.clear()
            self.spanned = False
        if tag == "tr":
            self.finish_cell()
            self.finish_row()
            self.newline()
            self.column = 0
        if tag in ("td", "th"):
            self.finish_cell()
            self.cell_start = len(self.parts)
            self.spanned |= any(attrs.get(attr, "1") != "1" for attr in ("rowspan", "colspan"))
            self.unmeasured = self.spanned or self.column not in self.columns
            self.column += 1
        if tag == "td" and not self.hidden and not self.headers and self.row_start is None:
            self.row_start = len(self.parts)
        if tag == "code":
            self.code_depth += 1
        if tag == "a":
            self.links += 1
        if tag in ("th", "thead", "caption"):
            if not self.headers:
                self.header_start = len(self.parts)
            self.headers += 1
        if (self.hidden or tag in ("pre", "script", "style", "textarea", "template", "title", "head")
                or "hidden" in attrs or str(attrs.get("aria-hidden")).lower() == "true"
                or (tag == "details" and "open" not in attrs)
                or re.search(r"(?:display:\s*none|visibility:\s*hidden)", attrs.get("style") or "", re.I)):
            self.hidden.append(tag)

    def handle_endtag(self, tag):
        if tag in ("th", "td"):
            self.finish_cell()
        if tag == "code" and self.code_depth:
            self.code_depth -= 1
        if tag == "a" and self.links:
            self.links -= 1
        if tag in ("th", "thead", "caption") and self.headers:
            self.headers -= 1
            if not self.headers:
                # Keep the address for the old-obligation ledger, but check it
                # against the masked label alone, never a body row.
                self.rows.append((self.header_start, len(self.parts)))
                self.header_start = None
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()
        if tag in ("tr", "table"):
            self.finish_cell()
            self.finish_row()
        if tag in ("div", "p", "li", "tr", "td", "th", "thead", "caption", "table"):
            self.newline()

    def handle_data(self, data):
        if not self.hidden:
            # In ordinary HTML text a source wrap is a space. Structural
            # boundaries (<br>, cells and blocks) are emitted separately.
            data = data.replace("\n", " ")
            self.parts.append(data)
            self.prose.append(" " * len(data) if self.links or self.headers or self.unmeasured else data)

    def block(self, token):
        self.fragment()
        self.feed(token.content)
        return self.paragraph(token.map[1])


def _step_paragraph(token, html: _HTML | None = None) -> tuple[Paragraph, list[str]]:
    """Read fields and anchors from the same inline tokens.

    Lists and quotations supply paragraphs without container punctuation.
    Links supply their visible labels for address resolution, but a link
    alone cannot be the observation. Keep only the field labels in bold.
    """
    html = html or _HTML()
    html.fragment()
    parts, prose, comments = html.parts, html.prose, []
    linked = False
    wrap = None
    children = token.children
    for i, child in enumerate(children):
        if child.type == "html_inline":
            if child.content.startswith("<!--"):
                if not html.hidden and not html.code_depth and child.meta["first_line"]:
                    comments.append(child.content)
            elif re.match(r"</?[a-zA-Z]", child.content):
                if re.match(r"<h[12](?=[\s/>])", child.content, re.I):
                    raise ValueError(f"line {token.map[0] + 1}: put the HTML heading in its own block")
                html.feed(child.content)
            continue
        if child.type in ("link_open", "link_close"):
            linked = child.type == "link_open"
            continue
        if html.hidden:
            continue
        if child.type == "softbreak":
            # A wrapped sentence or address is still a single paragraph. The
            # next nonempty token decides whether a structural line starts.
            wrap = len(parts)
            parts.append(" ")
            prose.append(" ")
            continue
        if child.type == "hardbreak":
            value = "\n"
        elif child.type in ("text", "code_inline"):
            value = child.content
            if (value in ("Действие:", "Тестовые данные:", "Ожидаемый результат:")
                    and i and i + 1 < len(children) and children[i - 1].type == "strong_open"
                    and children[i - 1].markup == "**" and children[i + 1].type == "strong_close"):
                value = "**" + value + "**"
        else:
            continue
        if wrap is not None and value:
            # Preserve the physical boundary of a field and of a lazy numbered
            # neighbour. The latter is truncated by norm_coverage.actions.
            if re.match(r"^[ \t]*(?:\*\*(?:Действие|Тестовые данные|Ожидаемый результат):\*\*|\d+[.)]\s+)", value):
                parts[wrap] = prose[wrap] = "\n"
            wrap = None
        parts.append(value)
        prose.append(" " * len(value) if linked or html.links or html.headers or html.unmeasured else value)
    return html.paragraph(token.map[1]), comments


class Document:
    def __init__(self, text: str):
        self.source = text
        lines = text.splitlines()
        start = body_start(lines)
        lines[:start] = [""] * start
        self.env = {}
        self.nested_tables = set()
        self.table_rows = set()
        self.list_items: dict[int, int] = {}  # start -> exclusive end
        self.list_depth: dict[int, int] = {}
        self.item_comments: dict[int, list[str]] = {}
        self.headings: dict[int, int] = {}  # first title line -> level, including Setext
        self.sections: dict[int, str] = {}  # top-level H1 resets the current H2
        self.heading_end: dict[int, int] = {}
        self.heading_tails = set()
        self.step_lines: set[int] = set()
        self.nested_headings = set()
        self.paragraphs: dict[int, Paragraph] = {}
        # A fence can be indented relative to a list item or a quotation.
        # Remove code before looking for comments, checkboxes and headings.
        tokens = parser().parse("\n".join(lines) + "\n", self.env)
        step_start = None
        html = _HTML()
        results = set()
        bases = set()
        cells = []
        column = 0
        for i, token in enumerate(tokens):
            # Markdown blocks between raw HTML tags are still children of
            # the enclosing container. Mask them for line-based consumers
            # (ACs, tasks, plans, verification tables) as well as steps.
            if html.hidden and token.type in ("paragraph_open", "heading_open", "tr_open"):
                begin, end = token.map
                lines[begin:end] = [""] * (end - begin)
            if token.type == "html_block":
                begin, end = token.map
                block = html.block(token)
                if html.boundary:
                    if step_start is not None:
                        self.step_lines.update(range(step_start, begin))
                        step_start = None
                    self.sections[begin] = ""
                    self.heading_end[begin] = end
                    self.heading_tails.update(range(begin + 1, end))
                    self.nested_headings.add(begin)
                elif step_start is not None and block.text.strip():
                    self.paragraphs[begin] = block
                if not block.text.strip() and not token.content.lstrip().startswith("<!--"):
                    lines[begin:end] = [""] * (end - begin)
            elif token.type == "heading_open" and token.level:
                self.nested_headings.add(token.map[0])
            elif token.type == "heading_open":
                begin, end = token.map
                if not html.hidden:
                    self.headings[begin] = int(token.tag[1:])
                self.heading_end[begin] = end
                if token.tag in ("h1", "h2"):
                    # The inline content excludes both ATX and Setext delimiters.
                    title = _step_paragraph(tokens[i + 1])[0].text if token.tag == "h2" else ""
                    self.sections[begin] = "" if html.hidden else title.replace("\n", " ").strip()
                    if step_start is not None:
                        self.step_lines.update(range(step_start, begin))
                    step_start = end if self.sections[begin] == "Шаги выполнения" else None
                    self.heading_tails.update(range(begin + 1, end))
            elif token.type == "list_item_open" and not html.hidden:
                begin, end = token.map
                self.list_items[begin] = end
                self.list_depth[begin] = token.level
            elif token.type == "inline" and tokens[i - 1].type in ("paragraph_open", "td_open", "th_open"):
                paragraph, comments = _step_paragraph(token, html)
                if step_start is None:
                    continue
                begin = token.map[0]
                # Table labels do not establish an outcome, but any explicit
                # references in them must survive a later comparison.
                cell = tokens[i - 1].type
                if cell in ("td_open", "th_open"):
                    column += 1
                if cell == "th_open":
                    if result_column(paragraph.text):
                        results.add(column)
                    if basis_column(paragraph.text):
                        bases.add(column)
                    if "->" not in paragraph.text and "→" not in paragraph.text:
                        continue
                if cell == "th_open" or cell == "td_open" and column not in results:
                    paragraph = paragraph._replace(prose=" " * len(paragraph.text))
                if cell in ("td_open", "th_open"):
                    left = self.paragraphs.get(begin)
                    if cell == "td_open" and column not in bases:
                        offset = len(left.text) + 1 if left else 0
                        cells.append((offset, offset + len(paragraph.text)))
                    if left:
                        paragraph = Paragraph(paragraph.end, left.text + "\n" + paragraph.text,
                                              left.prose + "\n" + paragraph.prose)
                    paragraph = paragraph._replace(rows=(*cells, (0, len(paragraph.text))))
                self.paragraphs[begin] = paragraph
                if begin in self.list_items:
                    self.item_comments[begin] = comments
            elif token.type == "table_open":
                results.clear()
                bases.clear()
                if token.level:
                    self.nested_tables.add(token.map[0])
            elif token.type == "tr_open" and not html.hidden:
                column = 0
                cells.clear()
                self.table_rows.add(token.map[0])
            elif token.type in ("fence", "code_block"):
                begin, end = token.map
                if token.type == "fence":
                    require(end - begin == token.content.count("\n") + 2, "unterminated code fence")
                lines[begin:end] = [""] * (end - begin)
        if step_start is not None:
            self.step_lines.update(range(step_start, len(lines)))
        # Keep the original line count even when the last line was masked.
        self.lines = visible_lines("\n".join(lines) + "\n")[1] if lines else []

    def section_range(self, title: str) -> tuple[int, int]:
        starts = [i for i, name in self.sections.items() if name == title]
        require(len(starts) == 1, f"section missing or ambiguous: ## {title}")
        start = starts[0]
        return self.heading_end[start], next((i for i in self.sections if i > start), len(self.lines))

    def case_lines(self):
        """Use visible paragraphs in the step section and preserve source indices."""
        for i, line in enumerate(self.lines):
            if i in self.heading_tails:
                yield ""
            elif i in self.step_lines:
                yield self.paragraphs[i].text if i in self.paragraphs else ""
            else:
                yield line
