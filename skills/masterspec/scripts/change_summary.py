"""Assemble the authored change summary with the exact projected diff and prepare its PR block."""
from __future__ import annotations

from difflib import unified_diff
from hashlib import sha256
from pathlib import Path
import re

from change_projection import checked_review_plan, require
from evidence_markdown import parser


TEMPLATE = Path(__file__).resolve().parents[1] / "templates/tpl-summary.md"
FIELDS = ("intro", "behavior", "diagram", "comparison", "deployment", "cases", "artifacts", "questions")
# §4 is a container. Its two subsections arrive independently, often in reverse order.
SECTIONS = ("behavior", "diagram", "comparison", "tests", "artifacts", "diff", "questions")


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


def headings():
    template = TEMPLATE.read_text(encoding="utf-8")
    titles = dict(zip(SECTIONS, re.findall(r"^## .+$", template, re.M), strict=True))
    titles.update(deployment="### Параметры развертывания", cases="### Тест-кейсы")
    return titles


def fragments(text, titles):
    """Split only at template headings. Quoted and fenced headings are ordinary data."""
    if not text.strip():
        return {}
    lines = text.split("\n")
    keys = {title: key for key, title in titles.items()}
    starts = [("intro", 0)]
    for t in parser().parse(text):
        if t.type != "heading_open" or t.level or t.tag not in ("h2", "h3"):
            continue
        key = keys.get(lines[t.map[0]])
        if t.tag == "h3" and starts[-1][0] not in ("tests", "deployment", "cases"):
            continue
        require(key is not None, "Unexpected summary heading. Restore the template heading before updating.")
        starts.append((key, t.map[0]))
    result = {}
    for i, (key, line) in enumerate(starts):
        end = starts[i + 1][1] if i + 1 < len(starts) else len(lines)
        require(key not in result, f"Duplicate summary section: {key}")
        result[key] = "\n".join(lines[line + (key != "intro"):end]).strip("\n")
    require(not result.pop("tests", "").strip(), "Place §4 content under deployment or cases")
    return result


def render(patch, previous, change, specs, canonical):
    """Keep authored fragments in one Markdown file. Rebuild §6 from the actual delta."""
    require(isinstance(patch, dict) and patch and patch.keys() <= set(FIELDS),
            "Expected a JSON object with summary fields: " + ", ".join(FIELDS))
    titles = headings()
    parts = fragments(previous, titles)
    placeholders = re.findall(r"<[^!<>\n][^<>\n]*>", TEMPLATE.read_text(encoding="utf-8"))
    parts.update(patch)
    for name, value in parts.items():
        if name == "diff":
            continue
        require(isinstance(value, str) and value.strip(), f"Empty summary field: {name}")
        require(not any(field in value for field in placeholders), "Fill in the summary template before saving")
        parts[name] = value.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    require("intro" in parts and "behavior" in parts, "Start with intro and behavior from proposal.md")
    require(any(t.type == "heading_open" and not t.level and t.tag == "h1"
                for t in parser().parse(parts["intro"])), "Expected a title in the summary introduction")
    if canonical.strip():
        _, _, before, after = checked_review_plan(change, specs, expected_change=canonical)
        parts["diff"] = changes(before, after)
    else:
        require(parts.keys() <= {"intro", "behavior", "questions"}, "Prepare change.md before other sections")
    if "diagram" in parts:
        require(any(t.type == "fence" and not t.level and t.info.strip() == "mermaid" and t.content.strip()
                    for t in parser().parse(parts["diagram"])), "Expected a Mermaid diagram in §2")
    if "comparison" in parts:
        require(any(t.type == "tbody_open" for t in parser().parse(parts["comparison"])),
                "Expected an AS IS — TO BE table with data rows in §3")
    if all(field in parts for field in FIELDS):
        gist(parts["intro"])
    text = assemble(parts, titles, SECTIONS)
    require(f"<!-- mspx-summary:{change.name}:" not in text, "Reserved PR marker in summary.md")
    require(fragments(text, titles) == parts, "A summary field hides or introduces a section heading")
    return text, parts.keys() - {"diff"}


def assemble(parts, titles, sections):
    blocks = [parts["intro"]]
    for key in sections:
        if key == "tests":
            if "deployment" in parts or "cases" in parts:
                blocks.append(titles[key])
            for field in ("deployment", "cases"):
                if field in parts:
                    blocks.extend([titles[field], parts[field]])
        elif key in parts:
            blocks.extend([titles[key], parts[key]])
    return "\n\n".join(blocks) + "\n"


def gist(intro):
    """Select the single template paragraph, excluding the title, quotes and code."""
    label = "**Суть в одной фразе.**"
    tokens = parser().parse(intro)
    paragraphs = [tokens[i + 1].content for i, t in enumerate(tokens)
                  if t.type == "paragraph_open" and not t.level and tokens[i + 1].content.startswith(label)]
    require(len(paragraphs) == 1 and paragraphs[0][len(label):].strip(),
            f"Expected one non-empty {label} paragraph in the summary intro")
    return paragraphs[0]


def pr_excerpt(text):
    titles = headings()
    parts = fragments(text, titles)
    require(all(parts.get(k) for k in ("intro", "behavior", "comparison", "deployment", "cases", "questions")),
            "Missing summary content for the PR")
    parts["intro"] = gist(parts["intro"])
    return assemble(parts, titles, ("behavior", "comparison", "tests", "questions"))


def pr_body(name, text, previous=""):
    """Replace only the managed region of an existing PR. Never contact the host."""
    def marked(content):
        digest = sha256(content.encode("utf-8")).hexdigest()
        return f"<!-- mspx-content-sha256:{digest} -->\n" + content

    prefix = f"<!-- mspx-summary:{name}:"
    start, end = prefix + "start -->", prefix + "end -->"
    require(prefix not in text, "Reserved PR marker in summary.md")
    block = start + "\n" + marked(pr_excerpt(text)) + end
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
