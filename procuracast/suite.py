"""Run the three specialists as one product, each output feeding the next.

    documents -> compliance -> bid leveling (eligible bids only) -> delivery risk -> award brief

Shared formats (procuracast/schema.py): Evidence {doc, file, lines, quote},
findings with status + confidence + evidence, and a hand-off block on every
specialist. Suppliers are matched across specialists by the documents they
submitted, never by name alone.
"""
from __future__ import annotations

import time
from pathlib import Path

from . import compliance as comp_mod
from . import risk as risk_mod


def _files_of(leveling: dict, supplier: dict) -> set[str]:
    ids = set(supplier.get("documents") or [])
    return {d["file"] for d in leveling["documents"] if d["id"] in ids}


def review_package(folder, reader: str = "ai", live: bool = True, compliance_response: dict | None = None,
                   leveling_response: dict | None = None) -> dict:
    t0 = time.perf_counter()
    # 1. compliance
    comp = comp_mod.review(folder, live=live, response=compliance_response)
    exclude, conditions = {}, []
    if comp["status"] == "reviewed":
        for s in comp["suppliers"]:
            bad = [f for f in s["findings"] if f["status"] == "deviates"]
            if s["verdict"] == "non-compliant":
                why = "; ".join(f"{f['parameter']}: offered {f['offered']}" for f in bad[:3])
                for f in s["files"]:
                    exclude[f] = f"technical deviation ({why})"
            elif s["verdict"] == "needs clarification":
                conditions.append({"supplier": s["supplier"], "files": s["files"], "questions": s["questions"],
                                   "unverifiable": any(f["status"] == "unverifiable" for f in s["findings"])})
    # 2. bid leveling among eligible bids
    if reader == "ai":
        from .ai_reader import run_ai
        lev = run_ai(folder, live=live, response=leveling_response, exclude_files=exclude)
    else:
        from .level import run
        lev = run(folder, exclude_files=exclude)
    # an award whose winner still has open compliance points is conditional or held
    rec = lev.get("recommendation")
    status = lev["status"]
    award_conditions = []
    if rec and status == "award":
        wb = next(b for b in lev["bids"] if b["supplier"] == rec["supplier"])
        wfiles = _files_of(lev, wb)
        for c in conditions:
            if set(c["files"]) & wfiles or any(f.endswith(x) or x.endswith(f) for f in c["files"] for x in wfiles):
                if c["unverifiable"]:
                    status = "clarify"
                award_conditions += c["questions"]
    # 3. delivery risk on the leveled result
    rk = risk_mod.assess(folder, leveling=lev)
    brief = _brief(status, lev, comp, rk, award_conditions, exclude)
    return {"schema": "procuracast.package_review/1", "packet": str(folder), "status": status,
            "brief": brief, "award_conditions": award_conditions,
            "specialists": {"compliance": comp, "bid_leveling": lev, "delivery_risk": rk},
            "handoffs": [h for h in (comp.get("handoff"), lev.get("handoff")) if h and h.get("required")],
            "run": {"seconds": round(time.perf_counter() - t0, 3),
                    "llm_calls": comp["run"].get("llm_calls", 0) + lev["run"].get("llm_calls", 0),
                    "models": sorted({m for m in (comp["run"].get("model"), lev["run"].get("model")) if m})}}


def _brief(status, lev, comp, rk, conditions, exclude) -> str:
    out = []
    rec = lev.get("recommendation")
    if status == "award" and rec:
        from .report import inr
        out.append(f"Award {rec['supplier']} at {lev['requirements']['currency']} {inr(rec['landed_cost'])} landed"
                   + (f", {inr(rec['margin'])} below {rec['runner_up']}." if rec.get("runner_up") else "."))
    elif status == "clarify":
        out.append("Do not award yet: open questions decide it.")
    else:
        out.append("Needs a person: " + str((lev.get("handoff") or {}).get("reason") or ""))
    if exclude:
        out.append("Excluded on technical grounds: " + "; ".join(sorted({f"{r}" for r in exclude.values()})))
    if comp["status"] != "reviewed":
        out.append("Compliance not reviewed (AI reader unavailable); award is on commercial terms only.")
    for q in lev.get("questions", []):
        out.append(f"Ask {q['to']}: {q['question']}")
    for c in conditions:
        out.append(f"Before contract: {c}")
    if rk.get("award_note"):
        out.append("Delivery risk: " + rk["award_note"])
    return "\n".join(out)
