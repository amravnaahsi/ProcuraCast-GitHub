"""Level every offer to the RFQ's scope and decide: award, ask, or hand off.

Decision rule
-------------
Each bid's landed cost is an interval. Ambiguous scope and items a bid never
mentions span [0, adder]; a withdrawn price is unbounded above. A bid is
awarded only if its worst case beats every other bid's best case. Otherwise
the tool names the unknowns that can change the winner and the break-even
value for each, so the buyer asks one precise question instead of fifty.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from .offer import DocFacts, PriceCand, extract
from .packet import Doc, classify, group_suppliers, identify, load
from .rfq import Evidence, Requirements, read_requirements
from .scope import ALL_INCL, BLANKET_EXCL, ScopeHit, build_models, norm_tokens, delivery_term_hits, resolve, scope_hits
from .text import parse_dates

ENGINE = "procuracast-rules/1.0"


def _ev(doc: Doc, ui: int) -> Evidence:
    u = doc.units[ui]
    return Evidence(doc.id, doc.path, (u.start_line, u.end_line), doc.quote(u.start_line, u.end_line))


def _fmt(v: Decimal | None) -> str:
    if v is None:
        return "unknown"
    v = v.quantize(Decimal(1)) if v == v.to_integral() else v
    s = str(int(v)) if v == v.to_integral() else str(v)
    neg = s.startswith("-")
    s = s.lstrip("-")
    if "." in s:
        s, dec = s.split(".")
        dec = "." + dec
    else:
        dec = ""
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        head = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head)
        s = head + "," + tail
    return ("-" if neg else "") + s + dec


def choose(cands: list[PriceCand]) -> tuple[Decimal | None, float, list[PriceCand]]:
    clusters: list[list[PriceCand]] = []
    for c in cands:
        if c.weight <= 0:
            continue
        for cl in clusters:
            ref = cl[0].total
            if ref and abs(c.total - ref) <= max(Decimal(1), ref * Decimal("0.0005")):
                cl.append(c)
                break
        else:
            clusters.append([c])
    if not clusters:
        return None, 0.0, []
    def key(cl):
        w = sum(c.weight for c in cl)
        kinds = len({c.unit_index for c in cl})
        return (w + 0.25 * (kinds - 1), any(c.cue for c in cl))
    best = max(clusters, key=key)
    return best[0].total, sum(c.weight for c in best), best


@dataclass
class Field:
    value: object
    confidence: float
    evidence: list[Evidence] = field(default_factory=list)
    note: str = ""

    def to_dict(self):
        v = self.value
        if isinstance(v, Decimal):
            v = float(v) if v != v.to_integral() else int(v)
        return {"value": v, "confidence": round(self.confidence, 2), "evidence": [e.to_dict() for e in self.evidence], "note": self.note}


@dataclass
class ScopeLine:
    item: str
    description: str
    status: str
    adder: Decimal
    low: Decimal
    high: Decimal
    confidence: float
    evidence: list[Evidence]
    source_doc: str | None


@dataclass
class Bid:
    supplier: str
    docs: list[Doc]
    price: Field
    partial: dict | None
    arrival: Field
    scope: list[ScopeLine]
    delay: Decimal | None
    low: Decimal | None
    high: Decimal | None
    point: Decimal | None
    conditional: list[dict]
    arithmetic: list[str]
    flags: list[str]


def _price_conf(score: float, arith: bool) -> float:
    c = 0.95 if score >= 3.5 else 0.88 if score >= 2 else 0.7 if score >= 1.5 else 0.5
    return min(c, 0.85) if arith else c


def _ref_doc(text: str, group: list[Doc], self_doc: Doc) -> Doc | None:
    others = [d for d in group if d is not self_doc]
    ds = [x for x, _ in parse_dates(text)]
    for d in others:
        if d.date and d.date in ds:
            return d
    for d in others:
        for r in d.refs:
            if r and r in text and r not in self_doc.refs - d.refs:
                pass
    m = re.search(r"\b(revision|rev|addendum|add|amendment|r)[\s\-.]*(\d+)\b", text, re.I)
    if m:
        lab = ("rev" if m.group(1).lower().startswith(("rev", "r", "amend")) else "add") + m.group(2)
        for d in others:
            if d.label == lab:
                return d
    return None


def level_supplier(name: str, group: list[Doc], req: Requirements, models) -> Bid:
    flags: list[str] = []
    facts = {d.id: extract(d, req, i > 0) for i, d in enumerate(group)}
    # supersession: drop revisions replaced in their entirety
    active = list(group)
    for d in group[1:]:
        sups = facts[d.id].supersedes
        found = False
        for text, entire, ui in sups:
            ref = _ref_doc(text, group, d)
            if ref is None:
                continue
            found = True
            if entire and ref is not group[0] and ref in active and (ref.date or 0) and (not d.date or not ref.date or ref.date <= d.date):
                active.remove(ref)
        if sups and not found:
            flags.append(f"{d.path}: supersedes an earlier letter that could not be identified; applied in date order")
    base = group[0]
    price: Decimal | None = None
    price_field = Field(None, 0.0)
    partial = None
    arrival_field = Field(None, 0.0)
    conditional, arithmetic = [], []
    scope: dict[str, tuple[ScopeHit, Doc]] = {}
    for i, d in enumerate(active):
        fx: DocFacts = facts[d.id]
        conditional += [{"text": t, "evidence": _ev(d, ui).to_dict()} for t, ui in fx.conditional]
        flags += [n for n in fx.notes if n not in flags]
        if fx.currency_gap:
            flags.append(f"Prices in {fx.currency_gap} cannot be compared without an exchange rate.")
        value, score, support = choose(fx.cands)
        strong = value is not None and (score >= 2 or (i == 0 and score >= 1) or (score >= 1.5 and any(c.cue for c in support)))
        if i > 0 and strong and price is not None and value != price and not any(c.cue for c in support) and score < 3:
            strong = False   # an incidental restatement of a component, not a revised price
        if fx.arithmetic and not strong:
            arithmetic += [f"{d.path}: {a}" for a in fx.arithmetic if "words" in a]
        if strong:
            if fx.arithmetic:
                arithmetic += [f"{d.path}: {a}" for a in fx.arithmetic]
            price = value
            evs = []
            for c in support:
                e = _ev(d, c.unit_index)
                if all(e.lines != x.lines or e.doc != x.doc for x in evs):
                    evs.append(e)
            note = "; ".join(sorted({c.note for c in support}))
            price_field = Field(price, _price_conf(score, bool(fx.arithmetic)), evs, note)
            partial = None
        elif i > 0 and fx.deltas and price is not None and not fx.withdrawn:
            delta = sum((x for x, _ in fx.deltas), Decimal(0))
            price = price + delta
            price_field = Field(price, 0.7, price_field.evidence + [_ev(d, fx.deltas[0][1])],
                                f"previous price adjusted by {_fmt(delta)}")
        if fx.withdrawn:
            cnt, text, ui = fx.withdrawn[0]
            known_lines = [l for l in fx.lines if l.total is not None]
            known_cnt = sum((l.count for l in known_lines), Decimal(0))
            if req.quantity is not None and cnt < req.quantity:
                if known_lines and known_cnt + cnt == req.quantity:
                    known = sum(l.total for l in known_lines)
                    conf = 0.85
                else:
                    known = (price or Decimal(0)) * (req.quantity - cnt) / req.quantity
                    conf = 0.5
                    flags.append("Known part of a partially withdrawn price was prorated.")
                prev_rate = None
                prev_lines = [l for x in active[:i] for l in facts[x.id].lines if l.count == cnt and l.total]
                if prev_lines:
                    prev_rate = prev_lines[-1].total / cnt
                partial = {"known": known, "unknown_count": cnt, "statement": text, "previous_rate": prev_rate,
                           "evidence": _ev(d, ui)}
                price = None
                price_field = Field(None, conf, [_ev(d, ui)], f"price withdrawn for {cnt} of {req.quantity} units; known part {_fmt(known)}")
            else:
                prev_total = price
                price = None
                partial = {"known": Decimal(0), "unknown_count": req.quantity or Decimal(1), "statement": text,
                           "previous_rate": (prev_total / req.quantity) if prev_total and req.quantity else None,
                           "evidence": _ev(d, ui), "whole": True}
                price_field = Field(None, 0.8, [_ev(d, ui)], "whole price withdrawn; replacement not yet quoted")
        # arrival
        arr = [a for a in fx.arrivals if a[1] == "arrival"] or [a for a in fx.arrivals if a[1] == "dispatch"]
        if arr:
            changes = [a for a in arr if a[3]]
            pick = (changes or arr)[-1]
            vals = {a[0] for a in arr}
            conf = 0.9 if len(vals) == 1 else (0.8 if changes else 0.55)
            if pick[1] == "dispatch":
                conf = 0.5
                flags.append(f"{d.path}: only a dispatch day is stated; arrival not confirmed")
            arrival_field = Field(pick[0], conf, [_ev(d, pick[2])], "dispatch day" if pick[1] == "dispatch" else "")
        # scope
        hits = scope_hits(d, models) + delivery_term_hits(d, req.items)
        res = resolve(hits)
        allm = ALL_INCL.search(d.text) if i > 0 else None
        if allm:
            aui = next((k for k, u in enumerate(d.units) if ALL_INCL.search(u.text)), 0)
            for it in req.items:
                if it.id in res and res[it.id].status == "excluded":
                    continue
                if it.id not in scope or scope[it.id][0].status != "included":
                    res[it.id] = ScopeHit(it.id, "included", "strong", 0.6, allm.group(0), aui)
        for k, h in res.items():
            scope[k] = (h, d)
    blanket = next(((d, k) for d in active for k, u in enumerate(d.units) if BLANKET_EXCL.search(u.text)), None)
    # assemble scope lines
    lines: list[ScopeLine] = []
    for it in req.items:
        if it.id in scope:
            h, d = scope[it.id]
            st = h.status
            conf = {"strong": 0.9, "heading": 0.85, "medium": 0.75, "weak": 0.65}.get(h.strength, 0.6)
            if h.score < 0.5:
                conf -= 0.1
            ev = []
            if d.units and h.unit_index < len(d.units):
                u = d.units[h.unit_index]
                ev = [Evidence(d.id, d.path, (u.start_line, u.end_line), re.sub(r"\s+", " ", h.clause).strip())]
            src = d.id
        elif blanket:
            bd, bk = blanket
            st, conf, ev, src = "excluded", 0.8, [_ev(bd, bk)], bd.id
        else:
            st, conf, ev, src = "not stated", 0.5, [], None
        adder = it.adder_total
        if st == "included":
            lo = hi = Decimal(0)
        elif st == "excluded":
            lo = hi = adder
        else:
            lo, hi = Decimal(0), adder
        lines.append(ScopeLine(it.id, it.description, st, adder, lo, hi, conf, ev, src))
    # delay
    delay = None
    if req.target_day is not None and req.delay_per_day is not None and arrival_field.value is not None:
        delay = req.delay_per_day * max(0, int(arrival_field.value) - req.target_day)
    elif req.target_day is not None:
        flags.append("No promised arrival day found.")
    add_lo = sum((l.low for l in lines), Decimal(0))
    add_hi = sum((l.high for l in lines), Decimal(0))
    add_pt = sum((l.adder if l.status != "included" else Decimal(0) for l in lines), Decimal(0))
    d0 = delay or Decimal(0)
    if price is not None:
        low, high, point = price + add_lo + d0, price + add_hi + d0, price + add_pt + d0
        if any(l.status == "ambiguous" for l in lines):
            point = None
    elif partial:
        low = partial["known"] + add_lo + d0
        high, point = None, None
    else:
        low = high = point = None
        flags.append("No price could be read.")
    if req.target_day is not None and arrival_field.value is None and high is not None:
        high = None
    return Bid(name, group, price_field, partial, arrival_field, lines, delay, low, high, point, conditional, arithmetic, flags)


def _peer_check(bids: list[Bid]) -> None:
    """A price far from every other bid usually means a misread unit or basis."""
    for b in bids:
        v = b.price.value
        others = sorted(o.price.value for o in bids if o is not b and isinstance(o.price.value, Decimal))
        if not isinstance(v, Decimal) or not others:
            continue
        med = others[len(others) // 2]
        if med and (v > med * Decimal("1.6") or v < med * Decimal("0.6")):
            b.price.confidence = min(b.price.confidence, 0.4)
            b.flags.append(f"Price {_fmt(v)} is far from the other bids (median {_fmt(med)}); check units and basis.")


def decide(bids: list[Bid], req: Requirements) -> dict:
    priced = [b for b in bids if b.low is not None]
    if len(priced) < 1:
        return {"status": "review", "winner": None, "questions": [], "reason": "No bid could be priced."}
    finite = [b for b in priced if b.high is not None]
    questions = []
    if finite:
        w = min(finite, key=lambda b: (b.high, b.low))
        others = [b for b in priced if b is not w]
        if all(w.high < o.low for o in others):
            runner = min(others, key=lambda b: b.low) if others else None
            return {"status": "award", "winner": w, "runner_up": runner,
                    "margin": (runner.low - w.high) if runner else None, "questions": []}
        if all(w.high <= o.low for o in others):
            tie = [o for o in others if o.low == w.high]
            return {"status": "clarify", "winner": None, "questions": [{
                "to": "buyer", "question": f"{w.supplier} and {', '.join(o.supplier for o in tie)} tie at {_fmt(w.high)}. "
                                           "Which tie-break applies?", "break_even": None}], "reason": "tie"}
    # the decision depends on unknowns: find which ones
    best_other_cache = {}
    for b in priced:
        others = [o for o in priced if o is not b]
        if not others:
            continue
        rivals_hi = [o.high for o in others if o.high is not None]
        if not rivals_hi:
            continue
        rival_best = min(rivals_hi)
        rival = min((o for o in others if o.high is not None), key=lambda o: o.high)
        if b.low < rival_best and (b.high is None or b.high > rival_best):
            # b can win or lose depending on its unknowns
            for l in b.scope:
                if l.low != l.high:
                    rest_lo = b.low - l.low
                    be = rival_best - rest_lo
                    if 0 < be < l.adder or (b.high is not None and b.high - (l.high - l.low) < rival_best):
                        questions.append({
                            "to": b.supplier,
                            "question": f"Does your price include '{l.description}'? "
                                        f"Your wording is {'ambiguous' if l.status == 'ambiguous' else 'silent on it'}.",
                            "why": f"If included, {b.supplier} lands at {_fmt(b.low)} and wins. If excluded (+{_fmt(l.adder)}), "
                                   f"{rival.supplier} at {_fmt(rival_best)} wins.",
                            "break_even": float(be), "item": l.item,
                            "evidence": [e.to_dict() for e in l.evidence]})
            if b.partial:
                c = b.partial["unknown_count"]
                be_rate = (rival_best - b.low) / c
                prev = b.partial.get("previous_rate")
                whole = b.partial.get("whole")
                questions.append({
                    "to": b.supplier,
                    "question": ("What is your revised firm price for the whole lot? You withdrew the earlier price."
                                 if whole else f"What is your firm price for the {c} units whose price you withdrew?"),
                    "why": (f"Below {_fmt(rival_best - b.low)} for the lot (after its other terms) it beats " if whole else
                            f"{b.supplier}'s known part lands at {_fmt(b.low)}. Below {_fmt(be_rate)} per unit it beats ")
                           + 
                           f"{rival.supplier} ({_fmt(rival_best)}); above it, {rival.supplier} wins."
                           + (f" Its earlier rate for these units was {_fmt(prev)}." if prev else ""),
                    "break_even": float(be_rate), "item": "price",
                    "evidence": [b.partial["evidence"].to_dict()]})
            if b.high is None and not b.partial and req.target_day is not None and b.arrival.value is None:
                questions.append({"to": b.supplier, "question": "What is your promised arrival day at site?",
                                  "why": "Delay cost cannot be priced without it.", "break_even": None, "item": "arrival"})
    # unknowns on a bid that sets the bar for others
    if not questions:
        for b in priced:
            for l in b.scope:
                if l.low != l.high:
                    questions.append({"to": b.supplier, "question": f"Confirm whether '{l.description}' is included.",
                                      "why": "Unresolved scope.", "break_even": None, "item": l.item})
    return {"status": "clarify", "winner": None, "questions": questions, "reason": "decision depends on unresolved facts"}


def apply_exclusions(bids, exclude_files: dict | None):
    """Bids whose documents a specialist marked ineligible stay in the report but leave the award."""
    if not exclude_files:
        return bids
    keep = []
    for b in bids:
        reason = next((r for d in b.docs for f, r in exclude_files.items() if d.path == f or d.path.endswith(f) or f.endswith(d.path)), None)
        if reason:
            b.flags.append(f"Not eligible for award: {reason}")
            b.excluded = reason
        else:
            keep.append(b)
    return keep


def run(folder: str | Path, handoff_threshold: float = 0.6, reader: str = "rules", model: str | None = None,
        cassette: str | Path | None = None, live: bool = True, exclude_files: dict | None = None) -> dict:
    """Level a folder of procurement documents.

    reader="rules": deterministic engine only (offline, no cost).
    reader="dual": also ask a language model to read the packet and cross-check
    every price, arrival day and scope status (see crosscheck.py)."""
    t0 = time.perf_counter()
    docs = load(folder)
    classify(docs)
    req = read_requirements(docs)
    identify(docs, req.buyer_tokens, req.refs)
    groups = group_suppliers(docs)
    unit_words = set()
    for u in [req.unit] + list(req.equivalents):
        if u:
            unit_words |= set(norm_tokens(u)) | {u}
    models = build_models(req.items, [d.text for d in docs], unit_words)
    bids = [level_supplier(n, g, req, models) for n, g in groups.items()]
    _peer_check(bids)
    eligible = apply_exclusions(bids, exclude_files)
    if req.quantity is None or not groups:
        dec = {"status": "review", "winner": None, "questions": [], "reason": "; ".join(req.warnings) or "No supplier offers found."}
    elif not eligible:
        dec = {"status": "review", "winner": None, "questions": [], "reason": "No eligible bid remains after the compliance review."}
    else:
        dec = decide(eligible, req)
    # a bid whose landed cost hinges on an open question has no point estimate
    for q in dec.get("questions", []):
        for b in bids:
            if b.supplier == q.get("to") and q.get("item") not in (None, "price", "arrival"):
                b.point = None
    # confidence of the decision and hand-off
    handoff = None
    conf = None
    if dec["status"] == "award":
        w, r = dec["winner"], dec.get("runner_up")
        fields = [w.price.confidence, w.arrival.confidence] + ([r.price.confidence] if r else [])
        fields += [l.confidence for l in w.scope]
        conf = min(fields)
        margin = dec.get("margin") or Decimal(0)
        if w.high and margin / w.high < Decimal("0.003"):
            conf *= 0.85
        if conf < handoff_threshold:
            handoff = "Award recommended, but a deciding fact was read with low confidence; a person should check the cited lines."
            dec["status"] = "review"
        elif r is None:
            handoff = "Only one priced offer was found; a single-offer award needs a person's approval."
            dec["status"] = "review"
    elif dec["status"] == "clarify":
        conf = 0.8 if dec["questions"] else 0.4
    else:
        handoff = dec.get("reason")
    seconds = time.perf_counter() - t0
    res = _result(folder, docs, req, bids, dec, conf, handoff, seconds)
    if reader == "dual" and req.items:
        from .crosscheck import DEFAULT_MODEL, build_prompt, call_gemini, reconcile
        m = model or DEFAULT_MODEL
        cas = Path(cassette) if cassette else Path(__file__).resolve().parents[1] / "recordings"
        out, meta = call_gemini(build_prompt(docs, req.items), m, cas, live=live)
        res["crosscheck"] = reconcile(res, out, docs, meta)
        res["run"].update(model=m, llm_calls=1 if meta.get("live") else 0, replayed=not meta.get("live") and out is not None,
                          tokens_in=meta.get("tokens_in"), tokens_out=meta.get("tokens_out"),
                          seconds=round(time.perf_counter() - t0, 3))
    return res


def _result(folder, docs, req, bids, dec, conf, handoff, seconds) -> dict:
    def num(v):
        if v is None:
            return None
        return int(v) if v == v.to_integral() else float(v)
    ranking = sorted([b for b in bids if b.low is not None], key=lambda b: (b.point if b.point is not None else b.low))
    w = dec.get("winner")
    out = {
        "schema": "procuracast.bid_leveling/1",
        "packet": str(folder),
        "status": dec["status"],
        "recommendation": None if w is None else {
            "supplier": w.supplier, "landed_cost": num(w.point), "currency": req.currency,
            "runner_up": dec["runner_up"].supplier if dec.get("runner_up") else None,
            "margin": num(dec.get("margin")), "confidence": round(conf, 2) if conf else None},
        "confidence": round(conf, 2) if conf is not None else None,
        "handoff": {"required": dec["status"] != "award", "reason": handoff or dec.get("reason")},
        "questions": dec.get("questions", []),
        "requirements": {
            "buyer": req.buyer, "quantity": num(req.quantity), "unit": req.unit,
            "target_day": req.target_day, "delay_cost_per_day": num(req.delay_per_day), "currency": req.currency,
            "unit_price_governs": req.unit_price_governs, "conditional_discounts_ignored": req.ignore_conditional,
            "items": [{"id": it.id, "description": it.description, "adder": num(it.adder_total), "basis": it.basis,
                       "count": num(it.count), "evidence": it.evidence.to_dict()} for it in req.items],
            "evidence": {k: v.to_dict() for k, v in req.evidence.items()} | (
                {"delay_rule": req.delay_evidence.to_dict()} if req.delay_evidence else {}),
            "warnings": req.warnings},
        "bids": [],
        "ranking": [{"supplier": b.supplier, "landed_cost": num(b.point), "low": num(b.low), "high": num(b.high)} for b in ranking],
        "documents": [{"id": d.id, "file": d.path, "kind": d.kind, "date": d.date.isoformat() if d.date else None,
                       "supplier": next((b.supplier for b in bids if d in b.docs), None), "ocr_repairs": d.ocr_repairs} for d in docs],
        "run": {"engine": ENGINE, "model": None, "llm_calls": 0, "cost_usd": 0.0, "seconds": round(seconds, 3)},
    }
    for b in bids:
        out["bids"].append({
            "supplier": b.supplier,
            "documents": [d.id for d in b.docs],
            "base_price": b.price.to_dict(),
            "partial_price": None if not b.partial else {"known": num(b.partial["known"]), "unknown_units": num(b.partial["unknown_count"]),
                                                         "previous_rate": num(b.partial.get("previous_rate"))},
            "arrival_day": b.arrival.to_dict(),
            "delay_charge": num(b.delay),
            "scope": [{"item": l.item, "description": l.description, "status": l.status, "adder": num(l.adder),
                       "charged": num(l.low) if l.low == l.high else [num(l.low), num(l.high)],
                       "confidence": round(l.confidence, 2), "evidence": [e.to_dict() for e in l.evidence]} for l in b.scope],
            "landed_cost": {"point": num(b.point), "low": num(b.low), "high": num(b.high)},
            "conditional_offers_ignored": b.conditional,
            "arithmetic_corrections": b.arithmetic,
            "flags": b.flags,
            "eligible": not getattr(b, "excluded", None)})
    return out
