"""Parse Wikipedia list-page wikitext into titles. Pure: no network, no files.
Moved out of generate_rewrites.py in step 4 of the refactor. The parsing rules are unchanged.
See LIST_PARSING.md for the rules and per-list case notes.
"""
import re
from collections import Counter

from verify import norm


# Sections whose links are not list entries.
LIST_SKIP_SECTIONS = {"see also", "references", "external links", "further reading",
                      "notes", "bibliography", "sources", "footnotes", "citations",
                      "works cited", "notes and references", "gallery", "navigation"}
LIST_HEADING = re.compile(r"^==+\s*(.*?)\s*==+\s*$", re.M)
WIKILINK = re.compile(r"\[\[([^\[\]|#]+?)(?:#[^\[\]|]*)?(?:\|[^\[\]]*)?\]\]")
REF_TAG = re.compile(r"<ref\b[^>]*/>|<ref\b[^>]*>.*?</ref>", re.S | re.I)
HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
# Outside tables, a line is an entry only when it starts with one of these.
LIST_BULLETS = ("*", "#", ";")
# Table lines that carry no entry links: table open/close, captions, row markers, headers.
TABLE_STRUCTURE = ("{|", "|}", "|+", "|-", "!")
# A table row whose first cell is a row header (scope="row") marks an entry row.
ROW_HEADER = re.compile(r'^[!|].*scope="row"', re.I)
# 'all': every data link in a table is an entry. 'row_subject': only the first article
# link of each entry row is an entry (use for ranking tables, and tables where other
# columns link to events, houses, or spouses). 'first_cell': the subject of each row is
# read from its first data cell, as a link or a {{sortname|First|Last}} template (use
# when the first column names each item, and the name is not always a link). 'cell': the
# subject is the first article link in one fixed data cell of each row, counted from 1
# (use for tables with a thumbnail and a rank column before the name, such as lake tables).
LIST_STRATEGIES = ("all", "row_subject", "first_cell", "cell")
NON_ARTICLE_LINK = ("file:", "image:", "category:", "wikipedia:", "wp:", "help:", "portal:",
                    "template:", "special:", "draft:", "talk:", "user:", "module:", "media:")


# {{sortname|First|Last}} gives the name shown as "First Last" (Wikipedia's sortname template).
SORTNAME = re.compile(r"\{\{\s*sortname\s*\|\s*([^{}|]+?)\s*\|\s*([^{}|]+?)\s*(?:\||\}\})", re.I)
FILE_LINK_START = re.compile(r"\[\[\s*(?:file|image)\s*:", re.I)


def strip_file_links(text: str) -> str:
    """Remove [[File:...]] and [[Image:...]] links, including the links nested in their
    captions (a thumbnail caption can link to people or awards, which are not entries)."""
    out, pos = [], 0
    while True:
        m = FILE_LINK_START.search(text, pos)
        if not m:
            out.append(text[pos:])
            return "".join(out)
        out.append(text[pos:m.start()])
        depth, i = 0, m.start()
        while i < len(text):
            if text.startswith("[[", i):
                depth, i = depth + 1, i + 2
            elif text.startswith("]]", i):
                depth, i = depth - 1, i + 2
                if depth == 0:
                    break
            else:
                i += 1
        pos = i


def first_cell_subject(row):
    """The subject named in a table row's first data cell, or None. Accepts a wiki link or a
    {{sortname|First|Last}} template. Cell attributes ('style="..." |') are ignored. Other
    cells in the row are never read."""
    line = next((l for l in row if _data_line(l)), None)
    if line is None:
        return None
    cell = line.lstrip()[1:].split("||", 1)[0]
    head, sep, rest = cell.partition("|")
    if sep and "=" in head and "{{" not in head and "[[" not in head:
        cell = rest  # attribute syntax: | style="..." | content
    m = SORTNAME.search(cell)
    if m:
        return f"{m.group(1)} {m.group(2)}"
    link = WIKILINK.search(cell)
    if link and not norm(link.group(1)).lower().startswith(NON_ARTICLE_LINK):
        return link.group(1)
    return None


def _table_blocks(lines):
    """Split a section's lines into ('text', lines) and ('table', lines) blocks.

    A table nested inside another table (for example a colour key) is dropped from the
    outer table, along with its rows and cells. Its links are not list entries."""
    blocks, current, depth = [], [], 0
    for line in lines:
        s = line.lstrip()
        if depth == 0:
            if s.startswith("{|"):
                if current:
                    blocks.append(("text", current))
                current, depth = [line], 1
            else:
                current.append(line)
            continue
        if s.startswith("{|"):
            depth += 1  # nested table opens: its lines are not kept
            continue
        if depth == 1:
            current.append(line)
        if s.startswith("|}"):
            depth -= 1
            if depth == 0:
                blocks.append(("table", current))
                current = []
    if current:
        blocks.append(("table" if depth else "text", current))
    return blocks


def _table_rows(table_lines):
    """Rows of one table. Each '|-' line starts a new row."""
    rows, current = [], []
    for line in table_lines:
        if line.lstrip().startswith("|-"):
            rows.append(current)
            current = []
        else:
            current.append(line)
    rows.append(current)
    return rows


