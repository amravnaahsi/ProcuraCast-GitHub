"""Specialist 1: specification and submittal compliance.

AI-first. The model reads the specification and every supplier document and
returns, for each requirement, what each supplier offered, with verbatim
quotes from both documents. Python then:
- verifies every quote exists in the cited file and every number appears in its quote;
- recomputes numeric compliance itself, with unit conversion (HP/kW/W,
  m3/h/LPM/l/s, mm/inch, V/kV, A/kA, kVA/MVA), tolerances and ranges, and
  overrides the model when its arithmetic disagrees;
- compares IP ratings digit by digit;
- never decides an "or approved equal" substitution: that is the engineer's
  call, so it is returned as unverifiable with both quotes;
- treats an unquoted claim as missing evidence, never as compliance.

Statuses follow Kaya's brief: complies, deviates, missing, plus unverifiable
for what needs an engineer. Each finding carries a confidence and citations
to both documents.
"""
from __future__ import annotations

import re
import time
from decimal import Decimal
from pathlib import Path

from .crosscheck import DEFAULT_MODEL, call_gemini
from .packet import Doc, classify, group_suppliers, identify, load
from .rfq import read_requirements
from .text import repair_ocr

ENGINE = "procuracast-compliance/1.0"

PROMPT = """You are a senior engineer reviewing supplier offers and submittals against a technical specification.
Each document line is prefixed with its line number. Return JSON only.

1. List every technical requirement in the specification or RFQ (ratings, capacities, limits, materials, standards,
   test requirements, makes, features). Split compound requirements into separate atomic requirements. Do NOT list
   commercial terms (price, payment, EMD, warranty, delivery) or priced scope adders.
2. For each supplier, for each requirement, report what the supplier offered and whether it complies:
   complies | deviates | missing (supplier is silent) | unverifiable (cannot be judged from the documents, e.g. an
   'approved equal' substitute). Apply revisions and clarification letters in date order.
3. Give numbers as numbers with their unit exactly as written. Quote verbatim (5-200 characters) with file and line.
   Never invent suppliers, values or quotes.

JSON shape:
{"requirements": [{"id": "R1", "parameter": str, "text": str, "operator": ">=|<=|=|range|one_of|text",
   "value": number|null, "value_max": number|null, "unit": str|null, "options": [str],
   "mandatory": true, "quote": str, "file": str, "line": int}],
 "suppliers": [{"name": str, "files": [str],
   "responses": [{"id": "R1", "status": "complies|deviates|missing|unverifiable", "offered": str,
      "offered_value": number|null, "offered_unit": str|null, "quote": str, "file": str, "line": int, "reason": str}]}]}
"""

# --------------------------------------------------------------------- units
_UNITS = {
    # power
    "w": ("power", 1), "kw": ("power", 1e3), "mw": ("power", 1e6), "hp": ("power", 745.7), "bhp": ("power", 745.7),
    # apparent power
    "va": ("apparent", 1), "kva": ("apparent", 1e3), "mva": ("apparent", 1e6),
    # flow (m3/h)
    "m3/h": ("flow", 1), "m3/hr": ("flow", 1), "cum/h": ("flow", 1), "cum/hr": ("flow", 1), "m³/h": ("flow", 1),
    "lpm": ("flow", 0.06), "l/min": ("flow", 0.06), "l/s": ("flow", 3.6), "lps": ("flow", 3.6), "gpm": ("flow", 0.2271),
    # length
    "mm": ("length", 1), "cm": ("length", 10), "m": ("length", 1000), "in": ("length", 25.4), "inch": ("length", 25.4),
    "inches": ("length", 25.4), '"': ("length", 25.4), "ft": ("length", 304.8),
    # electrical
    "v": ("voltage", 1), "kv": ("voltage", 1e3), "a": ("current", 1), "ka": ("current", 1e3),
    # other
    "%": ("percent", 1), "rpm": ("speed", 1), "dba": ("sound", 1), "db(a)": ("sound", 1), "db": ("sound", 1),
    "°c": ("temp", 1), "degc": ("temp", 1), "deg c": ("temp", 1), "c": ("temp", 1), "k": ("tempdiff", 1),
    "kg": ("mass", 1), "t": ("mass", 1000), "tonne": ("mass", 1000), "m/s": ("velocity", 1),
    "tr": ("cooling", 3.517), "kwr": ("cooling", 1), "sq.mm": ("area", 1), "mm2": ("area", 1), "sqmm": ("area", 1),
    "bar": ("pressure", 1), "kpa": ("pressure", 0.01), "psi": ("pressure", 0.0689),
}


def unit_key(u: str | None) -> tuple[str, float] | None:
    if not u:
        return None
    k = u.strip().lower().replace(" ", "").replace("deg", "°").replace("°°", "°")
    k = {"°c": "°c", "°": "°c", "m3/hour": "m3/h", "cu.m/h": "m3/h", "m^3/h": "m3/h", "kilowatt": "kw", "watts": "w"}.get(k, k)
    if k in _UNITS:
        return _UNITS[k]
    k2 = u.strip().lower()
    return _UNITS.get(k2)


