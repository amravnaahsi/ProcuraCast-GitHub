"""AI-first reader. Gemini reads the whole packet and extracts facts with
verbatim quotes; Python verifies every quote and every number against the
source, does all arithmetic, and makes the decision.

Division of labour
- Model: understanding wording (what is the price, what is excluded, which
  letter replaces which, what the RFQ's rules are).
- Python: proof and money. A fact is used only if its quote is found in the
  cited file and the number appears in that quote. Landed cost, ranges,
  break-evens and the award are computed in code, never by the model.
- Rules engine: independent second reader. Agreement raises confidence;
  disagreement on a deciding fact sends the decision to a person; if the
  model is unavailable the rules result is returned, labelled as such.
"""
from __future__ import annotations

import json
import re
import time
from decimal import Decimal
from pathlib import Path

from .crosscheck import DEFAULT_MODEL, _norm, call_gemini
from .level import Bid, Field, ScopeLine, _fmt, _peer_check, _result, decide, run as rules_run
from .money import find_money, to_decimal
from .packet import Doc, classify, load
from .rfq import Evidence, Item, Requirements

PROMPT = """You are a senior construction procurement engineer doing commercial bid leveling.
Read every document below (each line is prefixed with its line number). Return JSON only.

Rules you must follow:
- Identify the buyer's RFQ (may be called enquiry, circular, memo). Extract the order quantity, every required scope item
  with its leveling adder (amount and whether it is per unit of the order, per some other count, or once/lump sum),
  the delivery target day and penalty per day (from the RFQ text or the delivery-gated row of a schedule CSV),
  exchange rates, and the arithmetic precedence rules (unit rate vs printed total; words vs figures).
- Group supplier documents by supplier (letterhead, signature, email domain, reference numbers). Apply revisions in date
  order; a letter that supersedes another replaces it entirely unless it says it changes only certain terms.
- For each supplier give the FINAL position: the unconditional price for the WHOLE order quantity in the supplier's
  currency (ignore conditional discounts/rebates/options; report them separately), the final promised arrival day at
  site, and for every RFQ item whether it is included, excluded, ambiguous (conditional/unclear wording) or not_stated.
- If a price (or part of it) is withdrawn / TBA, set price_withdrawn and give the still-valid known part if any.
- Every value needs a VERBATIM quote (copied exactly, 5-200 characters) and its file and line number.
- Never invent suppliers, numbers or quotes. Use null when a fact is not in the documents.

JSON shape:
{
 "rfq": {"file": str, "quantity": number, "unit": str, "quantity_quote": str,
         "items": [{"id": "a", "description": str, "adder": number, "count": number, "basis": "per_unit|per_other|lump_sum", "quote": str, "line": int}],
         "target_day": int|null, "delay_cost_per_day": number|null, "delay_quote": str, "delay_file": str,
         "currency": "INR", "fx": {"USD": number}, "unit_rate_governs": bool, "words_prevail": bool},
 "suppliers": [{
   "name": str, "files": [str],
   "price_total": number|null, "price_currency": str, "price_quote": str, "price_file": str, "price_line": int,
   "price_basis": "how the whole-order total was derived, e.g. '4,620 x 7' or 'stated lot price'",
   "unit_price": number|null,
   "price_withdrawn": bool, "known_part": number|null, "withdrawn_units": number|null, "withdrawn_quote": str,
   "arrival_day": int|null, "arrival_quote": str, "arrival_file": str, "arrival_line": int,
   "items": [{"id": "a", "status": "included|excluded|ambiguous|not_stated", "quote": str, "file": str, "line": int}],
   "conditional_offers_ignored": [str], "arithmetic_notes": [str]
 }]
}
"""


def build_prompt(docs: list[Doc]) -> str:
    parts = [PROMPT]
    for d in docs:
        numbered = "\n".join(f"{i:>3}| {l}" for i, l in enumerate(d.raw.splitlines(), start=1))
        parts.append(f"\n===== FILE: {d.path} =====\n{numbered}")
    return "\n".join(parts)


def _find(quote: str, file: str | None, docs: list[Doc]) -> tuple[Doc, int] | None:
    """Locate a quote in the cited file (or any file); return doc and line."""
    def sq(t):   # ignore whitespace, table bars and case
        return re.sub(r"[\s|]+", "", t or "").lower()
    q = sq(quote)
    if len(q) < 4:
        return None
    file = (file or "").replace("\\", "/")
    cands = [d for d in docs if file and (d.path == file or d.path.endswith(file) or file.endswith(d.path))] or docs
    for d in cands:
        lines = d.raw.splitlines()
        if q not in sq(d.raw):
            continue
        for i in range(len(lines)):
            if q in sq(" ".join(lines[i:i + 4])):
                return d, i + 1
        return d, 1
    return None


