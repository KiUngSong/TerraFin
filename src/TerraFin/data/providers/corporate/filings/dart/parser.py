"""DART report XML (dart4.xsd) to markdown.

`SECTION-n` titles become level n+1 headings. A table-of-contents title inside a
table group sits one level below its section. Tables that hold nested tables are
layout wrappers and are flattened into blocks.
"""

import re
import warnings

from bs4 import BeautifulSoup, NavigableString, Tag, XMLParsedAsHTMLWarning


_SECTION_RE = re.compile(r"section-(\d)")
_SPACE_RE = re.compile(r"\s+")
_CELL_TAGS = ("td", "th", "te", "tu")
_SKIP_TAGS = frozenset(
    {
        "pgbrk",
        "img",
        "image",
        "img-caption",
        "colgroup",
        "col",
        "summary",
        "formula-version",
        "company-name",
        "document-name",
    }
)


def _text(node: Tag | NavigableString) -> str:
    return _SPACE_RE.sub(" ", node.get_text(" ") if isinstance(node, Tag) else str(node)).strip()


def _section_depth(node: Tag) -> int:
    for parent in node.parents:
        match = _SECTION_RE.fullmatch(parent.name or "")
        if match:
            return int(match.group(1))
    return 0


def _heading(title: Tag) -> str:
    text = _text(title)
    if not text:
        return ""
    if title.get("atoc", "").upper() != "Y":
        return f"**{text}**"
    parent_match = _SECTION_RE.fullmatch(title.parent.name or "") if title.parent else None
    level = int(parent_match.group(1)) + 1 if parent_match else _section_depth(title) + 2
    return f"{'#' * min(level, 6)} {text}"


def _cell(cell: Tag) -> str:
    return _text(cell).replace("|", "\\|")


def _span(cell: Tag, attribute: str) -> int:
    value = str(cell.get(attribute, "1")).strip()
    return max(1, min(int(value), 50)) if value.isdigit() else 1


def _is_layout(table: Tag) -> bool:
    return table.find("table") is not None


def _table(table: Tag) -> list[str]:
    if _is_layout(table):
        blocks: list[str] = []
        for cell in table.find_all(_CELL_TAGS):
            if cell.find_parent("table") is table:
                blocks.extend(_blocks(cell))
        return blocks

    rows: list[list[str]] = []
    # Column index -> (rows still covered, text) for cells with a rowspan.
    carried: dict[int, tuple[int, str]] = {}
    for tr in table.find_all("tr"):
        row: list[str] = []
        cells = iter(tr.find_all(_CELL_TAGS, recursive=False))
        while True:
            pending = carried.get(len(row))
            if pending is not None:
                remaining, text = pending
                row.append(text)
                if remaining > 1:
                    carried[len(row) - 1] = (remaining - 1, text)
                else:
                    del carried[len(row) - 1]
                continue
            cell = next(cells, None)
            if cell is None:
                break
            text = _cell(cell)
            rowspan = _span(cell, "rowspan")
            for _ in range(_span(cell, "colspan")):
                if rowspan > 1:
                    carried[len(row)] = (rowspan - 1, text if _ == 0 else "")
                row.append(text if _ == 0 else "")
        for column in sorted(c for c in carried if c >= len(row)):
            remaining, text = carried.pop(column)
            row.extend([""] * (column - len(row)) + [text])
            if remaining > 1:
                carried[column] = (remaining - 1, text)
        if any(row):
            rows.append(row)
    if not rows:
        return []
    if len(rows) == 1 and len(rows[0]) == 1:
        return [rows[0][0]]
    width = max(len(row) for row in rows)
    lines = []
    for index, row in enumerate(rows):
        lines.append("| " + " | ".join(row + [""] * (width - len(row))) + " |")
        if index == 0:
            lines.append("|" + " --- |" * width)
    return ["\n".join(lines)]


def _blocks(node: Tag) -> list[str]:
    blocks: list[str] = []
    inline: list[str] = []

    def flush() -> None:
        text = _SPACE_RE.sub(" ", " ".join(inline)).strip()
        if text:
            blocks.append(text)
        inline.clear()

    for child in node.children:
        if isinstance(child, NavigableString):
            if child.strip():
                inline.append(str(child))
            continue
        if not isinstance(child, Tag):
            continue
        name = child.name or ""
        if name in _SKIP_TAGS:
            continue
        if name in ("title", "cover-title"):
            flush()
            if name == "title":
                heading = _heading(child)
            else:
                heading = f"**{_text(child)}**" if _text(child) else ""
            if heading:
                blocks.append(heading)
        elif name == "table":
            flush()
            blocks.extend(_table(child))
        elif name == "p":
            flush()
            if child.find("table") is not None:
                blocks.extend(_blocks(child))
            else:
                text = _text(child)
                if text:
                    blocks.append(text)
        elif name in ("span", "a"):
            inline.append(_text(child))
        else:
            flush()
            blocks.extend(_blocks(child))
    flush()
    return blocks


def parse_dart_xml(xml_text: str) -> str:
    """One DART XML file as markdown, headed by its document name and filer."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", XMLParsedAsHTMLWarning)
        soup = BeautifulSoup(xml_text, "html.parser")
    document = soup.find("document") or soup
    name = document.find("document-name")
    company = document.find("company-name")
    body = document.find("body") or document
    blocks = _blocks(body)
    if name is not None and _text(name):
        # The filer's name heads the document, so a report never reads as another company's.
        filer = f" ({_text(company)})" if company is not None and _text(company) else ""
        blocks.insert(0, f"# {_text(name)}{filer}")
    return "\n\n".join(blocks) + "\n"


def parse_dart_document(files: list[tuple[str, str]]) -> str:
    """Every XML file of a report (main report first, then attachments) as one markdown body."""
    return "\n".join(parse_dart_xml(text) for _, text in files)
