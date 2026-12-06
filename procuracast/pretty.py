"""Readable reports for the compliance, delivery-risk and suite outputs.

The JSON stays the contract for other agents; these renderers only format it
for a person. Nothing here computes or decides anything.
"""
from .report import inr, render

ICON = {"complies": "OK  ", "deviates": "FAIL", "missing": "MISS", "unverifiable": "ASK "}


def _ev(evs):
    if not evs:
        return ""
    e = evs[0]
    return f'{e["file"]}, line {e["lines"][0]}: "{e["quote"]}"'


def compliance_text(res: dict) -> str:
    out = ["# Spec & submittal compliance", ""]
    if res.get("status") != "reviewed":
        out.append(f"Status: {res.get('status')}. {res.get('reason', '')}")
        return "\n".join(out)
    out.append("## Requirements read from the specification")
    for r in res.get("requirements", []):
        out.append(f"- {r['id']} {r['text']}  ({_ev(r.get('evidence'))})")
    for s in res.get("suppliers", []):
        c = s.get("counts", {})
        out += ["", f"## {s['supplier']}: {s['verdict'].upper()}",
                f"{c.get('complies', 0)} comply · {c.get('deviates', 0)} deviate · {c.get('missing', 0)} missing · "
                f"{c.get('unverifiable', 0)} need an engineer"]
        for f in s.get("findings", []):
            out.append(f"- [{ICON.get(f['status'], f['status'])}] {f['parameter']}: offered {f.get('offered') or 'nothing'} "
                       f"vs required \"{f['required']}\" (confidence {f.get('confidence')})")
            if f.get("supplier_evidence"):
                out.append(f"    source: {_ev(f['supplier_evidence'])}")
            for n in f.get("notes") or []:
                out.append(f"    note: {n}")
        for q in s.get("questions") or []:
            out.append(f"  ? {q}")
    h = res.get("handoff") or {}
    if h.get("required"):
        out += ["", f"Hand-off to a person: {h.get('reason')}"]
    return "\n".join(out)


def risk_text(res: dict, only: str | None = None) -> str:
    out = ["# Schedule & delivery risk (advisory)", ""]
    for s in res.get("suppliers", []):
        if only and s["supplier"].lower() != only.lower():
            continue
        if s.get("status") != "assessed":
            out += [f"## {s['supplier']}: not assessed ({s.get('status')})", ""]
            continue
        lo, hi = s["p_miss_interval_90"]
        a = s["arrival_forecast"]
        out += [f"## {s['supplier']}: {s['risk_level'].upper()} risk",
                f"Promised day {s['promised_day']}, site needs day {s['target_day']}.",
                f"Chance of missing day {s['target_day']}: {s['p_miss_target']:.0%} (90% range {lo:.0%}-{hi:.0%}, "
                f"from {s['sample_size']} past orders, {s['open_orders']} still open)",
                f"Arrival range: P50 day {a['P50']:.0f}, P80 day {a['P80']:.0f}. "
                f"Expected delay cost INR {inr(s['expected_delay_cost'])}. Confidence {s['confidence']}.",
                "Why: " + "; ".join(s.get("drivers") or []),
                "What to do:"]
        out += [f"  - {x}" for x in s.get("actions") or []]
        out.append("")
    if res.get("award_note"):
        out.append(res["award_note"])
    return "\n".join(out)


def suite_text(res: dict) -> str:
    sp = res.get("specialists", {})
    out = ["#" * 60, "STEP 1 OF 3", "#" * 60, compliance_text(sp.get("compliance") or {}), "",
           "#" * 60, "STEP 2 OF 3 (only compliant suppliers go forward)", "#" * 60]
    lev = sp.get("bid_leveling")
    out.append(render(lev) if lev else "Bid leveling did not run.")
    rec = (lev or {}).get("recommendation") or {}
    winner = rec.get("supplier") if isinstance(rec, dict) else None
    out += ["", "#" * 60, "STEP 3 OF 3", "#" * 60, risk_text(sp.get("delivery_risk") or {}, only=winner), "",
            "=" * 60, "BRIEF FOR THE BUYER", "=" * 60, res.get("brief") or ""]
    for h in res.get("handoffs") or []:
        if h.get("required"):
            out.append(f"Hand-off to a person: {h.get('reason')}")
    return "\n".join(out)
