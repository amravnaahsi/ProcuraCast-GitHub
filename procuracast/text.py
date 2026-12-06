"""Text utilities: OCR repair, clause segmentation and date parsing.

Every repair is length-preserving, so character offsets in the repaired text
map one-to-one onto the original document and citations quote the original.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

# --------------------------------------------------------------------- OCR repair
_NUMTOK = re.compile(r"(?<![A-Za-z])[0-9OolI][0-9OolI,.]*(?![A-Za-z])")
_WORD5 = re.compile(r"\b([a-z]{2,})5\b")
_LEAD_L = re.compile(r"(?<![A-Za-z0-9])l(?=\d)")


def repair_ocr(text: str) -> tuple[str, int]:
    """Fix letter/digit confusions inside numeric tokens (O->0, l/I->1) and a
    trailing 5 for s in lowercase words ("day5" -> "days"). Returns the repaired
    text and the number of repairs. Length is preserved."""
    count = 0

    def num(m: re.Match) -> str:
        nonlocal count
        tok = m.group(0)
        if not any(c.isdigit() for c in tok):
            return tok
        fixed = tok.translate(str.maketrans({"O": "0", "o": "0", "l": "1", "I": "1"}))
        if fixed != tok:
            count += 1
        return fixed

    out = _NUMTOK.sub(num, text)

    def word5(m: re.Match) -> str:
        nonlocal count
        count += 1
        return m.group(1) + "s"

    out = _WORD5.sub(word5, out)
    out2 = _LEAD_L.sub("1", out)
    count += sum(1 for a, b in zip(out, out2) if a != b)
    return out2, count


# --------------------------------------------------------------------- dates
_MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
_D1 = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?[\s\-]+([A-Za-z]{3,9})\.?,?[\s\-]+(\d{4})\b")
_D2 = re.compile(r"\b(\d{1,2})[./\-](\d{1,2})[./\-](\d{4})\b")
_D3 = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})\b")


def parse_dates(text: str) -> list[tuple[date, int]]:
    """All dates in the text with their offsets. Numeric dates are read day-first."""
    found = []
    for m in _D1.finditer(text):
        mon = _MONTHS.get(m.group(2)[:3].lower())
        if mon:
            try:
                found.append((date(int(m.group(3)), mon, int(m.group(1))), m.start()))
            except ValueError:
                pass
    for m in _D2.finditer(text):
        try:
            found.append((date(int(m.group(3)), int(m.group(2)), int(m.group(1))), m.start()))
        except ValueError:
            pass
    for m in _D3.finditer(text):
        mon = _MONTHS.get(m.group(1)[:3].lower())
        if mon:
            try:
                found.append((date(int(m.group(3)), mon, int(m.group(2))), m.start()))
            except ValueError:
                pass
    found.sort(key=lambda x: x[1])
    return found


def doc_date(text: str) -> date | None:
    """The document's own date: a 'Date:' line if present, else the first date
    in the first fifteen lines."""
    head = "\n".join(text.splitlines()[:15])
    for line in head.splitlines():
        if re.search(r"\b(date[d]?|dt)\b", line, re.I):
            ds = parse_dates(line)
            if ds:
                return ds[0][0]
    ds = parse_dates(head)
    return ds[0][0] if ds else None


# --------------------------------------------------------------------- segmentation
@dataclass
class Unit:
    """A logical block: a paragraph of wrapped lines, a bullet, or a table row."""
    text: str               # repaired text used for parsing
    start_line: int         # 1-based, inclusive
    end_line: int
    kind: str               # 'para' | 'bullet' | 'row' | 'heading'
    heading: str = ""       # polarity heading in force ('' | 'excl' | 'incl')
    cells: list[str] = field(default_factory=list)


_BULLET = re.compile(r"^\s*([-*•]|\(?[a-z]\)|\(?[ivx]{1,4}\)|\d+(\.\d+)*[.)]|\d+\.\d+(\.\d+)*|\d+\s{2,}|[†‡§]|\*{1,2}|\([a-z0-9]\))\s")
_LABEL = re.compile(r"^\s*[A-Z][A-Za-z0-9 /&'().\-]{0,45}:\s")
_TABLE = re.compile(r"^\s*\|.*\|\s*$|^\s*\|")
_RULE = re.compile(r"^\s*\|?\s*:?-{3,}")

EXCL_HEAD = re.compile(
    r"^(scope\s+)?(exclusions?|excluded|not\s+included|by\s+others|buyer'?s?\s+scope|client'?s?\s+scope|"
    r"owner'?s?\s+scope|purchaser'?s?\s+scope|items?\s+not\s+in\s+(our\s+)?scope|"
    r"fine\s+print\s*/\s*exclusions|exclusions\s*/\s*notes|annotations\s*&\s*exclusions)\b", re.I)
INCL_HEAD = re.compile(
    r"^(inclusions?|included|includes|scope\s+of\s+supply|our\s+scope|price\s+includes|"
    r"our\s+price\s+includes|offer\s+includes)\b", re.I)


def heading_polarity(label: str) -> str:
    label = re.sub(r"^\s*(\d+(\.\d+)*[.)]?|\(?[a-z]\))\s*", "", label).strip(" :*-")
    if EXCL_HEAD.match(label):
        return "excl"
    if INCL_HEAD.match(label):
        return "incl"
    return ""


def segment(text: str) -> list[Unit]:
    """Group lines into units. Wrapped prose lines are joined; bullets, labelled
    lines and table rows start new units. Section headings such as 'Exclusions:'
    pass their polarity to the units under them until a blank line."""
    lines = text.splitlines()
    # quoted history in a reply is someone else's earlier text: ignore it
    for k, l in enumerate(lines):
        if re.match(r"\s*(-{2,}\s*original message|on .{5,80} wrote:\s*$|from:.*\n?sent:)", l, re.I) and k > 3:
            lines = lines[:k] + [""] * (len(lines) - k)
            break
    lines = ["" if re.match(r"\s*>", l) else l for l in lines]
    units: list[Unit] = []
    cur: Unit | None = None
    section = ""
    ws_header = 0
    for i, raw in enumerate(lines, start=1):
        line = raw.rstrip()
        if not line.strip():
            cur = None
            section = ""
            ws_header = 0
            continue
        if _RULE.match(line):
            cur = None
            continue
        if _TABLE.match(line):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            units.append(Unit(line.strip(), i, i, "row", section, cells))
            cur = None
            continue
        stripped = line.strip()
        # A bare heading line: 'Exclusions', 'EXCLUSIONS:', 'Fine Print / Exclusions:'
        bare = stripped.rstrip(":").strip()
        pol = heading_polarity(bare) if len(bare.split()) <= 5 and (stripped.endswith(":") or bare.istitle() or bare.isupper() or len(bare.split()) <= 2) else ""
        if pol and (stripped.endswith(":") or len(bare.split()) <= 3):
            section = pol
            units.append(Unit(stripped, i, i, "heading", pol))
            cur = None
            continue
        starts_new = cur is None or bool(_BULLET.match(line)) or bool(_LABEL.match(line)) or not _continues(cur.text, stripped)
        # whitespace-aligned table: header with 2+ column labels, rows split on runs of spaces
        cols = re.split(r"\s{2,}", stripped)
        if len(cols) >= 3 and sum(1 for c in cols if _HEADWORD.search(c)) >= 2:
            ws_header = len(cols)
            units.append(Unit(stripped, i, i, "row", section, cols))
            cur = None
            continue
        if ws_header and len(cols) >= 3 and re.search(r"\d", stripped):
            units.append(Unit(stripped, i, i, "row", section, cols))
            cur = None
            continue
        if starts_new:
            kind = "bullet" if _BULLET.match(line) else "para"
            # A label with content on the same line, e.g. "By others: hoisting ..."
            own = ""
            m = re.match(r"^\s*(?:\d+(?:\.\d+)*[.)]?\s*)?([A-Za-z][A-Za-z /&'\-]{1,40}):\s*(.+)$", line)
            if m:
                own = heading_polarity(m.group(1))
            cur = Unit(stripped, i, i, kind, own or section)
            units.append(cur)
        else:
            cur.text += " " + stripped
            cur.end_line = i
    return units


_HEADWORD = re.compile(r"^(sr\.?|s\.?\s?no\.?|#|item|description|qty|quantity|rate|unit\s+rate|unit\s+price|price|amount|total|uom|unit)\b", re.I)
_CONNECT = re.compile(r"(,|;|:|-|\u2013|&|/|\(|\b(and|or|of|to|the|in|for|with|at|by|from|a|an|our|your|is|are|be|will|on|per|as|that|this|inr|rs|including|excluding|than|into|onto|its|their|were|was|has|have|shall|being|been|both|all|any|each|which|who|whose|these|those))$", re.I)


def _continues(prev: str, line: str) -> bool:
    """Is `line` a wrapped continuation of `prev`? Lowercase starts and
    dangling connectors continue; a fresh capitalised line after a complete
    one starts a new statement."""
    if re.match(r"^[a-z]", line):
        return True
    return bool(_CONNECT.search(prev.rstrip()))


_ABBR = re.compile(r"\b(Rs|No|Nos|Ltd|Pvt|dt|Sr|Dy|Mr|Ms|Dr|Co|Inc|approx|viz|e\.g|i\.e|incl|excl|Ref|qty|Rev|Mfrs|vs|St)\.$", re.I)


def sentences(text: str) -> list[str]:
    """Split a unit into sentences, guarding abbreviations and decimals."""
    out, buf = [], ""
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z(\"'*]|\d+\.\d+\s)", text)
    for p in parts:
        buf = (buf + " " + p).strip() if buf else p
        if _ABBR.search(buf):
            continue
        out.append(buf)
        buf = ""
    if buf:
        out.append(buf)
    return out


_CLAUSE_SPLIT = re.compile(r";\s+|,\s+but\s+|\s+but\s+|;\s*however,?\s+|\.\s+however,?\s+|,\s+while\s+|\s+whereas\s+|,\s*however,?\s+", re.I)


def clauses(sentence: str) -> list[str]:
    """Split a sentence at contrastive boundaries so that 'X is included; Y is
    excluded' yields two clauses with their own polarity."""
    return [c.strip() for c in _CLAUSE_SPLIT.split(sentence) if c and c.strip()]


def list_parts(clause: str) -> list[str]:
    """Split an enumeration ('A, B and C') into parts for item matching."""
    parts = re.split(r",\s+|\s+and\s+|\s*\+\s*|\s+&\s+(?=[A-Z0-9])", clause)
    return [p.strip() for p in parts if len(p.strip()) > 2]


NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
                "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
                "fourteen": 14, "fifteen": 15, "sixteen": 16, "eighteen": 18, "twenty": 20,
                "pair": 2, "both": 2, "single": 1}