def to_base(v: float, u: str | None) -> tuple[str | None, float]:
    uk = unit_key(u)
    if not uk:
        return None, v
    return uk[0], v * uk[1]


# --------------------------------------------------------------------- verification
def _sq(t: str) -> str:
    return re.sub(r"[\s|]+", "", repair_ocr(t or "")[0]).lower()


def locate(quote: str, file: str | None, docs: list[Doc]):
    q = _sq(quote)
    if len(q) < 3:
        return None
    file = (file or "").replace("\\", "/")
    cands = [d for d in docs if file and (d.path == file or d.path.endswith(file) or file.endswith(d.path))] or docs
    for d in cands:
        if q in _sq(d.raw):
            lines = d.raw.splitlines()
            for i in range(len(lines)):
                if q in _sq(" ".join(lines[i:i + 4])):
                    return {"doc": d.id, "file": d.path, "lines": [i + 1, i + 1], "quote": quote.strip()}
            return {"doc": d.id, "file": d.path, "lines": [1, 1], "quote": quote.strip()}
    return None


def number_in(quote: str, v) -> bool:
    if v is None:
        return False
    q = repair_ocr(quote)[0]
    nums = [float(x.replace(",", "")) for x in re.findall(r"\d[\d,]*(?:\.\d+)?", q)]
    return any(abs(n - float(v)) < 1e-9 * max(1, abs(float(v))) + 1e-9 for n in nums)


def ip_digits(s: str) -> tuple[int, int] | None:
    m = re.search(r"\bIP\s?(\d)(\d)\b", s or "", re.I)
    return (int(m.group(1)), int(m.group(2))) if m else None


# --------------------------------------------------------------------- judging
def judge(req: dict, resp: dict, docs: list[Doc]) -> dict:
    """Python's own status for one requirement/supplier pair."""
    status = (resp.get("status") or "missing").lower()
    notes = []
    ev = locate(resp.get("quote") or "", resp.get("file"), docs) if resp.get("quote") else None
    if status != "missing" and ev is None:
        return {"status": "missing", "notes": [f"the reader claimed '{status}' but its quote was not found in the supplier's documents; "
                                               "treated as no evidence (possible fabrication)"],
                "evidence": [], "confidence": 0.6, "python_checked": True, "fabrication": True}
    if status == "missing":
        return {"status": "missing", "notes": ["no statement found for this requirement"], "evidence": [],
                "confidence": 0.7, "python_checked": False}
    checked = False
    # 'or approved equal': a substitute is the engineer's decision
    rtext = (req.get("text") or "") + " " + (req.get("quote") or "")
    if re.search(r"or\s+(approved\s+)?(equal|equivalent)", rtext, re.I):
        named = re.findall(r"[A-Za-z][A-Za-z0-9]+", re.split(r"\bor\b", rtext, flags=re.I)[0].split(":")[-1])
        named = [w.lower() for w in named if len(w) > 3 and w.lower() not in {"make", "type", "series", "shall", "brand", "model"}]
        offered = resp.get("offered") or resp.get("quote") or ""   # the offered value only, not a restated spec column
        if named and any(w in offered.lower() for w in named):
            return {"status": "complies", "notes": ["named make offered"], "evidence": [ev], "confidence": 0.85, "python_checked": True}
        return {"status": "unverifiable", "notes": ["substitute offered for a named make 'or approved equal': needs the engineer's approval"],
                "evidence": [ev], "confidence": 0.85, "python_checked": True}
    # IP rating
    rip, oip = ip_digits(rtext), ip_digits((resp.get("offered") or "") + " " + (resp.get("quote") or ""))
    if rip and oip:
        ok = oip[0] >= rip[0] and oip[1] >= rip[1]
        return {"status": "complies" if ok else "deviates", "notes": [f"IP{oip[0]}{oip[1]} offered vs IP{rip[0]}{rip[1]} required"],
                "evidence": [ev], "confidence": 0.95, "python_checked": True}
    op = (req.get("operator") or "").lower()
    rv, ov = req.get("value"), resp.get("offered_value")
    if op in (">=", "<=", "=", "range") and rv is not None and ov is not None:
        if not number_in(resp.get("quote") or "", ov):
            notes.append("offered number not found in its quote")
        else:
            d1, a = to_base(float(rv), req.get("unit"))
            d2, b = to_base(float(ov), resp.get("offered_unit") or req.get("unit"))
            if d1 and d2 and d1 == d2 or (d1 is None and d2 is None):
                checked = True
                tol = 0.01 * abs(a)
                if op == ">=":
                    ok = b >= a - 1e-9
                elif op == "<=":
                    ok = b <= a + 1e-9
                elif op == "range":
                    hi = float(req.get("value_max")) if req.get("value_max") is not None else a
                    _, hi = to_base(hi, req.get("unit"))
                    ok = a - 1e-9 <= b <= hi + 1e-9
                else:
                    ok = abs(b - a) <= tol
                mine = "complies" if ok else "deviates"
                if mine != status:
                    notes.append(f"model said {status}; recomputed {mine} ({ov} {resp.get('offered_unit') or ''} vs {op} {rv} {req.get('unit') or ''})")
                status = mine
            else:
                notes.append(f"units not comparable ({req.get('unit')} vs {resp.get('offered_unit')})")
                status = "unverifiable"
    conf = 0.95 if checked else 0.85
    if any("model said" in n for n in notes):
        conf = 0.8
    return {"status": status, "notes": notes, "evidence": [ev], "confidence": conf, "python_checked": checked}