def _row_cells(row):
    """The data cells of one table row, as their text after the leading '|'.
    A line that does not start with '|' continues the cell above it."""
    cells = []
    for line in row:
        if not _data_line(line):
            continue
        s = line.lstrip()
        if s.startswith("|"):
            cells.append(s[1:])
        elif cells:
            cells[-1] += "\n" + s
    return cells


def _cell_content(cell_text):
    """Cell text without attribute syntax: ' align="left" |[[X]]' gives '[[X]]'."""
    head, sep, rest = cell_text.partition("|")
    if sep and "=" in head and "{{" not in head and "[[" not in head:
        return rest
    return cell_text


def _data_line(line):
    """True for table lines that can hold entry links (not structure or header cells)."""
    return not line.lstrip().startswith(TABLE_STRUCTURE)


def parse_list_wikitext(wikitext: str, strategy: str = "all", cell=None):
    """Entries of a list page as (titles in order, skip counts).

    Counted as entries:
      * bullet, numbered and definition lines outside tables;
      * in tables, the data links of each row (strategy 'all'), the first article link
        of each row that has a row header (strategy 'row_subject'), or the subject of the
        first cell of each row (strategy 'first_cell').
    Links inside [[File:]] and [[Image:]] captions are never counted.
    Never counted: prose, template parameter lines, table header cells, captions,
    references, comments, and sections such as 'See also'. Links to other 'List of'
    pages are not followed.
    """
    if strategy not in LIST_STRATEGIES:
        raise ValueError(f"unknown list strategy {strategy!r}; use one of {', '.join(LIST_STRATEGIES)}")
    if strategy == "cell" and (not isinstance(cell, int) or cell < 1):
        raise ValueError("strategy 'cell' needs a cell number of 1 or more (counted from the first data cell)")
    text = strip_file_links(HTML_COMMENT.sub("", REF_TAG.sub("", wikitext)))
    sections, heading, last = [], "(lead)", 0
    for m in LIST_HEADING.finditer(text):
        sections.append((heading, text[last:m.start()]))
        heading, last = m.group(1), m.end()
    sections.append((heading, text[last:]))

    titles, seen, skips = [], set(), Counter()

    def consider(raw_target):
        target = norm(raw_target).replace("_", " ").lstrip(":").strip()
        if not target:
            return
        # MediaWiki capitalises the first letter of a link target, so [[bay]] and [[Bay]]
        # are the same article. Do it here so title filters see the same text Wikipedia does.
        target = target[:1].upper() + target[1:]
        low = target.lower()
        if low.startswith(NON_ARTICLE_LINK):
            skips["file, category or other non-article link"] += 1
        elif low.startswith("list of"):
            skips["linked list (nested, not followed)"] += 1
        elif target in seen:
            skips["repeated link"] += 1
        else:
            seen.add(target)
            titles.append(target)

    for heading, body in sections:
        if heading.strip().lower() in LIST_SKIP_SECTIONS:
            skips["link in a skipped section"] += len(WIKILINK.findall(body))
            continue
        for kind, lines in _table_blocks(body.splitlines()):
            if kind == "text":
                for line in lines:
                    found = [m.group(1) for m in WIKILINK.finditer(line)]
                    if not found:
                        continue
                    if line.lstrip().startswith(LIST_BULLETS):
                        for target in found:
                            consider(target)
                    else:
                        skips["link in prose, not a list entry"] += len(found)
            elif strategy == "all":
                for row in _table_rows(lines):
                    for line in row:
                        if _data_line(line):
                            for m in WIKILINK.finditer(line):
                                consider(m.group(1))
            elif strategy == "first_cell":
                for row in _table_rows(lines):
                    if not any(_data_line(line) for line in row):
                        continue  # header or caption rows: nothing to read
                    subject = first_cell_subject(row)
                    if subject is None:
                        skips["table row without a subject in its first cell"] += 1
                        continue
                    consider(subject)
            elif strategy == "cell":
                for row in _table_rows(lines):
                    cells = _row_cells(row)
                    if not cells:
                        continue  # header or caption rows: nothing to read
                    if len(cells) < cell:
                        skips[f"table row with fewer than {cell} data cells"] += 1
                        continue
                    found = [m.group(1) for m in WIKILINK.finditer(_cell_content(cells[cell - 1]))]
                    subject = next((t for t in found
                                    if not norm(t).lower().startswith(NON_ARTICLE_LINK)), None)
                    if subject is None:
                        skips[f"table row without an article link in cell {cell}"] += 1
                        continue
                    consider(subject)
            else:  # row_subject
                for row in _table_rows(lines):
                    data = [line for line in row if _data_line(line)]
                    found = [m.group(1) for line in data for m in WIKILINK.finditer(line)]
                    if not found:
                        continue
                    if not any(ROW_HEADER.match(line.lstrip()) for line in row):
                        skips["table row without a row header"] += len(found)
                        continue
                    subject = next((t for t in found
                                    if not norm(t).lower().startswith(NON_ARTICLE_LINK)), None)
                    if subject is None:
                        skips["table row without an article link"] += len(found)
                        continue
                    consider(subject)
                    skips["other links in an entry row"] += len(found) - 1
    return titles, skips
