"""Money and quantity parsing for Indian and international tender documents.

Handles Indian digit grouping (1,15,40,000), lakh/crore multipliers, the "/-"
suffix used in Indian quotations, rupee and dollar markers, and per-unit bases
("per DG set", "/ MT", "each", "per 500 m drum").
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

MULT = {
    "crore": Decimal(10) ** 7, "crores": Decimal(10) ** 7, "cr": Decimal(10) ** 7, "cr.": Decimal(10) ** 7,
    "lakh": Decimal(10) ** 5, "lakhs": Decimal(10) ** 5, "lac": Decimal(10) ** 5, "lacs": Decimal(10) ** 5,
    "lakh.": Decimal(10) ** 5, "million": Decimal(10) ** 6, "mn": Decimal(10) ** 6, "m": Decimal(10) ** 6,
    "k": Decimal(10) ** 3, "thousand": Decimal(10) ** 3,
}
CURRENCY = {"inr": "INR", "rs": "INR", "rs.": "INR", "₹": "INR", "rupees": "INR",
            "usd": "USD", "$": "USD", "us$": "USD", "eur": "EUR", "€": "EUR"}

_CUR = r"(?P<cur>INR|Rs\.?|₹|USD|US\$|\$|EUR|€)"
_NUM = r"(?P<num>\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_MUL = r"(?P<mul>crores?|cr\.?|lakhs?|lacs?|million|mn)"
MONEY_WITH_CUR = re.compile(_CUR + r"\s*" + _NUM + r"(?:\s*(?:/-|/\-))?(?:\s*(?:(?P<mul>crores?|cr\.?|lakhs?|lacs?|million|mn)\b\.?|(?P<abbr>L|Lac|K|Mn)(?![\w.])))?", re.I)
MONEY_SLASH = re.compile(r"(?<![\w.,])" + _NUM + r"\s*/-")      # Indian '38,40,000/-' means rupees
MONEY_MULT_ONLY = re.compile(r"(?<![\w.,])" + _NUM + r"\s*" + _MUL + r"\b\.?", re.I)
BARE_NUMBER = re.compile(r"(?<![\w.,/])" + _NUM + r"(?:\s*/-)?(?![\w%])")

# What follows an amount to give its basis.
_PER_AFTER = re.compile(
    r"^\s*(?:/-)?\s*(?:\([^)]{0,60}\)\s*)?(?:(?:per|/)\s*(?:complete\s+|each\s+|one\s+|calendar\s+|working\s+|business\s+|clear\s+)?"
    r"(?P<size>\d[\d,.]*\s*(?:m|km|mm|kg|mt|metres?|meters?)\s+)?(?P<unit>[A-Za-z][A-Za-z0-9\-]*(?:\s+set)?)"
    r"|(?P<each>each)\b)", re.I)
# A basis stated before the amount: "Price per Complete Set:", "Unit Rate per Panel (...):", "per-UPS rate to"
_PER_BEFORE = re.compile(
    r"per[\s\-]+(?:complete\s+)?(?P<unit>[A-Za-z][A-Za-z0-9]*(?:\s+set)?)\s*(?:\([^)]{0,60}\))?\s*"
    r"(?:rate|price|subtotal|cost|value)?\s*(?:is|of|to|at|:|=|\|)?\s*$", re.I)


@dataclass
class Money:
    value: Decimal
    currency: str
    start: int          # offset in the text searched
    end: int
    raw: str
    per: str | None     # normalised basis noun, 'each' or None
    per_size: str | None = None


def to_decimal(num: str, mul: str | None = None) -> Decimal | None:
    try:
        v = Decimal(num.replace(",", ""))
    except InvalidOperation:
        return None
    if mul:
        v *= MULT.get(mul.lower().rstrip("."), MULT.get(mul.lower(), Decimal(1)))
    return v


def _basis(text: str, start: int, end: int) -> tuple[str | None, str | None]:
    after = text[end:end + 70]
    m = _PER_AFTER.match(after)
    if m:
        if m.group("each"):
            return "each", None
        unit = m.group("unit")
        if unit and unit.lower() not in {"annum", "cent", "day", "month", "year", "hour", "visit"}:
            return normalise_unit(unit), (m.group("size") or "").strip() or None
        if unit and unit.lower() == "day":
            return "day", None
    before = text[max(0, start - 70):start]
    m = _PER_BEFORE.search(before)
    if m:
        return normalise_unit(m.group("unit")), None
    return None, None


def find_money(text: str, allow_bare_mult: bool = True) -> list[Money]:
    """Currency-marked amounts, and amounts with lakh/crore multipliers."""
    out: list[Money] = []
    taken: list[tuple[int, int]] = []
    for m in MONEY_WITH_CUR.finditer(text):
        ab = (m.group("abbr") or "").lower()
        mul = m.group("mul") or {"l": "lakh", "lac": "lakh", "k": "k", "mn": "million", "m": "million"}.get(ab)
        v = to_decimal(m.group("num"), mul)
        if v is None:
            continue
        per, size = _basis(text, m.start(), m.end())
        out.append(Money(v, CURRENCY.get(m.group("cur").lower(), "INR"), m.start(), m.end(), m.group(0), per, size))
        taken.append((m.start(), m.end()))
    for m in MONEY_SLASH.finditer(text):
        if any(a <= m.start() < b for a, b in taken):
            continue
        v = to_decimal(m.group("num"))
        if v is None:
            continue
        per, size = _basis(text, m.start(), m.end())
        out.append(Money(v, "INR", m.start(), m.end(), m.group(0), per, size))
        taken.append((m.start(), m.end()))
    if allow_bare_mult:
        for m in MONEY_MULT_ONLY.finditer(text):
            if any(a <= m.start() < b for a, b in taken):
                continue
            v = to_decimal(m.group("num"), m.group("mul"))
            if v is None:
                continue
            per, size = _basis(text, m.start(), m.end())
            out.append(Money(v, "INR", m.start(), m.end(), m.group(0), per, size))
    out.sort(key=lambda x: x.start)
    return out


def cell_money(cell: str) -> Decimal | None:
    """A table cell that is purely an amount: '10,80,000', '31.50 lakh', 'INR 1,03,80,000'."""
    c = cell.strip()
    if not c or re.search(r"[A-Za-z]", re.sub(r"(?i)\b(inr|rs\.?|lakhs?|lacs?|crores?|cr|each)\b", "", c)):
        return None
    ms = find_money(c)
    if ms:
        return ms[0].value
    m = re.fullmatch(r"\s*" + _NUM + r"\s*(?:/-)?\s*", c)
    if m:
        return to_decimal(m.group("num"))
    return None


# --------------------------------------------------------------------- units
_UNIT_ALIASES = {
    "metre": "m", "metres": "m", "meter": "m", "meters": "m", "mtr": "m", "mtrs": "m", "rmt": "m", "rm": "m",
    "running": "m", "lm": "m", "m": "m",
    "km": "km", "kms": "km", "kilometre": "km", "kilometres": "km",
    "kg": "kg", "kgs": "kg", "kilogram": "kg", "kilograms": "kg",
    "mt": "t", "tonne": "t", "tonnes": "t", "ton": "t", "tons": "t", "metric": "t", "te": "t",
    "no": "nos", "nos": "nos", "number": "nos", "numbers": "nos", "unit": "nos", "units": "nos",
    "each": "each", "piece": "nos", "pieces": "nos", "pcs": "nos",
}
# conversion to a base unit for physical measures
_PHYSICAL = {"m": ("m", Decimal(1)), "km": ("m", Decimal(1000)), "kg": ("kg", Decimal(1)), "t": ("kg", Decimal(1000))}


def normalise_unit(word: str) -> str:
    w = word.lower().strip().strip(".")
    w = re.sub(r"\s+set$", "", w) if w not in {"set"} else w
    if w in _UNIT_ALIASES:
        return _UNIT_ALIASES[w]
    if w.endswith("es") and w[:-2] in _UNIT_ALIASES:
        return _UNIT_ALIASES[w[:-2]]
    if w.endswith("s") and len(w) > 3:
        w = w[:-1]
    return w


def physical(unit: str) -> tuple[str, Decimal] | None:
    return _PHYSICAL.get(unit)


WEEKS = re.compile(r"\b(\d{1,3})(?:\s*(?:-|to|\u2013)\s*(\d{1,3}))?\s*weeks?\b", re.I)
DAYS_RANGE = re.compile(r"\b(\d{1,3})\s*(?:-|to|\u2013)\s*(\d{1,3})\s*(?:calendar\s+|working\s+)?days\b", re.I)


# --------------------------------------------------------------------- amounts in words
_ONES = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
                                     "fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * (i + 2) for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())}
_SCALE = {"hundred": 100, "thousand": 1000, "lakh": 10 ** 5, "lakhs": 10 ** 5, "lac": 10 ** 5, "lacs": 10 ** 5,
          "crore": 10 ** 7, "crores": 10 ** 7, "million": 10 ** 6, "billion": 10 ** 9}
WORDS_AMOUNT = re.compile(r"\(\s*(?:rupees|rs\.?|inr|us\s+dollars|dollars)\s+([a-z\s\-,]+?)\s+only\s*\)", re.I)


def words_to_number(phrase: str) -> Decimal | None:
    total, chunk = 0, 0
    seen = False
    for w in re.findall(r"[a-z]+", phrase.lower()):
        if w in ("and",):
            continue
        if w in _ONES:
            chunk += _ONES[w]; seen = True
        elif w in _TENS:
            chunk += _TENS[w]; seen = True
        elif w == "hundred":
            chunk = (chunk or 1) * 100; seen = True
        elif w in _SCALE:
            total += (chunk or 1) * _SCALE[w]; chunk = 0; seen = True
        else:
            return None
    return Decimal(total + chunk) if seen else None