def review(folder: str | Path, model: str | None = None, cassette=None, live: bool = True, response: dict | None = None) -> dict:
    t0 = time.perf_counter()
    docs = load(folder)
    classify(docs)
    req0 = read_requirements(docs)
    identify(docs, req0.buyer_tokens, req0.refs)
    m = model or DEFAULT_MODEL
    if response is not None:
        out, meta = response, {"model": m, "live": False}
    else:
        cas = Path(cassette) if cassette else Path(__file__).resolve().parents[1] / "recordings"
        prompt = PROMPT + "".join(f"\n===== FILE: {d.path} =====\n" + "\n".join(f"{i:>3}| {l}" for i, l in enumerate(d.raw.splitlines(), 1))
                                  for d in docs if d.kind not in ("history", "schedule"))
        out, meta = call_gemini(prompt, m, cas, live=live, timeout=180)
    if not out or "requirements" not in out:
        return {"schema": "procuracast.compliance/1", "packet": str(folder), "status": "unavailable",
                "handoff": {"required": True, "reason": f"Compliance needs the AI reader ({meta.get('error') or 'no output'}); "
                            "no rules-only fallback is offered because a guessed compliance verdict is worse than none."},
                "requirements": [], "suppliers": [], "run": {"engine": ENGINE, "model": m, "llm_calls": 0, "ai_failed": True}}
    reqs = []
    for r in out.get("requirements", []):
        ev = locate(r.get("quote") or r.get("text") or "", r.get("file"), docs)
        ok = ev is not None and (r.get("value") is None or number_in(r.get("quote") or "", r.get("value")))
        reqs.append({**{k: r.get(k) for k in ("id", "parameter", "text", "operator", "value", "value_max", "unit", "options", "mandatory")},
                     "evidence": [ev] if ev else [], "verified": ok})
    rmap = {r["id"]: r for r in reqs}
    sups = []
    for s in out.get("suppliers", []):
        lines = []
        got = {x.get("id"): x for x in s.get("responses", [])}
        for r in reqs:
            resp = got.get(r["id"], {"status": "missing"})
            j = judge(r, resp, docs)
            if not r["verified"]:
                j["notes"].append("requirement quote/value not verified in the specification")
                j["confidence"] = min(j["confidence"], 0.6)
            lines.append({"requirement": r["id"], "parameter": r.get("parameter"), "required": r.get("text"),
                          "offered": resp.get("offered"), "status": j["status"], "confidence": round(j["confidence"], 2),
                          "python_checked": j["python_checked"], "notes": j["notes"],
                          "spec_evidence": r["evidence"], "supplier_evidence": j["evidence"]})
        mand = [l for l in lines if rmap[l["requirement"]].get("mandatory", True) is not False]
        if any(l["status"] == "deviates" for l in mand):
            verdict = "non-compliant"
        elif any(l["status"] in ("missing", "unverifiable") for l in mand):
            verdict = "needs clarification"
        else:
            verdict = "compliant"
        order = {"deviates": 0, "unverifiable": 1, "missing": 2, "complies": 3}
        lines.sort(key=lambda l: order.get(l["status"], 9))
        files = [f.replace("\\", "/") for f in s.get("files") or []]
        sups.append({"supplier": s.get("name"), "files": files, "verdict": verdict,
                     "counts": {k: sum(1 for l in lines if l["status"] == k) for k in order},
                     "questions": [f"Clause {l['requirement']} ({l.get('parameter')}): "
                                   + ("please confirm what you offer." if l["status"] == "missing" else
                                      "the offered substitute needs the engineer's approval; submit data for equivalence." if l["status"] == "unverifiable"
                                      else f"offered '{l['offered']}' does not meet '{l['required']}'. Confirm or revise.")
                                   for l in lines if l["status"] != "complies"],
                     "findings": lines})
    return {"schema": "procuracast.compliance/1", "packet": str(folder), "status": "reviewed",
            "basis": "Model extraction with verbatim quotes; every quote and number verified in the source; numeric checks recomputed in Python.",
            "requirements": reqs, "suppliers": sups,
            "handoff": {"required": any(s["verdict"] != "compliant" for s in sups),
                        "reason": "Deviations, missing data or substitutes need an engineer's decision." if any(s["verdict"] != "compliant" for s in sups) else None},
            "run": {"engine": ENGINE, "model": m, "llm_calls": 1 if meta.get("live") else 0, "replayed": not meta.get("live"),
                    "tokens_in": meta.get("tokens_in"), "tokens_out": meta.get("tokens_out"), "seconds": round(time.perf_counter() - t0, 3)}}
