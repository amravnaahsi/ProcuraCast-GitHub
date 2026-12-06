"""Read the buyer's requirements: quantity and unit equivalents, required scope
items with their leveling adders, the delivery rule and evaluation rules."""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from decimal import Decimal

from .money import find_money, normalise_unit, physical, to_decimal
from .packet import Doc, tokens
from .text import NUMBER_WORDS


@dataclass
class Evidence:
    doc: str
    path: str
    lines: tuple[int, int]
    quote: str

    def to_dict(self):
        return {"doc": self.doc, "file": self.path, "lines": list(self.lines), "quote": self.quote}


@dataclass
class Item:
    id: str
    description: str
    adder_unit: Decimal
    basis: str                 # 'lump sum' | 'per <unit>'
    count: Decimal
    adder_total: Decimal
    evidence: Evidence
    acronyms: set[str] = field(default_factory=set)


@dataclass
class Requirements:
    buyer: str | None
    buyer_tokens: set[str]
    quantity: Decimal | None
    unit: str | None
    equivalents: dict[str, Decimal]        # unit -> amount in that unit for the whole order
    items: list[Item]
    target_day: int | None
    delay_per_day: Decimal | None
    delay_evidence: Evidence | None
    currency: str
    unit_price_governs: bool
    ignore_conditional: bool
    refs: set[str]
    evidence: dict[str, Evidence]
    warnings: list[str]
    fx: dict = field(default_factory=dict)
    words_prevail: bool = True

    def count_for(self, unit: str | None, size: str | None = None) -> Decimal | None:
        """How many of `unit` make up the whole order."""
        if self.quantity is None:
            return None
        if unit in (None, "each", "nos"):
            return self.quantity
        if unit in self.equivalents:
            return self.equivalents[unit]
        ph = physical(unit)
        if ph:
            base, f = ph
            for u, amt in self.equivalents.items():
                p2 = physical(u)
                if p2 and p2[0] == base:
                    return amt * p2[1] / f
            return None
        return self.quantity      # a noun naming the item itself: 'per chiller', 'per DG set'


_QTY = re.compile(
    r"(?P<a>\d[\d,]*(?:\.\d+)?)\s*\(\s*(?P<w>[A-Za-z\-]+)\s*\)\s*(?:nos?\.?|numbers?)?\s*"
    r"|(?P<w2>[A-Za-z]+)\s*\(\s*(?P<a2>\d[\d,]*)\s*\)\s*"
    r"|(?P<a3>\d[\d,]*(?:\.\d+)?)\s*(?:nos?\.|numbers)\s*", re.I)
_MEASURE = re.compile(r"(?<![\w.])(?P<a>\d[\d,]*(?:\.\d+)?)\s*(?P<u>rmt|r\.?m\.?t|metres?|meters?|mtrs?|km|kms|kg|mt\b|metric\s+tonnes?|tonnes?|drums?|pipes?|coils?|lengths?|lots?)\b", re.I)


