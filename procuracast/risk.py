"""Specialist 3: schedule and delivery risk, with lead-time prediction.

Method (reference-class forecasting)
- Reference class: past orders in history.csv whose configuration best matches
  the RFQ (token overlap), preferring rows for the same supplier when a
  supplier column exists.
- Slip = actual arrival - promised arrival, in days. Orders still open
  (completed = false) are right-censored: their slip is at least the observed
  value. The slip distribution is estimated with the Kaplan-Meier product-limit
  estimator, which uses censored rows correctly instead of dropping them.
- Each supplier's arrival = its promised day + slip. From that: P50/P80/P90
  arrival, probability of missing the site target, expected late days and
  expected delay cost at the RFQ's daily rate.
- Schedule: the delivery-gated activity starts at max(arrival, predecessors'
  finish); the finish of the last activity is propagated through the
  dependency network, so the report shows project-finish impact and float.

This is advice for the project manager. The RFQ's contractual evaluation uses
promised days only; this specialist never changes the award.
"""
from __future__ import annotations

import csv
import io
import math
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .packet import Doc, classify, load
from .scope import norm_tokens

ENGINE = "procuracast-risk/1.0"


@dataclass
class Obs:
    slip: float
    censored: bool
    row: int
    raw: str
    config: str
    supplier: str | None
    weight: float


def _rows(doc: Doc) -> list[dict]:
    return [{(k or "").strip().lower(): (v or "").strip() for k, v in r.items()} for r in csv.DictReader(io.StringIO(doc.text))]


def _num(v) -> float | None:
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


def history(docs: list[Doc], rfq_text: str, supplier: str | None = None) -> tuple[list[Obs], dict]:
    """Comparable past orders. Weight = configuration similarity to the RFQ."""
    want = set(norm_tokens(rfq_text))
    out: list[Obs] = []
    src = None
    for d in docs:
        if d.kind != "history":
            continue
        src = d
        lines = d.raw.splitlines()
        for i, r in enumerate(_rows(d), start=2):
            p = _num(r.get("promised_days") or r.get("promised") or r.get("promised_day"))
            a = _num(r.get("actual_days") or r.get("actual") or r.get("actual_day"))
            if p is None or a is None:
                continue
            done = (r.get("completed") or r.get("delivered") or "true").lower() in ("true", "yes", "1", "y", "delivered", "complete")
            cfg = r.get("configuration") or r.get("item") or r.get("equipment") or ""
            ctoks = set(norm_tokens(re.sub(r"[-_/]", " ", cfg)))
            sim = len(ctoks & want) / max(1, len(ctoks)) if ctoks else 0.5
            sup = r.get("supplier") or r.get("vendor") or None
            out.append(Obs(a - p, not done, i, lines[i - 1] if i - 1 < len(lines) else "", cfg, sup, sim))
    meta = {"file": src.path if src else None, "rows": len(out)}
    if not out:
        return [], meta
    # reference class: rows within 0.2 of the best similarity (the closest configuration family)
    best = max(o.weight for o in out)
    ref = [o for o in out if o.weight >= best - 0.2]
    if supplier:
        own = [o for o in ref if o.supplier and set(norm_tokens(o.supplier)) & set(norm_tokens(supplier))]
        if len(own) >= 3:
            ref = own
            meta["supplier_specific"] = True
    meta["reference_class"] = sorted({o.config for o in ref})
    meta["excluded_configs"] = sorted({o.config for o in out} - set(meta["reference_class"]))
    return ref, meta


def kaplan_meier(obs: list[Obs]) -> list[tuple[float, float]]:
    """Survival S(t) = P(slip > t) as a step function [(t, S after t)]."""
    pts = sorted(obs, key=lambda o: (o.slip, o.censored))
    n = len(pts)
    s = 1.0
    curve = []
    i = 0
    while i < n:
        t = pts[i].slip
        at_risk = n - i
        events = sum(1 for o in pts[i:] if o.slip == t and not o.censored)
        ties = sum(1 for o in pts[i:] if o.slip == t)
        if events:
            s *= (1 - events / at_risk)
            curve.append((t, s))
        i += ties
    return curve


def survival(curve, t: float) -> float:
    s = 1.0
    for x, v in curve:
        if x <= t:
            s = v
        else:
            break
    return s


def quantile(curve, obs: list[Obs], q: float) -> float | None:
    """Smallest slip t with P(slip <= t) >= q. None when censoring leaves the
    upper tail unknown (the honest answer is 'at least the largest open slip')."""
    for x, v in curve:
        if 1 - v >= q - 1e-9:
            return x
    return None