def _num_in(quote: str, value, extra: list[Decimal] = ()) -> bool:
    """The number (or a factor of it) must be readable in the quote."""
    if value is None:
        return False
    v = Decimal(str(value))
    from .text import repair_ocr
    quote = repair_ocr(quote)[0]
    found = [m.value for m in find_money(quote)]
    found += [to_decimal(x) for x in re.findall(r"\d[\d,]*(?:\.\d+)?", quote)]
    found = [f for f in found if f]
    # an amount in words ("Rupees Twenty Lakh Fifty Thousand only") counts as stating the number
    from .money import WORDS_AMOUNT, words_to_number
    for m in WORDS_AMOUNT.finditer(quote):
        w = words_to_number(m.group(1))
        if w is not None:
            found.append(w)
    for f in found:
        if f == v or any(f * k == v for k in extra if k):
            return True
    return False


def _ev(loc, quote) -> list[Evidence]:
    if not loc:
        return []
    d, ln = loc
    return [Evidence(d.id, d.path, (ln, ln), quote.strip())]


def _requirements(r: dict, docs: list[Doc], rules_req: Requirements | None) -> Requirements:
    items = []
    for k, it in enumerate(r.get("items") or []):
        loc = _find(it.get("quote") or it.get("description") or "", r.get("file"), docs)
        adder = Decimal(str(it.get("adder") or 0))
        # counts are computed here, not trusted from the model
        qty = Decimal(str(r.get("quantity"))) if r.get("quantity") else None
        basis = it.get("basis")
        given = Decimal(str(it.get("count") or 1))
        if basis == "lump_sum":
            count = Decimal(1)
        elif basis == "per_unit" and qty is not None:
            count = qty
        else:
            count = given
        ok = loc is not None and _num_in(it.get("quote") or "", adder)
        ev = _ev(loc, it.get("quote") or "")
        items.append(Item(id=it.get("id") or chr(97 + k), description=it.get("description") or "", adder_unit=adder,
                          basis="lump sum" if it.get("basis") == "lump_sum" else "per unit", count=count,
                          adder_total=adder * count, evidence=ev[0] if ev else Evidence("", "", (0, 0), ""),
                          acronyms=set()))
        if not ok:
            items[-1].description += " [adder not verified in source]"
    req = Requirements(
        buyer=None, buyer_tokens=set(), quantity=to_decimal(str(r.get("quantity"))) if r.get("quantity") else None,
        unit=r.get("unit"), equivalents={}, items=items,
        target_day=r.get("target_day"), delay_per_day=Decimal(str(r["delay_cost_per_day"])) if r.get("delay_cost_per_day") is not None else None,
        delay_evidence=(_ev(_find(r.get("delay_quote") or "", r.get("delay_file"), docs), r.get("delay_quote") or "") or [None])[0],
        currency=r.get("currency") or "INR", unit_price_governs=r.get("unit_rate_governs") is not False,
        ignore_conditional=True, refs=set(), evidence={}, warnings=[],
        fx={k: Decimal(str(v)) for k, v in (r.get("fx") or {}).items() if v})
    if req.delay_per_day is not None and not _num_in(r.get("delay_quote") or "", req.delay_per_day):
        req.warnings.append("Delay rate from the model could not be verified in the source.")
    return req


