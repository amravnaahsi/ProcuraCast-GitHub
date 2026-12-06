"""Facts stated in one supplier document: prices, delivery, scope, revisions.

Price reading follows standard bid-evaluation practice:
- every independent statement of the order price is a candidate (unit rate x
  order quantity, an explicit total, a table row, a sum of priced lines);
- candidates that agree reinforce each other, so a figure confirmed twice beats
  a figure stated once;
- when a unit rate and its extension disagree, the unit rate governs unless the
  RFQ says otherwise (the usual arithmetic-correction rule);
- conditional discounts, deltas ("an addition of"), and superseded "from" values
  are recorded but never used as the price.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from .money import find_money, cell_money, normalise_unit, to_decimal, WEEKS, DAYS_RANGE, WORDS_AMOUNT, words_to_number
from .rfq import Evidence, Requirements
from .text import sentences, clauses, NUMBER_WORDS

CONDITIONAL = re.compile(r"\bif\b|\bprovided\s+(that|the)\b|\bon\s+condition\b|\bsubject\s+to\s+(?:order|po|placement|payment|advance|award)|"
                         r"\boption(?:al)?\b|\bconditional\b|\bloyalty\b|\bin\s+case\b|\bshould\s+(?:the\s+)?(?:buyer|client|you)\b|\bbefore\s+\d", re.I)
DISCOUNTISH = re.compile(r"discount|rebate|knock\s+off|shave\s+off|reduc|less\b|drops?\s+to|waive|cash\s+back|lower", re.I)
DELTA_BEFORE = re.compile(r"(addition(?:al)?\s+(?:of\s+)?|discount\s+of\s+|rebate\s+of\s+|knock\s+off\s+|shave\s+off\s+|surcharge\s+of\s+|"
                          r"increase\s+of\s+|reduction\s+of\s+|\bby\s+|\bplus\s+|extra\s+of\s+|premium\s+of\s+)$", re.I)
DELTA_AFTER = re.compile(r"^\s*(?:per\s+\w+\s+)?(?:\w+\s+)?(additional|extra|more|less)\b", re.I)
STALE_BEFORE = re.compile(r"\bfrom\s*$", re.I)
WITHDRAW_BEFORE = re.compile(r"withdraw\w*\s+(?:the|our)?\s*$", re.I)
TOTAL_KW = re.compile(r"\btotal\b|\b(?:package|lot|lump[\s\-]?sum|bid|order|contract|offer)\s+(?:price|value|amount|total)\b|\blump[\s\-]?sum\b|\bfor\s+the\s+(?:entire|whole|complete|full)\b|\b(?:full|whole|entire|complete)\s+(?:lot|order|quantity|supply)\b|\btogether\b|\ball\s+\d+\s+\w+|\bsubtotal\b|\blot\s+(?:price|value)|\bcombined\b|\bfor\s+the\s+pair\b|\bfor\s+both\b|\bamount\s+for\b|"
                      r"\bgrand\s+total|\bcontract\s+value|\border\s+value|\bboard\b|\bin\s+total\b|\ball\s+units\b|\bfor\s+\d", re.I)
UNIT_KW = re.compile(r"\bunit\s+(?:price|rate|cost)\b|\brate\b|\bprice\s+per\b|\bper[\s\-]+\w+\s+(?:price|rate|cost|subtotal)|\beach\b", re.I)
REVISION = re.compile(r"replac|revis|reduc|bring|bringing|\bnow\b|final|\bnew\b|all[\s\-]in|firm|convert|upgrad|lower|increas|best|\bdown\s+to\b|\bto\s+(?:inr|rs)", re.I)
PRICE_WITHDRAWN = re.compile(r"(?:price|rate)s?\b.{0,80}\b(?:withdrawn|tba|tbc|to\s+be\s+advised|will\s+be\s+(?:submitted|advised|quoted)|not\s+quoted|awaited)|"
                             r"withdraw\w*\s+(?:our\s+|the\s+)?(?:\w+\s+){0,3}(?:price|rate|offer\s+price)\b", re.I)
SUPERSEDE = re.compile(r"supersed\w*", re.I)


def _n(v: Decimal) -> str:
    v = v.normalize()
    return f"{v:,f}".rstrip("0").rstrip(".") if v != v.to_integral() else f"{int(v):,}"


@dataclass
class PriceCand:
    total: Decimal
    kind: str
    weight: float
    unit_index: int
    note: str = ""
    cue: bool = False


@dataclass
class Line:
    count: Decimal
    rate: Decimal | None
    total: Decimal | None
    label: str
    unit_index: int


@dataclass
class DocFacts:
    doc_id: str
    cands: list[PriceCand] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)
    withdrawn: list[tuple[Decimal, str, int]] = field(default_factory=list)
    deltas: list[tuple[Decimal, int]] = field(default_factory=list)       # signed total deltas
    conditional: list[tuple[str, int]] = field(default_factory=list)
    arithmetic: list[str] = field(default_factory=list)
    arrivals: list[tuple[int, str, int, bool]] = field(default_factory=list)   # (day, kind, unit_index, is_change)
    supersedes: list[tuple[str, bool, int]] = field(default_factory=list)      # (reference text, entire, unit)
    restates_all: bool = False
    notes: list[str] = field(default_factory=list)
    currency_gap: str | None = None


def _counts_near(text: str) -> list[tuple[Decimal, str]]:
    out = []
    for m in re.finditer(r"(\d[\d,]*(?:\.\d+)?)\s*(?:-\s*)?(?:x\s*)?([A-Za-z]{1,12})\b", text):
        out.append((to_decimal(m.group(1)), normalise_unit(m.group(2))))
    for w, n in NUMBER_WORDS.items():
        if re.search(r"\b" + w + r"\b", text, re.I):
            nm = re.search(r"\b" + w + r"\b\s*(?:\w+\s+){0,4}?([A-Za-z]+s)\b", text, re.I)
            out.append((Decimal(n), normalise_unit(nm.group(1)) if nm else "nos"))
    return [(c, u) for c, u in out if c is not None]


def _order_fraction(req: Requirements, count: Decimal, unit: str) -> Decimal | None:
    """count/whole-order in a unit; 1 means the full order."""
    if unit in {"inr", "rs", "lakh", "crore", "cr", "kva", "kw", "hp", "tr", "kv", "a", "mm", "day", "days", "week", "month",
                "pct", "dba", "lpm", "cfm", "stop", "floor", "pump"}:
        return None
    whole = req.count_for(unit) if unit else req.quantity
    if whole in (None, 0):
        return None
    return count / whole


def extract(doc, req: Requirements, is_revision: bool) -> DocFacts:
    f = DocFacts(doc.id)
    _tables(doc, req, f)
    for ui, u in enumerate(doc.units):
        if u.kind in ("row", "heading"):
            continue
        for sent in sentences(u.text):
            _prices_in_sentence(sent, ui, req, f, is_revision)
            _arrival_in_sentence(sent, ui, f)
            _supersession(sent, ui, f)
    # unit rate vs a printed extension stated in another sentence of the same document
    units_v = {c.total for c in f.cands if c.kind.startswith("unit rate") and c.weight > 0}
    tots = [c for c in f.cands if c.kind == "total" and c.weight > 0]
    if len(units_v) == 1 and tots:
        uv = next(iter(units_v))
        for c in tots:
            if c.total != uv and abs(c.total - uv) / max(uv, 1) < Decimal("0.5") and not any(
                    o.total == c.total for o in f.cands if o is not c and o.weight > 0):
                if req.unit_price_governs:
                    f.arithmetic.append(f"Unit rate gives {_n(uv)}; printed total {_n(c.total)}; unit rate governs.")
                    c.weight = 0.0
                else:
                    for o in f.cands:
                        if o.kind.startswith("unit rate"):
                            o.weight = 0.0
                    f.arithmetic.append(f"Unit rate gives {_n(uv)}; printed total {_n(c.total)}; total governs per RFQ.")
    # lines covering the whole order
    if f.lines and req.quantity:
        tot = sum((l.count for l in f.lines), Decimal(0))
        if tot == req.quantity and all(l.total is not None for l in f.lines):
            f.cands.append(PriceCand(sum(l.total for l in f.lines), "line sum", 2.0, f.lines[0].unit_index,
                                     "sum of priced lines", cue=True))
    return f


def _tables(doc, req: Requirements, f: DocFacts) -> None:
    rows = [(i, u) for i, u in enumerate(doc.units) if u.kind == "row"]
    if not rows:
        return
    header = None
    priced = []
    for i, u in rows:
        cells = u.cells
        nums = [cell_money(c) for c in cells]
        if header is None and sum(1 for c in cells if re.search(r"(?i)qty|quantity|rate|price|amount|total|cost|description|item", c)) >= 2:
            header = [c.lower() for c in cells]
            continue
        if header is None:
            continue
        col = {k: next((j for j, h in enumerate(header) if re.search(p, h)), None) for k, p in
               {"qty": r"qty|quantity", "rate": r"rate|unit\s*price|price", "amt": r"amount|total|subtotal|cost|value"}.items()}
        if col["amt"] == col["rate"]:
            col["amt"] = None
        rate = nums[col["rate"]] if col["rate"] is not None and col["rate"] < len(nums) else None
        amt = nums[col["amt"]] if col["amt"] is not None and col["amt"] < len(nums) else None
        if rate is None and amt is None:
            continue
        qcell = cells[col["qty"]] if col["qty"] is not None and col["qty"] < len(cells) else ""
        qm = re.match(r"\s*(\d[\d,.]*)\s*([A-Za-z]*)", qcell)
        q = to_decimal(qm.group(1)) if qm else None
        qu = normalise_unit(qm.group(2)) if qm and qm.group(2) else None
        if re.search(r"(?i)lump|lot|l\.?s\.?", qcell):
            q, qu = Decimal(1), "lot"
        priced.append((i, cells, q, qu, rate, amt))
    if not priced or header is None:
        return
    per_unit_table = any(re.search(r"per\s+(?!kg\b|m\b|mt\b)\w+|per[\-\s]\w+", h) for h in header)
    totals = []
    for i, cells, q, qu, rate, amt in priced:
        ext = None
        if rate is not None and q is not None:
            ext = rate * q
            if amt is not None and ext != amt:
                ratio = amt / ext if ext else 0
                if req.unit_price_governs and not (ratio in (Decimal(10), Decimal(100), Decimal("0.1"), Decimal("0.01"))):
                    f.arithmetic.append(f"Row '{cells[1] if len(cells) > 1 else cells[0]}': {q} x {rate} = {ext}, "
                                        f"stated {amt}; unit rate governs.")
                else:
                    f.arithmetic.append(f"Row extension {amt} kept over {q} x {rate} (decimal slip in unit rate).")
                    ext = amt
        elif amt is not None:
            ext = amt
        totals.append((i, cells, q, qu, ext))
    if len(totals) == 1:
        i, cells, q, qu, ext = totals[0]
        if ext is None:
            return
        frac = _order_fraction(req, q, qu) if (q is not None and qu not in (None, "lot")) else None
        if per_unit_table and req.quantity:
            f.cands.append(PriceCand(ext * req.quantity, "table (per unit)", 2.0, i, "single priced row x order quantity", True))
        elif frac is None or frac == 1 or (q == req.quantity):
            f.cands.append(PriceCand(ext, "table row", 2.0, i, "priced row", True))
        elif frac and frac != 1:
            f.cands.append(PriceCand(ext / frac, "table row (scaled)", 1.0, i, f"row covers {q} {qu}", False))
    else:
        s = sum((t[4] for t in totals if t[4] is not None), Decimal(0))
        if per_unit_table and req.quantity:
            f.cands.append(PriceCand(s * req.quantity, "table sum (per unit)", 2.0, totals[0][0], "sum of per-unit rows x order quantity", True))
        else:
            f.cands.append(PriceCand(s, "table sum", 2.0, totals[0][0], "sum of priced rows", True))


def _convert(ms, sent, req: Requirements, f: DocFacts):
    out = []
    for m in ms:
        if m.currency != req.currency:
            rate = req.fx.get(m.currency)
            if rate is None:
                f.notes.append(f"Amount in {m.currency} with no exchange rate in the RFQ: '{m.raw}'")
                f.currency_gap = m.currency
                continue
            f.notes.append(f"{m.raw} converted at 1 {m.currency} = {rate} {req.currency}")
            m.value = m.value * rate
            m.currency = req.currency
        # amount in words beside the figures: words prevail by default
        wm = WORDS_AMOUNT.match(sent[m.end:m.end + 120].lstrip(" ,;:")) if sent[m.end:m.end + 3].strip(" ,;:").startswith("(") or WORDS_AMOUNT.match(sent[m.end:].lstrip(" ,;:/-")) else None
        if wm:
            wv = words_to_number(wm.group(1))
            if wv is not None and wv != m.value:
                if req.words_prevail:
                    f.arithmetic.append(f"Figures {m.raw} differ from words '{wm.group(1).strip()}' ({wv}); words prevail.")
                    m.value = wv
                else:
                    f.arithmetic.append(f"Figures {m.raw} differ from words ({wv}); figures kept per RFQ.")
        out.append(m)
    return out


def _prices_in_sentence(sent: str, ui: int, req: Requirements, f: DocFacts, is_revision: bool) -> None:
    ms = _convert(find_money(sent), sent, req, f)
    if not ms:
        if PRICE_WITHDRAWN.search(sent) and not DISCOUNTISH.search(sent):
            _withdrawn(sent, ui, req, f)
        return
    if PRICE_WITHDRAWN.search(sent) and not DISCOUNTISH.search(sent):
        _withdrawn(sent, ui, req, f)
    q = req.quantity
    cond_sentence = bool(CONDITIONAL.search(sent)) and bool(DISCOUNTISH.search(sent))
    partial_here: list[Line] = []
    unit_here = []
    for idx, m in enumerate(ms):
        before = sent[max(0, m.start - 70):m.start]
        after = sent[m.end:m.end + 50]
        if m.per == "day" or re.search(r"(?i)\b(emd|bid\s+bond|pbg|guarantee|retention|ld|liquidated)\b[^.]{0,20}$", before):
            continue
        if cond_sentence or (CONDITIONAL.search(before[-45:]) and DISCOUNTISH.search(before[-60:] + after[:30])):
            f.conditional.append((sent.strip(), ui))
            continue
        if DISCOUNTISH.search(before[-40:]) and not re.search(r"(?i)\bto\s*$|revis|rate\s+of\s*$|price\s+of\s*$", before[-25:]):
            # "discount of INR x", "reduce ... by INR x": a delta, not a price
            if not CONDITIONAL.search(sent):
                _delta(m, sent, req, f, ui, sign=-1)
            continue
        if DELTA_BEFORE.search(before[-35:]) or DELTA_AFTER.match(after):
            _delta(m, sent, req, f, ui, sign=-1 if re.search(r"(?i)discount|reduc|less|rebate|lower", before[-40:] + after[:15]) else 1)
            continue
        if STALE_BEFORE.search(before[-12:]) or WITHDRAW_BEFORE.search(before[-30:]):
            continue
        cue = bool(REVISION.search(before[-60:])) or bool(REVISION.search(sent)) and is_revision
        win_b = before[-55:]
        win_a = after[:45]
        # explicit partial line: "(10 panels = INR 68,50,000)"
        pm = re.search(r"(\d[\d,]*)\s*([A-Za-z]+)\s*=\s*$", win_b)
        if pm and q is not None:
            cnt = to_decimal(pm.group(1))
            fr = _order_fraction(req, cnt, normalise_unit(pm.group(2)))
            if fr is not None and fr < 1:
                partial_here.append(Line(cnt, None, m.value, sent[:m.start].strip()[:80], ui))
                continue
            if fr == 1:
                f.cands.append(PriceCand(m.value, "total", 2.0, ui, "stated total", cue))
                continue
        is_total = bool(TOTAL_KW.search(win_b)) or bool(re.match(r"\s*(?:\([^)]*\)\s*)?(?:for|in\s+total)\b", win_a, re.I))
        per_before = re.search(r"per[\s\-]+\w+\s*(?:rate|price|cost|subtotal)?\s*(?:\([^)]*\))?\s*(?:to|of|:|is|at)?\s*$", win_b, re.I)
        if m.per and m.per != "day" and not (is_total and not per_before and not m.per):
            cnt = req.count_for(m.per, m.per_size)
            # a counted subset in the same sentence makes this a line rate
            line_cnt = None
            for c, u in _counts_near(sent[:m.start][-60:] + " " + sent[m.end:m.end + 40]):
                if u == m.per or (u and m.per and (u.startswith(m.per) or m.per.startswith(u))):
                    if q is not None and c < (req.count_for(m.per) or q):
                        line_cnt = c
            if line_cnt is not None:
                partial_here.append(Line(line_cnt, m.value, m.value * line_cnt, sent[:m.start].strip()[:80], ui))
                continue
            if cnt is not None:
                unit_here.append((m.value * cnt, m))
                f.cands.append(PriceCand(m.value * cnt, f"unit rate per {m.per}", 2.0, ui,
                                         f"{_n(m.value)} per {m.per} x {_n(cnt)}", cue))
            continue
        if is_total:
            counts = _counts_near(win_b + " " + win_a)
            if re.search(r"(?i)pair|both", win_b + win_a):
                counts.append((Decimal(2), "nos"))
            full, part = None, None
            for c, u in counts:
                fr = _order_fraction(req, c, u)
                if fr == 1:
                    full = True
                elif fr is not None and 0 < fr < 1:
                    part = (c, u, fr)
            if full or not counts or part is None:
                labelled = bool(re.search(r"\b(?:total|lot|package|lump[\s\-]?sum|commercial|order|bid|contract)\s*(?:price|value|amount|total|bid)?\s*(?:is|of|:|=)?\s*$|"
                                          r"\btotal\s+(?:price|bid|value|amount)\s*(?:is|of|:)?\s*$", win_b[-40:], re.I))
                f.cands.append(PriceCand(m.value, "total", 2.0 if (full or labelled) else 1.5, ui, "stated total", cue))
            else:
                c, u, fr = part
                partial_here.append(Line(c, None, m.value, sent[:m.start].strip()[:80], ui))
            continue
        if UNIT_KW.search(win_b) and q is not None:
            f.cands.append(PriceCand(m.value * q, "unit rate", 2.0, ui, f"{_n(m.value)} x {_n(q)}", cue))
            unit_here.append((m.value * q, m))
            continue
        # unlabelled amount: both readings, low weight
        if q is not None:
            f.cands.append(PriceCand(m.value * q, "unlabelled (as unit)", 0.5, ui, "unlabelled amount", cue))
        f.cands.append(PriceCand(m.value, "unlabelled (as total)", 0.5, ui, "unlabelled amount", cue))
    # unit rate vs total stated in one sentence: arithmetic rule
    tots = [c for c in f.cands if c.unit_index == ui and c.kind == "total"]
    if unit_here and tots:
        uv = unit_here[0][0]
        for c in tots:
            if c.total != uv and abs(c.total - uv) / max(uv, 1) < Decimal("0.5"):
                if req.unit_price_governs:
                    f.arithmetic.append(f"Unit rate gives {uv}; stated total {c.total}; unit rate governs.")
                    c.weight = 0.0
    f.lines.extend(partial_here)


def _delta(m, sent, req, f: DocFacts, ui, sign: int) -> None:
    cnt = req.count_for(m.per, m.per_size) if m.per else Decimal(1)
    if cnt is None:
        cnt = Decimal(1)
    f.deltas.append((sign * m.value * cnt, ui))


def _withdrawn(sent, ui, req, f: DocFacts) -> None:
    for c, u in _counts_near(sent):
        fr = _order_fraction(req, c, u)
        if fr is not None and 0 < fr < 1:
            f.withdrawn.append((c, sent.strip(), ui))
            return
    f.withdrawn.append((req.quantity or Decimal(0), sent.strip(), ui))


_DAY = re.compile(r"\bday\s*(\d{1,4})\b|\b(\d{1,4})\s*(?:calendar\s+|working\s+)?days?\b", re.I)
_DELIV_CTX = re.compile(r"arriv|deliver|site|dispatch|lead\s*time|promised|commitment|supply|from\s+(?:po|purchase|loi|order|date\s+of)|ex[\s\-]?works|shipment", re.I)
_NOT_DELIV = re.compile(r"validity|valid\b|payment|warranty|guarantee|retention|credit|rebate|discount|advance|\bbg\b|\blc\b|offer\s+validity|cure|notice|"
                        r"commissioning\s+period|defect", re.I)


def _arrival_in_sentence(sent: str, ui: int, f: DocFacts) -> None:
    for cl in clauses(sent):
        if not _DELIV_CTX.search(cl) or _NOT_DELIV.search(cl):
            continue
        dispatch_only = bool(re.search(r"dispatch|ex[\s\-]?works|shipment|ready", cl, re.I)) and not re.search(r"arriv|at\s+(?:the\s+)?site|to\s+site|site\s+deliver|deliver\w*\s+(?:at|to)\s+(?:your\s+)?site|/arrival|at\s+\w+\s+site", cl, re.I)
        change = bool(re.search(r"revis|improve|pull|slip|now|move|chang|from\s+day\s*\d+\s+to", cl, re.I))
        ft = re.search(r"from\s+day\s*(\d{1,4})\s+to\s+day\s*(\d{1,4})", cl, re.I)
        if ft:
            f.arrivals.append((int(ft.group(2)), "dispatch" if dispatch_only else "arrival", ui, True))
            continue
        wk = WEEKS.search(cl)
        if wk and re.search(r"from|of|after|within|in", cl, re.I):
            # a range ('8-10 weeks') is evaluated at its later end
            hi = int(wk.group(2) or wk.group(1))
            f.arrivals.append((hi * 7, "dispatch" if dispatch_only else "arrival", ui, change))
            if wk.group(2):
                f.notes.append(f"Delivery range '{wk.group(0)}' evaluated at {hi * 7} days")
            continue
        dr = DAYS_RANGE.search(cl)
        if dr:
            f.arrivals.append((int(dr.group(2)), "dispatch" if dispatch_only else "arrival", ui, change))
            f.notes.append(f"Delivery range '{dr.group(0)}' evaluated at its later end")
            continue
        vals = [int(m.group(1) or m.group(2)) for m in _DAY.finditer(cl)]
        vals = [v for v in vals if 0 < v < 1500]
        if vals:
            f.arrivals.append((vals[-1], "dispatch" if dispatch_only else "arrival", ui, change))


def _supersession(sent: str, ui: int, f: DocFacts) -> None:
    if re.match(r"\s*(subject|sub|re)\s*:", sent, re.I):
        return
    if not SUPERSEDE.search(sent):
        if re.search(r"all\s+other\s+terms\s+of\s+our\s+original\s+offer|all\s+other\s+terms.{0,40}(stand|remain)", sent, re.I):
            f.restates_all = True
        return
    partial = re.search(r"with\s+respect\s+to|regarding|in\s+respect\s+of|as\s+regards|only\s+(?:for|in)|in\s+so\s+far", sent, re.I)
    entire = bool(re.search(r"in\s+its\s+entirety|in\s+full|entirely|completely|in\s+toto", sent, re.I)) or not partial
    f.supersedes.append((sent, entire, ui))