def _jeffreys(k: float, n: int) -> tuple[float, float]:
    """90% Jeffreys interval for a proportion (k successes of n), by bisection on the Beta CDF."""
    a, b = k + 0.5, n - k + 0.5

    def cdf(x, steps=2000):
        h = x / steps
        tot = 0.0
        for i in range(steps):
            t = (i + 0.5) * h
            tot += t ** (a - 1) * (1 - t) ** (b - 1)
        return tot * h

    norm = cdf(1.0 - 1e-9)

    def inv(q):
        lo, hi = 0.0, 1.0
        for _ in range(40):
            mid = (lo + hi) / 2
            if cdf(mid) / norm < q:
                lo = mid
            else:
                hi = mid
        return (lo + hi) / 2
    return inv(0.05), inv(0.95)


def schedule(docs: list[Doc]) -> dict | None:
    for d in docs:
        if d.kind != "schedule":
            continue
        rows = _rows(d)
        acts = []
        for i, r in enumerate(rows, start=2):
            name = r.get("activity") or r.get("task") or f"row {i}"
            preds = [p.strip() for p in re.split(r"[;|]", r.get("predecessors") or "") if p.strip()]
            acts.append({"name": name, "days": _num(r.get("days") or r.get("duration")) or 0, "preds": preds,
                         "gated": (r.get("needs_delivery") or "").lower() in ("true", "yes", "1", "y"), "row": i})
        return {"file": d.path, "activities": acts}
    return None


def project_finish(sch: dict, arrival: float) -> tuple[float, float]:
    """(finish of last activity, earliest start of the gated activity from its predecessors)."""
    by = {a["name"]: a for a in sch["activities"]}
    finish: dict[str, float] = {}
    gated_es = 0.0

    def ef(name, stack=()):
        nonlocal gated_es
        if name in finish:
            return finish[name]
        if name in stack or name not in by:
            return 0.0
        a = by[name]
        es = max((ef(p, stack + (name,)) for p in a["preds"]), default=0.0)
        if a["gated"]:
            gated_es = es
            es = max(es, arrival)
        finish[name] = es + a["days"]
        return finish[name]

    for a in sch["activities"]:
        ef(a["name"])
    return max(finish.values(), default=0.0), gated_es


def _actions(p_late, exp_late, margin, slip50, n, censored, float_days) -> list[str]:
    acts = []
    if p_late >= 0.5:
        acts.append("Treat the promised day as optimistic: comparable orders arrived later than promised more often than not. "
                    "Ask for a manufacturing schedule with dispatch milestones and weekly progress reports.")
        acts.append("Make the delay charge contractual (liquidated damages at the RFQ's daily rate) so the risk sits with the supplier.")
    if slip50 is not None and margin < slip50:
        acts.append(f"The promise leaves {margin:.0f} days of margin against a typical slip of {slip50:.0f} days: "
                    "ask for an earlier commitment or protect the site sequence with buffer.")
    if censored:
        acts.append(f"{censored} comparable order(s) in the history are still open; ask for their status before relying on this forecast.")
    if n < 5:
        acts.append(f"Only {n} comparable past orders: treat the range as indicative and seek supplier-specific delivery records.")
    if float_days is not None and float_days > 0:
        acts.append(f"Predecessor work finishes {float_days:.0f} days before the target, so the site can absorb that much slip without moving later work.")
    if p_late < 0.2:
        acts.append("Low delivery risk on the evidence available; routine expediting is sufficient.")
    return acts


