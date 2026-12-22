"""Assemble the authored change summary with the exact projected diff and prepare its PR block."""
from __future__ import annotations

from difflib import unified_diff
from hashlib import sha256
from pathlib import Path
import re

from change_projection import checked_review_plan, require
from evidence_markdown import inline_text, parser


DIFF = "<!-- mspx-diff -->"
TEMPLATE = Path(__file__).resolve().parents[2] / "summary/templates/summary.md"


def changes(before: dict[str, bytes], after: dict[str, bytes]) -> str:
    """Quote only changed lines. A Markdown target may itself contain fenced examples."""
    sections = []
    for path in sorted(before.keys() | after.keys()):
        if before.get(path) == after.get(path):
            continue
        operation = "ADDED" if path not in before else "REMOVED" if path not in after else "MODIFIED"
        sections.append(f"**{path}** — {operation}")
        try:
            old, new = (tree.get(path, b"").decode("utf-8").splitlines() for tree in (before, after))
        except UnicodeDecodeError:
            sections.append("Двоичный файл. Сверьте доступные редакции отдельно.")
            continue
        patch = "\n".join(unified_diff(old, new, "a/" + path if path in before else "/dev/null",
                                       "b/" + path if path in after else "/dev/null", n=0, lineterm=""))
        if patch:
            fence = "`" * max(3, max((len(s) + 1 for s in re.findall("`+", patch)), default=0))
            sections.append(f"{fence}diff\n{patch}\n{fence}")
        else:
            sections.append("Пустой файл." if not old and not new else "Изменились только переводы строк.")
    return "\n\n".join(sections) or "—"


def headings(tokens):
    """Only real top-level Markdown headings establish the seven sections."""
    for i, t in enumerate(tokens):
        if not t.level and t.type == "heading_open" and t.tag in ("h2", "h3"):
            yield t.tag, inline_text(tokens[i + 1].content).strip(), t.map[0]


def render(draft, change, specs, canonical):
    template = TEMPLATE.read_text(encoding="utf-8")
    draft = draft.replace("\r\n", "\n").replace("\r", "\n")
    placeholders = re.findall(r"<[^!<>\n][^<>\n]*>", template)
    require(not any(field in draft for field in placeholders), "Fill in the summary template before saving")
    tokens = parser().parse(draft)
    titles = list(headings(tokens))
    h2 = [(name, line) for tag, name, line in titles if tag == "h2"]
    expected = [title for tag, title, _ in headings(parser().parse(template)) if tag == "h2"]
    require([title for title, _ in h2] == expected, "Expected the seven summary.md sections in template order")
    require(any(t.type == "fence" and not t.level and t.info.strip() == "mermaid" and t.content.strip()
                and h2[1][1] < t.map[0] < h2[2][1] for t in tokens), "Expected a Mermaid diagram in §2")
    require(any(t.type == "tbody_open" and h2[2][1] < t.map[0] < h2[3][1] for t in tokens),
            "Expected an AS IS — TO BE table with data rows in §3")
    subheads = [name for tag, name, pos in titles if tag == "h3" and h2[3][1] < pos < h2[4][1]]
    require(subheads[:2] == ["Параметры развертывания", "Тест-кейсы"], "Expected deployment and test cases in §4")
    lines = draft.split("\n")
    require(lines.count(DIFF) == 1 and [s for s in lines[h2[5][1] + 1:h2[6][1]] if s.strip()] == [DIFF],
            f"Place only {DIFF} on its own line in §6")
    _, _, before, after = checked_review_plan(change, specs, expected_change=canonical)
    lines[lines.index(DIFF)] = changes(before, after)
    return "\n".join(lines).rstrip("\n") + "\n"


def pr_body(name, text, previous=""):
    """Replace only the managed region of an existing PR. Never contact the host."""
    def marked(content):
        digest = sha256(content.encode("utf-8")).hexdigest()
        return f"<!-- mspx-content-sha256:{digest} -->\n" + content

    prefix = f"<!-- mspx-summary:{name}:"
    start, end = prefix + "start -->", prefix + "end -->"
    require(prefix not in text, "Reserved PR marker in summary.md")
    block = start + "\n" + marked(text) + end
    if prefix not in previous:
        return previous + ("\n\n" if previous else "") + block
    require(previous.count(prefix) == 2 and previous.count(start) == previous.count(end) == 1
            and previous.index(start) < previous.index(end), "Ambiguous summary markers in PR")
    left, _, rest = previous.partition(start)
    old, _, right = rest.partition(end)
    old = old.replace("\r\n", "\n")
    _, _, old_text = old.removeprefix("\n").partition("\n")
    require(old == "\n" + marked(old_text),
            "The PR summary was edited by hand. Reconcile those edits before replacing the block.")
    return left + block + right