def _qty(text: str) -> tuple[Decimal | None, str | None, dict[str, Decimal], tuple[int, int] | None]:
    """Find the order quantity in the requirement section."""
    lab = re.search(r"^\s*(?:order\s+)?(?:quantity|qty)\s*[:=]\s*(\d[\d,]*(?:\.\d+)?)\s*(?:nos?\.?\s+|x\s+)?(?P<rest>[^\n.;]*)", text, re.I | re.M)
    if lab:
        q = to_decimal(lab.group(1))
        words = re.findall(r"[A-Za-z][\w\-]*", lab.group("rest"))
        unit = None
        for w in words[:4]:
            nu = normalise_unit(w)
            if physical(nu) or w.lower().endswith("s"):
                unit = nu
                break
        eq = {unit: q} if unit else {}
        line_a = text[:lab.start(1)].count("\n") + 1
        return q, unit, eq, (line_a, line_a)
    m = re.search(r"(requirement|required|enquiry\s+for|sub(ject)?:|supply)\b(?P<body>[\s\S]{0,900})", text, re.I)
    zone_start = m.start("body") if m else 0
    zone = text[zone_start:zone_start + 900]
    best = None
    for q in _QTY.finditer(zone):
        if q.group("a"):
            a, w = to_decimal(q.group("a")), q.group("w").lower()
            if NUMBER_WORDS.get(w) == int(a):
                best = (a, q); break
        elif q.group("a2"):
            a, w = to_decimal(q.group("a2")), q.group("w2").lower()
            if NUMBER_WORDS.get(w) == int(a):
                best = (a, q); break
        elif q.group("a3"):
            best = best or (to_decimal(q.group("a3")), q)
    equivalents: dict[str, Decimal] = {}
    meas = []
    for mm in _MEASURE.finditer(zone):
        before = zone[max(0, mm.start() - 40):mm.start()].lower()
        after = zone[mm.end():mm.end() + 12].lower()
        if re.search(r"\d[\d,]*\s+(?:[a-z]+\s+){0,2}[a-z]+\s+of\s*$|\bx\s*$|\(\s*$|/\s*$", before) and not re.search(r"\(\s*$|/\s*$", before) or re.match(r"\s*(each|length|long|capacity|/)", after):
            continue
        u = normalise_unit(mm.group("u").split()[-1])
        if mm.group("u").lower().startswith("metric"):
            u = "t"
        v = to_decimal(mm.group("a"))
        if v is not None and u not in equivalents:
            equivalents[u] = v
            meas.append((mm.start(), v, u))
    if best and meas and meas[0][0] > best[1].start():
        meas = []                      # measures after a counted order are specifications, not quantity
        equivalents = {}
    if best:
        qty, q = best
        span = q.span()
        tail = zone[q.end():q.end() + 160]
        unit = None
        mu = re.match(r"\s*(?:[\w\-/.]+\s+){0,10}?(?P<n>[A-Za-z][A-Za-z\-]+s)\b", tail)
        if mu:
            unit = normalise_unit(mu.group("n"))
        # a measured order ('185 Metric Tonnes') takes precedence when it comes first
        if meas and meas[0][0] < span[0]:
            _, qty, unit = meas[0]
        line_a = text[:zone_start + span[0]].count("\n") + 1
        return qty, unit, equivalents, (line_a, line_a)
    if meas:
        _, qty, unit = meas[0]
        line_a = text[:zone_start + meas[0][0]].count("\n") + 1
        return qty, unit, equivalents, (line_a, line_a)
    # plain wording: "We request 2 instruments", "require 40 valves", "supply of 12 pumps"
    m = re.search(r"\b(?:quantity|qty)\s*[:=\-]\s*(\d[\d,]*(?:\.\d+)?)\s*(?:nos?\.?\s+)?(?:[A-Za-z\-]+\s+){0,3}?([A-Za-z][\w\-]*s)\b", text, re.I) or \
        re.search(r"\b(?:request|require|need|procure|purchase|order|buy|supply\s+of|quotation\s+for|quote\s+for)\w*\s+(\d[\d,]*)\s+(?:nos?\.?\s+)?(?:[A-Za-z\-]+\s+){0,3}?([A-Za-z][\w\-]*s)\b", text, re.I) or \
        re.search(r"\b(?:quantity|qty)\s*[:=\-]\s*(\d[\d,]*(?:\.\d+)?)\s*([A-Za-z][\w\-]*)", text, re.I)
    if m:
        line_a = text[:m.start()].count("\n") + 1
        return to_decimal(m.group(1)), normalise_unit(m.group(2)), equivalents, (line_a, line_a)
    return None, None, equivalents, None


def _acronyms(desc: str) -> set[str]:
    out = set()
    for m in re.finditer(r"\(([A-Z][A-Z0-9/\-]{1,7})(?:[,\s][^)]*)?\)", desc):
        out.add(m.group(1).lower())
    for m in re.finditer(r"\b([A-Z]{2,6})\b", desc):
        if m.group(1) not in {"INR", "RS", "LS", "AND", "OR", "THE", "PER"}:
            out.add(m.group(1).lower())
    return out