def assess(folder: str | Path, leveling: dict | None = None) -> dict:
    """Delivery risk for each supplier in a package. `leveling` is the bid-leveling
    result (shared format); without it, leveling is run first."""
    docs = load(folder)
    classify(docs)
    if leveling is None:
        from .level import run
        leveling = run(folder)
    req = leveling["requirements"]
    rfq = next((d for d in docs if d.kind == "rfq"), None)
    rfq_text = rfq.text if rfq else ""
    target = req.get("target_day")
    rate = req.get("delay_cost_per_day") or 0
    sch = schedule(docs)
    results = []
    for b in leveling["bids"]:
        promised = b["arrival_day"]["value"]
        obs, meta = history(docs, rfq_text, b["supplier"])
        row = {"supplier": b["supplier"], "promised_day": promised, "target_day": target,
               "reference_class": meta, "sample_size": len(obs), "open_orders": sum(o.censored for o in obs)}
        if promised is None or not obs or target is None:
            row.update(status="insufficient data", confidence=0.0,
                       handoff="Promised day, delivery history or target day is missing.")
            results.append(row)
            continue
        curve = kaplan_meier(obs)
        slips = {q: quantile(curve, obs, q) for q in (0.5, 0.8, 0.9)}
        margin = target - promised
        p_km = survival(curve, margin)
        n_ = len(obs)
        # small samples: shrink toward 50% (Jeffreys prior) and give a 90% interval for the miss probability
        k = p_km * n_
        p_late = (k + 0.5) / (n_ + 1)
        lo_i, hi_i = _jeffreys(k, n_)
        # expected late days: integrate survival above the margin; tail beyond data uses the largest slip seen
        tmax = max(o.slip for o in obs)
        grid = range(int(math.floor(margin)), int(math.ceil(tmax)) + 1)
        exp_late = sum(survival(curve, t) for t in grid if t >= margin)
        tail_unknown = survival(curve, tmax) > 0
        float_days = None
        finish = {}
        if sch:
            _, es = project_finish(sch, 0)
            float_days = target - es if es else None
            for q, s in slips.items():
                if s is not None:
                    finish[f"P{int(q * 100)}"] = project_finish(sch, promised + s)[0]
        n = len(obs)
        conf = round(min(0.9, 0.35 + 0.1 * n) * (0.8 if tail_unknown else 1.0), 2)
        level = "high" if p_late >= 0.5 else "medium" if p_late >= 0.2 else "low"
        row.update(
            status="assessed",
            arrival_forecast={f"P{int(q * 100)}": (f">= {promised + tmax:g}" if s is None else promised + s) for q, s in slips.items()},
            slip_days={f"P{int(q * 100)}": s for q, s in slips.items()},
            p_miss_target=round(p_late, 2),
            p_miss_interval_90=[round(lo_i, 2), round(hi_i, 2)],
            expected_late_days=round(exp_late, 1),
            expected_delay_cost=round(exp_late * float(rate)),
            tail_unknown=tail_unknown,
            project_finish_day=finish or None,
            risk_level=level,
            drivers=[f"{n} comparable past orders ({', '.join(meta['reference_class'])})",
                     f"median slip {slips[0.5]} days" if slips[0.5] is not None else "median slip unknown (open orders)",
                     f"promise leaves {margin} days to the day-{target} target"]
                    + ([f"{row['open_orders']} order(s) still open (right-censored)"] if row["open_orders"] else []),
            actions=_actions(p_late, exp_late, margin, slips[0.5], n, row["open_orders"], float_days),
            evidence=[{"file": meta["file"], "lines": [o.row, o.row], "quote": o.raw} for o in obs],
            confidence=conf,
            handoff=None if n >= 3 else "Fewer than three comparable orders; a person should judge the delivery risk.")
        results.append(row)
    ranked = sorted([r for r in results if r.get("status") == "assessed"], key=lambda r: (-r["p_miss_target"], -r["expected_late_days"]))
    awarded = (leveling.get("recommendation") or {}).get("supplier")
    note = None
    if awarded:
        aw = next((r for r in results if r["supplier"] == awarded), None)
        safer = [r for r in ranked if r["supplier"] != awarded and aw and aw.get("status") == "assessed"
                 and r["p_miss_target"] + 0.25 < aw["p_miss_target"]]
        if aw and aw.get("status") == "assessed" and aw["risk_level"] == "high":
            note = (f"The contractual award goes to {awarded}, but comparable history gives it a {aw['p_miss_target']:.0%} chance of "
                    f"missing day {target}. Protect the date with the actions listed.")
            if safer:
                note += f" {safer[-1]['supplier']} carries noticeably lower delivery risk; weigh this outside the price evaluation."
    return {
        "schema": "procuracast.delivery_risk/1",
        "packet": str(folder),
        "advisory_only": True,
        "basis": "Reference-class forecast from history.csv (Kaplan-Meier on slip = actual - promised, open orders right-censored). "
                 "The RFQ's contractual evaluation uses promised days; this assessment does not change the award.",
        "suppliers": results,
        "ranking": [{"supplier": r["supplier"], "p_miss_target": r["p_miss_target"], "risk_level": r["risk_level"]} for r in ranked],
        "award_note": note,
        "schedule": None if not sch else {"file": sch["file"], "gated_activity": next((a["name"] for a in sch["activities"] if a["gated"]), None)},
        "run": {"engine": ENGINE, "model": None, "llm_calls": 0, "cost_usd": 0.0},
    }