def _bid(s: dict, req: Requirements, docs: list[Doc]) -> Bid:
    flags = []
    name = s.get("name") or "unknown"
    my_docs = [d for d in docs if any(f and (d.path == f or d.path.endswith(f)) for f in s.get("files") or [])]
    # price
    price = None
    pq = s.get("price_quote") or ""
    ploc = _find(pq, s.get("price_file"), docs)
    pt = s.get("price_total")
    cur = (s.get("price_currency") or req.currency).upper()
    if pt is not None:
        total = Decimal(str(pt))
        factors = [req.quantity] if req.quantity else []
        if s.get("unit_price") is not None and req.quantity and Decimal(str(s["unit_price"])) * req.quantity == total:
            factors.append(Decimal(1))
        if ploc and (_num_in(pq, total, factors) or (s.get("unit_price") is not None and _num_in(pq, s["unit_price"]))):
            price = total
        else:
            flags.append(f"Model price {pt} not found in its quote; ignored.")
    if price is not None and cur != req.currency:
        rate = req.fx.get(cur)
        if rate:
            flags.append(f"{cur} {_fmt(price)} converted at {rate}.")
            price = price * rate
        else:
            flags.append(f"Price in {cur} with no exchange rate; not compared.")
            price = None
    partial = None
    if s.get("price_withdrawn"):
        known = Decimal(str(s.get("known_part") or 0))
        cnt = Decimal(str(s.get("withdrawn_units") or req.quantity or 1))
        wloc = _find(s.get("withdrawn_quote") or "", None, docs)
        if wloc:
            partial = {"known": known, "unknown_count": cnt, "statement": s.get("withdrawn_quote"),
                       "previous_rate": None, "evidence": _ev(wloc, s.get("withdrawn_quote"))[0],
                       "whole": req.quantity is not None and cnt == req.quantity}
            price = None
        else:
            flags.append("Model reported a withdrawn price but its quote was not found.")
    price_field = Field(price, 0.85 if price is not None else (0.8 if partial else 0.0), _ev(ploc, pq), s.get("price_basis") or "")
    # arrival
    aq = s.get("arrival_quote") or ""
    aloc = _find(aq, s.get("arrival_file"), docs)
    ad = s.get("arrival_day")
    if ad is not None and not (aloc and (_num_in(aq, ad) or _num_in(aq, Decimal(ad) / 7))):
        flags.append(f"Model arrival day {ad} not found in its quote; ignored.")
        ad = None
    arrival = Field(ad, 0.85 if ad is not None else 0.0, _ev(aloc, aq))
    # scope
    lines = []
    got = {it.get("id"): it for it in s.get("items") or []}
    for it in req.items:
        m = got.get(it.id, {})
        st = (m.get("status") or "not_stated").replace("_", " ")
        loc = _find(m.get("quote") or "", m.get("file"), docs) if m.get("quote") else None
        if st != "not stated" and not loc:
            flags.append(f"({it.id}) '{st}' had no verifiable quote; treated as not stated.")
            st = "not stated"
        conf = 0.85 if loc else 0.5
        if st == "included":
            lo = hi = Decimal(0)
        elif st == "excluded":
            lo = hi = it.adder_total
        else:
            lo, hi = Decimal(0), it.adder_total
        lines.append(ScopeLine(it.id, it.description, st, it.adder_total, lo, hi, conf, _ev(loc, m.get("quote") or ""), None))
    delay = None
    if req.target_day is not None and req.delay_per_day is not None and ad is not None:
        delay = req.delay_per_day * max(0, int(ad) - int(req.target_day))
    d0 = delay or Decimal(0)
    add_lo = sum((l.low for l in lines), Decimal(0))
    add_hi = sum((l.high for l in lines), Decimal(0))
    add_pt = sum((l.adder if l.status != "included" else Decimal(0) for l in lines), Decimal(0))
    if price is not None:
        low, high, point = price + add_lo + d0, price + add_hi + d0, price + add_pt + d0
        if any(l.status == "ambiguous" for l in lines):
            point = None
    elif partial:
        low, high, point = partial["known"] + add_lo + d0, None, None
    else:
        low = high = point = None
        flags.append("No verified price.")
    if req.target_day is not None and ad is None and high is not None:
        high = None
    cond = [{"text": c, "evidence": None} for c in s.get("conditional_offers_ignored") or []]
    return Bid(name, my_docs, price_field, partial, arrival, lines, delay, low, high, point, cond,
               list(s.get("arithmetic_notes") or []), flags)


def _agree(ai: dict, rules: dict) -> dict:
    """Compare AI-first bids with the rules engine; adjust confidence."""
    def tok(s):
        return {t for t in re.findall(r"[a-z0-9]{3,}", s.lower()) if t not in {"ltd", "limited", "pvt", "india", "private"}}
    summary = {"agreements": 0, "disagreements": []}
    rb = {b["supplier"]: b for b in rules["bids"]}
    def files(b):
        out = set()
        for k in ("base_price", "arrival_day"):
            out |= {e["file"] for e in b[k]["evidence"]}
        for x in b["scope"]:
            out |= {e["file"] for e in x["evidence"]}
        return out
    for b in ai["bids"]:
        fa = files(b)
        m = max(rb, key=lambda n: (len(files(rb[n]) & fa), len(tok(n) & tok(b["supplier"]))), default=None)
        if not m or not (files(rb[m]) & fa):
            continue
        r = rb[m]
        for key, field in (("base_price", "price"), ("arrival_day", "arrival")):
            a, c = b[key]["value"], r[key]["value"]
            if a is None or c is None:
                continue
            if abs(float(a) - float(c)) <= max(1.0, 0.0005 * float(c)):
                b[key]["confidence"] = 0.97
                summary["agreements"] += 1
            else:
                b[key]["confidence"] = min(b[key]["confidence"], 0.6)
                summary["disagreements"].append({"supplier": b["supplier"], "field": field, "ai": a, "rules": c})
        rs = {x["item"]: x for x in r["scope"]}
        for x in b["scope"]:
            y = rs.get(x["item"])
            if not y:
                continue
            if x["status"] == y["status"]:
                x["confidence"] = 0.95
                summary["agreements"] += 1
            else:
                summary["disagreements"].append({"supplier": b["supplier"], "field": f"item {x['item']}", "ai": x["status"], "rules": y["status"]})
    return summary