def _items(doc: Doc, qty: Decimal | None, equivalents: dict[str, Decimal], req: "Requirements") -> list[Item]:
    items: list[Item] = []
    qunit = req.unit
    text_lines = doc.text.splitlines()
    for u in doc.units:
        t = u.text
        if u.kind == "row":
            t = " | ".join(u.cells)
        ms = find_money(t)
        if not ms:
            continue
        m = ms[-1]
        
        win = t[m.end - 5:m.end + 40]
        lump = bool(re.search(r"lump\s*-?\s*sum|\bl\.?s\.?\b|lumpsum|per\s+lot|\blot\b|\bonce\b|for\s+the\s+(?:whole|entire|complete)\s+order", win, re.I))
        pn = re.search(r"per\s+(complete\s+|whole\s+|entire\s+)?(order|package|contract|project|consignment)\b", win, re.I)
        if pn and (pn.group(1) or normalise_unit(pn.group(2)) != (qunit or "")):
            lump = True     # 'per complete order'; but 'per package' when packages are what is bought is per unit
        if not lump and not m.per:
            continue
        if m.per == "day" or re.search(r"per\s+day|\bdaily\b|\bdelay|\blate\b|liquidated", t, re.I):
            continue
        desc = t[:m.start]
        # "Required scope: unloading. If excluded, add" -> "unloading"
        desc = re.sub(r"[.;,]?\s*(?:if\s+(?:it\s+is\s+|this\s+is\s+)?(?:excluded|not\s+included|omitted|missing|left\s+out)[^.]*?,?\s*)?(?:then\s+)?(?:add|load|charge|adder(?:\s+of)?|apply)?\s*$", "", desc, flags=re.I)
        desc = re.sub(r"^\s*(?:required|mandatory)\s+(?:scope|items?|services?)\s*[:\-]\s*", "", desc, flags=re.I)
        desc = re.sub(r"^\s*(\(?[a-z0-9]{1,4}[.)]|[a-z]\)|S\d+\s*\||\|)\s*", "", desc, flags=re.I)
        desc = re.sub(r"[.…]{3,}", " ", desc)
        desc = re.sub(r"\s*[:\-–|]+\s*$", "", desc).strip(" |:-")
        desc = re.sub(r"^\s*[A-Z]?\d+\s*\|\s*", "", desc)
        if len(desc) < 6 or re.search(r"\b(emd|bid security|bid bond|pbg|performance bank|retention|validity|warranty)\b", desc, re.I):
            continue
        basis = "lump sum" if lump else f"per {m.per}"
        if lump:
            count = Decimal(1)
        else:
            cnt = None
            unit = m.per
            # an explicit count in the description: '(18 kits total)', '(400 joints)', '9 drums'
            for cm in re.finditer(r"(\d[\d,]*)\s+([A-Za-z]{3,})", desc):
                cu = normalise_unit(cm.group(2))
                if cu == unit or cu.rstrip("s") == unit:
                    cnt = to_decimal(cm.group(1))
            if cnt is None:
                cnt = req.count_for(unit)
            count = cnt if cnt is not None else (qty or Decimal(1))
        letter = chr(ord("a") + len(items))
        ev = Evidence(doc.id, doc.path, (u.start_line, u.end_line), doc.quote(u.start_line, u.end_line))
        items.append(Item(id=letter, description=desc, adder_unit=m.value, basis=basis, count=count,
                          adder_total=m.value * count, evidence=ev, acronyms=_acronyms(desc)))
    return items


def _schedule(docs: list[Doc]):
    for d in docs:
        if d.kind != "schedule":
            continue
        rows = list(csv.DictReader(io.StringIO(d.text)))
        for i, r in enumerate(rows, start=2):
            r = {k.strip().lower(): (v or "").strip() for k, v in r.items() if k}
            if r.get("needs_delivery", "").lower() in {"true", "yes", "1", "y"}:
                td = r.get("target_day") or r.get("target")
                dc = r.get("delay_cost_per_day") or r.get("delay_cost")
                if td and dc:
                    ev = Evidence(d.id, d.path, (i, i), d.line(i))
                    return int(float(td)), to_decimal(dc), ev
    return None


def _delay_from_text(doc: Doc):
    for u in doc.units:
        t = u.text
        if not re.search(r"per\s+day|each\s+day|every\s+day|daily|per\s+calendar\s+day", t, re.I):
            continue
        dm = re.search(r"\b(?:beyond|after|later\s+than|past|exceed\w*)\s+(?:the\s+)?(?:target\s+)?day\s*(\d{1,4})|\bday\s*(\d{1,4})\b", t, re.I)
        ms = [m for m in find_money(t) if m.per in ("day", None)]
        if dm and ms:
            day = int(dm.group(1) or dm.group(2))
            ev = Evidence(doc.id, doc.path, (u.start_line, u.end_line), doc.quote(u.start_line, u.end_line))
            return day, ms[0].value, ev
    return None


