"""Buyer-facing Markdown report from the structured result."""
from __future__ import annotations


def inr(v) -> str:
    if v is None:
        return "—"
    neg = v < 0
    v = abs(v)
    s = f"{int(round(v))}"
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts) + "," + tail
    return ("-" if neg else "") + s


def _cite(evs) -> str:
    if not evs:
        return ""
    e = evs[0]
    a, b = e["lines"]
    loc = f"line {a}" if a == b else f"lines {a}-{b}"
    return f"{e['file']}, {loc}"


def render(res: dict) -> str:
    req = res["requirements"]
    out = []
    st = res["status"]
    rec = res["recommendation"]
    out.append("# Bid leveling")
    if st == "award" and rec:
        out.append(f"**Recommend {rec['supplier']}** at a landed cost of **{req['currency']} {inr(rec['landed_cost'])}**"
                   + (f", {inr(rec['margin'])} below {rec['runner_up']} in every case." if rec.get("runner_up") else ".")
                   + f" Confidence {rec['confidence']:.2f}.")
    elif st == "clarify":
        out.append("**Do not award yet.** The winner depends on the answer to the question below.")
    else:
        out.append(f"**Needs a person.** {res['handoff']['reason'] or ''}")
    if res["questions"]:
        out.append("\n## Ask before awarding")
        for q in res["questions"]:
            out.append(f"- **To {q['to']}:** {q['question']}  \n  {q.get('why', '')}")
    out.append("\n## Leveled comparison")
    out.append(f"Quantity {inr(req['quantity'])} {req['unit'] or ''} · target arrival day {req['target_day']} · "
               f"delay cost {req['currency']} {inr(req['delay_cost_per_day'])}/day\n")
    items = req["items"]
    head = "| Supplier | Base price | " + " | ".join(f"({i['id']})" for i in items) + " | Delay | Landed cost |"
    out.append(head)
    out.append("|" + "---|" * (len(items) + 4))
    order = {r["supplier"]: k for k, r in enumerate(res["ranking"])}
    for b in sorted(res["bids"], key=lambda b: order.get(b["supplier"], 99)):
        cells = []
        for s in b["scope"]:
            c = s["charged"]
            if s["status"] == "included":
                cells.append("incl.")
            elif isinstance(c, list):
                cells.append(f"? 0–{inr(c[1])}")
            else:
                cells.append(f"+{inr(c)}")
        lc = b["landed_cost"]
        landed = inr(lc["point"]) if lc["point"] is not None else (
            f"{inr(lc['low'])}–{inr(lc['high'])}" if lc["high"] is not None else f"≥ {inr(lc['low'])}" if lc["low"] is not None else "unpriced")
        base = inr(b["base_price"]["value"]) if b["base_price"]["value"] is not None else (
            f"{inr(b['partial_price']['known'])} + ?" if b["partial_price"] else "—")
        out.append(f"| {b['supplier']} | {base} | " + " | ".join(cells) + f" | {inr(b['delay_charge'])} | **{landed}** |")
    out.append("\nRequired items: " + "; ".join(f"({i['id']}) {i['description']} — {inr(i['adder'])} if missing" for i in items))
    out.append("\n## Evidence by supplier")
    for b in res["bids"]:
        out.append(f"\n### {b['supplier']}")
        bp = b["base_price"]
        out.append(f"- Price {inr(bp['value'])} ({bp['note']}), confidence {bp['confidence']} — {_cite(bp['evidence'])}")
        ad = b["arrival_day"]
        out.append(f"- Arrival day {ad['value']}, confidence {ad['confidence']} — {_cite(ad['evidence'])}")
        for s in b["scope"]:
            q = s["evidence"][0]["quote"] if s["evidence"] else "not mentioned"
            out.append(f"- ({s['item']}) {s['status']}, confidence {s['confidence']} — {_cite(s['evidence']) or 'no statement'}: “{q[:160]}”")
        for c in b["conditional_offers_ignored"]:
            out.append(f"- Conditional offer ignored: “{c['text'][:150]}”")
        for a in b["arithmetic_corrections"]:
            out.append(f"- Arithmetic: {a}")
        for fl in b["flags"]:
            out.append(f"- Note: {fl}")
    run = res["run"]
    out.append(f"\n---\nEngine {run['engine']}" + (f" + {run['model']}" if run.get("model") else "")
               + f" · {run['llm_calls']} model calls · ${run['cost_usd']:.4f} · {run['seconds']} s")
    return "\n".join(out)
