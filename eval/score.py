"""Score the leveler against answer keys. Gold supplier IDs are matched to
predicted names only after prediction, by shared name tokens."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from procuracast.level import run  # noqa: E402


def toks(s: str) -> set[str]:
    stop = {"india", "ltd", "limited", "pvt", "private", "the", "co", "and", "of", "systems", "solutions", "industries", "industrial"}
    return {t for t in re.findall(r"[a-z0-9]+", s.lower().replace("_", " ")) if len(t) > 2 and t not in stop}


def sim(a: str, b: str) -> float:
    ta, tb = toks(a), toks(b)
    s = 0.0
    for x in ta:
        for y in tb:
            if x == y or (len(x) >= 4 and len(y) >= 4 and (x.startswith(y) or y.startswith(x))):
                s += 1
    ca, cb = "".join(sorted(ta)), "".join(re.findall(r"[a-z0-9]+", b.lower()))
    if s == 0:
        for x in ta:
            if len(x) >= 4 and x in cb:
                s += 0.8
    return s


def align(gold_names, pred_names):
    pairs = sorted(((sim(g, p), g, p) for g in gold_names for p in pred_names), reverse=True)
    m, used = {}, set()
    for s, g, p in pairs:
        if s <= 0 or g in m or p in used:
            continue
        m[g] = p
        used.add(p)
    return m


def score_packet(folder: Path) -> dict:
    gold = json.loads((folder / "gold.json").read_text())
    import os
    if os.environ.get("PROCURACAST_READER", "rules") == "ai":
        from procuracast.ai_reader import run_ai
        res = run_ai(folder, live=os.environ.get("PROCURACAST_OFFLINE") != "1")
    else:
        res = run(folder)
    preds = {b["supplier"]: b for b in res["bids"]}
    m = align(list(gold["landed"]), list(preds))
    rows = []
    for g, val in gold["landed"].items():
        p = m.get(g)
        got = preds[p]["landed_cost"]["point"] if p else None
        ok = (val is not None and got == val) or (val is None and got is None and p is not None)
        rng = gold.get("landed_range", {}).get(g)
        if ok and val is None and rng and p:
            lc = preds[p]["landed_cost"]
            ok = lc["low"] == rng[0] and (rng[1] is None or lc["high"] == rng[1])
            got = [lc["low"], lc["high"]]
            val = rng
        rows.append({"gold": g, "pred": p, "expected": val, "got": got, "ok": ok})
    exp_status = gold["status"]
    got_status = res["status"]
    win_pred = res["recommendation"]["supplier"] if res["recommendation"] else None
    win_ok = (exp_status == "award" and got_status == "award" and m.get(gold["winner"]) == win_pred) or \
             (exp_status == "clarify" and got_status in ("clarify",))
    decisive_ok = None
    if exp_status == "clarify" and "decisive" in gold:
        want = gold["decisive"]
        decisive_ok = any(sim(want["supplier"], q.get("to", "")) > 0 and want["item"].lower() in (q["question"] + " " + q.get("why", "")).lower()
                          for q in res["questions"])
    ai_failed = bool(res["run"].get("ai_failed"))
    if ai_failed:
        win_ok = False
    return {"ai_failed": ai_failed, "packet": folder.name, "expected": exp_status if exp_status == "clarify" else gold["winner"],
            "status": got_status, "predicted": win_pred, "decision_ok": win_ok, "questions": len(res["questions"]),
            "decisive_ok": decisive_ok, "bids_ok": sum(r["ok"] for r in rows), "bids": len(rows),
            "unmatched": [g for g in gold["landed"] if g not in m], "rows": rows, "confidence": res["confidence"],
            "seconds": res["run"]["seconds"]}


def main(argv):
    root = Path(argv[1]) if len(argv) > 1 else Path(__file__).parent / "dev"
    verbose = "-v" in argv
    packets = sorted(p for p in root.iterdir() if (p / "gold.json").exists())
    tot = {"decisions": 0, "bids_ok": 0, "bids": 0, "n": 0}
    out = []
    for p in packets:
        r = score_packet(p)
        out.append(r)
        tot["n"] += 1
        tot["decisions"] += r["decision_ok"]
        tot["bids_ok"] += r["bids_ok"]
        tot["bids"] += r["bids"]
        mark = "AI-FAIL " if r.get("ai_failed") else ("OK " if r["decision_ok"] else "XX ")
        print(f"{mark}{r['packet']:4} expected={str(r['expected'])[:28]:28} got={r['status']:7} {str(r['predicted'])[:30]:30} "
              f"bids {r['bids_ok']}/{r['bids']} q={r['questions']} conf={r['confidence']} {r['unmatched'] or ''}"
              + (f" decisive={'yes' if r['decisive_ok'] else 'NO'}" if r['decisive_ok'] is not None else ""))
        if verbose:
            for row in r["rows"]:
                if not row["ok"]:
                    print(f"      {row['gold']:28} -> {str(row['pred'])[:34]:34} expected {row['expected']} got {row['got']}")
    print(f"\nDecisions {tot['decisions']}/{tot['n']} | landed costs {tot['bids_ok']}/{tot['bids']}")
    return out


if __name__ == "__main__":
    main(sys.argv)