def _buyer(doc: Doc) -> str | None:
    m = re.search(r"^\s*(?:buyer|purchaser|client|owner|customer)\s*:\s*([^,\n]+)", doc.raw, re.I | re.M)
    if m:
        return m.group(1).strip()
    m = re.search(r"^\s*#?\s*(?:for\s+)?([A-Z][A-Za-z.&\s]+?(?:Ltd|Limited|LLP|Pvt)\.?)(?:\s|$|\-)", doc.raw, re.M | re.I)
    if m:
        return re.sub(r"^for\s+", "", m.group(1).strip(), flags=re.I)
    for line in doc.raw.splitlines()[:5]:
        s = line.strip("# ").strip()
        if s and s.isupper() and len(s) < 80:
            return s
    return None


def read_requirements(docs: list[Doc]) -> Requirements:
    warnings = []
    rfq = next((d for d in docs if d.kind == "rfq"), None)
    ev: dict[str, Evidence] = {}
    if rfq is None:
        return Requirements(None, set(), None, None, {}, [], None, None, None, "INR", True, True, set(), ev,
                            ["No request for quotation found; cannot level bids."])
    buyer = _buyer(rfq)
    btok = set(tokens(buyer)) if buyer else set()
    qty, unit, equivalents, qline = _qty(rfq.text)
    if qline:
        ev["quantity"] = Evidence(rfq.id, rfq.path, qline, rfq.line(qline[0]))
    if qty is None:
        warnings.append("Order quantity not found in the RFQ.")
    if unit and qty is not None:
        equivalents.setdefault(unit, qty)
    req = Requirements(buyer, btok, qty, unit, equivalents, [], None, None, None, "INR", True, True, set(), ev, warnings)
    req.items = _items(rfq, qty, equivalents, req)
    if not req.items:
        if re.search(r"required\s+(?:services|items|scope)\s*:\s*none|no\s+adders", rfq.text, re.I):
            warnings.append("The RFQ lists no required items; bids are compared on price and delivery only.")
        else:
            warnings.append("No required scope items with adders were found in the RFQ; bids are compared on price and delivery only.")
    sch = _schedule(docs) or _delay_from_text(rfq)
    if sch:
        req.target_day, req.delay_per_day, req.delay_evidence = sch
    else:
        warnings.append("No delivery target or delay cost found; delay is not priced.")
    body = rfq.text
    req.ignore_conditional = not re.search(r"conditional\s+discounts?\s+(will|shall)\s+be\s+(applied|considered|counted)", body, re.I)
    if re.search(r"total\s+(price|amount)\s+(shall|will)?\s*(govern|prevail)", body, re.I):
        req.unit_price_governs = False
    if re.search(r"\b(USD|US\$)\b", body) and not re.search(r"\bINR\b|Rs\.?|₹", body):
        req.currency = "USD"
    from .packet import _refs
    req.refs = _refs(rfq.text)
    for m in re.finditer(r"1\s*(USD|US\$|EUR|GBP|AED|SGD|JPY|CNY)\s*=\s*(?:INR|Rs\.?|\u20b9)\s*([\d.]+)|(USD|EUR|GBP)\s*/\s*INR\s*(?:rate\s*)?(?:of\s*)?([\d.]+)", body, re.I):
        cur = (m.group(1) or m.group(3)).upper().replace("US$", "USD")
        req.fx[cur] = to_decimal(m.group(2) or m.group(4))
    for m in re.finditer(r"(USD|EUR|GBP|AED|SGD|JPY|CNY)\s+(?:to|into)\s+(?:INR|rupees|Rs\.?)\s+at\s+(?:INR\s*|Rs\.?\s*)?([\d.]+)|"
                         r"(?:INR|Rs\.?)\s*([\d.]+)\s*(?:per|/|to\s+(?:the|one|1))\s*(USD|EUR|GBP|AED|SGD)|([\d.]+)\s*(?:INR|Rs\.?|rupees)\s*(?:per|/)\s*(USD|EUR|GBP|AED|SGD)", body, re.I):
        cur = (m.group(1) or m.group(4) or m.group(6)).upper()
        req.fx.setdefault(cur, to_decimal(m.group(2) or m.group(3) or m.group(5)))
    if re.search(r"figures\s+shall\s+prevail|figures\s+will\s+prevail", body, re.I):
        req.words_prevail = False
    return req