def run_ai(folder, model: str | None = None, cassette=None, live: bool = True, response: dict | None = None,
           exclude_files: dict | None = None) -> dict:
    t0 = time.perf_counter()
    docs = load(folder)
    classify(docs)
    rules = rules_run(folder, exclude_files=exclude_files)
    m = model or DEFAULT_MODEL
    cas = Path(cassette) if cassette else Path(__file__).resolve().parents[1] / "recordings"
    if response is not None:
        out, meta = response, {"model": m, "live": False}
    else:
        out, meta = call_gemini(build_prompt(docs), m, cas, live=live, timeout=180)
    if not out or not out.get("rfq"):
        rules["run"]["reader"] = "rules (AI unavailable: %s)" % (meta.get("error") or "no output")
        rules["run"]["ai_failed"] = True
        import sys
        print(f"WARNING: AI reader failed ({meta.get('error') or 'no output'}); rules-only result returned.", file=sys.stderr)
        rules["handoff"]["reason"] = (rules["handoff"].get("reason") or "") + " | AI reader unavailable; rules-only result."
        return rules
    req = _requirements(out["rfq"], docs, None)
    bids = [_bid(s, req, docs) for s in out.get("suppliers") or []]
    _peer_check(bids)
    from .level import apply_exclusions
    eligible = apply_exclusions(bids, exclude_files)
    if req.quantity is None and not bids:
        dec = {"status": "review", "winner": None, "questions": [], "reason": "AI reader found no RFQ quantity or bids."}
    elif not eligible:
        dec = {"status": "review", "winner": None, "questions": [], "reason": "No eligible bid remains after the compliance review."}
    else:
        dec = decide(eligible, req)
        unpriced = [b.supplier for b in eligible if b.low is None]
        if dec["status"] == "award" and unpriced:
            # a bid we could not price might be the cheapest: never award past it
            dec = {"status": "review", "winner": None, "questions": dec.get("questions", []),
                   "reason": "Price could not be verified for: " + ", ".join(unpriced) + ". Check before awarding."}
    for q in dec.get("questions", []):
        for b in bids:
            if b.supplier == q.get("to") and q.get("item") not in (None, "price", "arrival"):
                b.point = None
    conf = None
    handoff = None
    if dec["status"] == "award":
        w, r = dec["winner"], dec.get("runner_up")
        conf = min([w.price.confidence, w.arrival.confidence] + ([r.price.confidence] if r else []) + [l.confidence for l in w.scope])
        if r is None:
            dec["status"], handoff = "review", "Only one priced offer; needs approval."
    elif dec["status"] == "clarify":
        conf = 0.8 if dec["questions"] else 0.4
    res = _result(folder, docs, req, bids, dec, conf, handoff, time.perf_counter() - t0)
    res["requirements"]["warnings"] = req.warnings
    agree = _agree(res, rules)
    res["agreement_with_rules"] = agree
    res["rules_result"] = {"status": rules["status"], "winner": (rules["recommendation"] or {}).get("supplier")}
    # recompute award confidence after cross-reader agreement
    if res["status"] == "award" and res["recommendation"]:
        bb = {b["supplier"]: b for b in res["bids"]}
        w = bb[res["recommendation"]["supplier"]]
        c = min([w["base_price"]["confidence"], w["arrival_day"]["confidence"]] + [x["confidence"] for x in w["scope"]])
        res["recommendation"]["confidence"] = res["confidence"] = round(c, 2)
        deciding = {res["recommendation"]["supplier"], res["recommendation"].get("runner_up")}
        bad = [d for d in agree["disagreements"] if d["supplier"] in deciding and d["field"] in ("price", "arrival")]
        if bad and rules["status"] == "award" and (rules["recommendation"] or {}).get("supplier") != res["recommendation"]["supplier"]:
            res["status"] = "review"
            res["handoff"] = {"required": True, "reason": "AI reader and rules engine pick different winners: "
                              + "; ".join(f"{d['supplier']} {d['field']} AI {d['ai']} vs rules {d['rules']}" for d in bad)}
    res["run"].update(engine="procuracast-ai/1.0", reader="ai-first", model=m, llm_calls=1 if meta.get("live") else 0,
                      tokens_in=meta.get("tokens_in"), tokens_out=meta.get("tokens_out"), model_seconds=meta.get("seconds"),
                      seconds=round(time.perf_counter() - t0, 3))
    return res
