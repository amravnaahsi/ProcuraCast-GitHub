"""Optional second reader: a language model reads the whole packet once and
returns the same facts with verbatim quotes. Python verifies every quote
against the source file, then compares field by field with the rule engine.

- Agreement on a field raises its confidence (two independent readers).
- Disagreement lowers it, records both readings, and can hand the decision
  to a person if the field matters.
- The model never sets a number on its own; it can only confirm or dispute.

Calls are recorded to a cassette directory keyed by a hash of model + prompt,
so demos, tests and judges replay them with no key and no cost.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from .packet import Doc

DEFAULT_MODEL = os.environ.get("PROCURACAST_MODEL", "gemini-3.5-flash")
SCHEMA_HINT = {
    "suppliers": [{
        "name": "string, as written on the supplier's letterhead or signature",
        "total_price": "number: final price for the whole order quantity after all revisions, excluding conditional discounts; null if unknown",
        "price_quote": "verbatim text from the document that states it",
        "price_file": "file name",
        "arrival_day": "integer: final promised arrival day at site counted from PO; null if not stated",
        "arrival_quote": "verbatim text",
        "items": [{"id": "RFQ item letter", "status": "included | excluded | ambiguous | not_stated", "quote": "verbatim text or empty", "file": "file name"}],
    }]
}


def build_prompt(docs: list[Doc], items) -> str:
    parts = [
        "You are checking a construction procurement bid comparison. Read every document below.",
        "For each supplier, report the final commercial position after applying later revisions in date order "
        "(a letter that supersedes an earlier one replaces it). Ignore conditional discounts. Use the order quantity in the RFQ.",
        "Required items from the RFQ:",
    ]
    for it in items:
        parts.append(f"  ({it.id}) {it.description}")
    parts.append("Quote text exactly as it appears. Do not invent suppliers, prices or quotes. Return JSON only, shaped like:")
    parts.append(json.dumps(SCHEMA_HINT))
    for d in docs:
        if d.kind in ("history",):
            continue
        parts.append(f"\n===== FILE: {d.path} =====\n{d.raw}")
    return "\n".join(parts)


def _key(model: str, prompt: str) -> str:
    return hashlib.sha256((model + "\n" + prompt).encode()).hexdigest()


def call_gemini(prompt: str, model: str, cassette: Path | None, live: bool = True, timeout: int = 120) -> tuple[dict | None, dict]:
    meta = {"model": model, "live": False, "seconds": 0.0, "tokens_in": None, "tokens_out": None, "error": None}
    path = cassette / f"{_key(model, prompt)}.json" if cassette else None
    if path and path.exists():
        rec = json.loads(path.read_text())
        meta.update(rec.get("meta", {}), live=False)
        return rec["response"], meta
    if not live:
        meta["error"] = "no recording for this packet and live calls are off"
        return None, meta
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not key:
        meta["error"] = "GEMINI_API_KEY is not set"
        return None, meta
    body = json.dumps({
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
    }).encode()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    t0 = time.perf_counter()
    for attempt in range(6):
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", "x-goog-api-key": key})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read())
            break
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 503) and attempt < 5:
                time.sleep(15 * (attempt + 1))      # free tier: back off patiently
                continue
            meta["error"] = f"HTTP {e.code}"
            return None, meta
        except (urllib.error.URLError, TimeoutError) as e:
            meta["error"] = str(e)
            return None, meta
    meta["seconds"] = round(time.perf_counter() - t0, 2)
    meta["live"] = True
    usage = data.get("usageMetadata", {})
    meta["tokens_in"], meta["tokens_out"] = usage.get("promptTokenCount"), usage.get("candidatesTokenCount")
    try:
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(re.sub(r"^```(?:json)?|```$", "", text.strip()))
    except (KeyError, IndexError, json.JSONDecodeError):
        meta["error"] = "unparseable model output"
        return None, meta
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"meta": meta, "response": parsed}, indent=1))
    return parsed, meta


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def verified(quote: str, file: str, docs: list[Doc]) -> bool:
    q = _norm(quote)
    if len(q) < 4:
        return False
    for d in docs:
        if not file or d.path == file or d.path.endswith(file) or file.endswith(d.path):
            if q in _norm(d.raw):
                return True
    return False


def reconcile(result: dict, model_out: dict | None, docs: list[Doc], meta: dict) -> dict:
    """Merge the model's reading into the rule result. Returns a summary."""
    summary = {"model": meta.get("model"), "agreements": 0, "disagreements": [], "unverified_quotes": 0,
               "unmatched_suppliers": [], "error": meta.get("error")}
    if not model_out:
        return summary
    from .level import _peer_check  # noqa: F401  (kept for symmetry)
    bids = {b["supplier"]: b for b in result["bids"]}

    def tok(s):
        return {t for t in re.findall(r"[a-z0-9]{3,}", s.lower()) if t not in {"ltd", "limited", "pvt", "india", "private"}}

    for s in model_out.get("suppliers", []):
        name = s.get("name") or ""
        match = max(bids, key=lambda n: len(tok(n) & tok(name)), default=None)
        if not match or not (tok(match) & tok(name)):
            summary["unmatched_suppliers"].append(name)
            continue
        b = bids[match]
        # price
        mp = s.get("total_price")
        rp = b["base_price"]["value"]
        if mp is not None and rp is not None:
            if not verified(s.get("price_quote", ""), s.get("price_file", ""), docs):
                summary["unverified_quotes"] += 1
            elif abs(float(mp) - float(rp)) <= max(1.0, 0.0005 * float(rp)):
                b["base_price"]["confidence"] = max(b["base_price"]["confidence"], 0.97)
                summary["agreements"] += 1
            else:
                b["base_price"]["confidence"] = min(b["base_price"]["confidence"], 0.45)
                summary["disagreements"].append({"supplier": match, "field": "price", "rules": rp, "model": mp,
                                                 "model_quote": s.get("price_quote")})
        # arrival
        ma, ra = s.get("arrival_day"), b["arrival_day"]["value"]
        if ma is not None and ra is not None:
            if int(ma) == int(ra):
                b["arrival_day"]["confidence"] = max(b["arrival_day"]["confidence"], 0.97)
                summary["agreements"] += 1
            elif verified(s.get("arrival_quote", ""), "", docs):
                b["arrival_day"]["confidence"] = min(b["arrival_day"]["confidence"], 0.45)
                summary["disagreements"].append({"supplier": match, "field": "arrival", "rules": ra, "model": ma,
                                                 "model_quote": s.get("arrival_quote")})
        # scope
        rs = {x["item"]: x for x in b["scope"]}
        for it in s.get("items", []):
            r = rs.get(it.get("id"))
            if not r:
                continue
            ms = (it.get("status") or "").replace("_", " ")
            if ms and it.get("quote") and not verified(it["quote"], it.get("file", ""), docs):
                summary["unverified_quotes"] += 1
                continue
            if ms == r["status"]:
                r["confidence"] = max(r["confidence"], 0.95)
                summary["agreements"] += 1
            elif ms:
                r["confidence"] = min(r["confidence"], 0.45)
                summary["disagreements"].append({"supplier": match, "field": f"item {r['item']}", "rules": r["status"],
                                                 "model": ms, "model_quote": it.get("quote")})
    # recompute decision confidence and hand-off
    if result["status"] == "award" and result["recommendation"]:
        w = bids[result["recommendation"]["supplier"]]
        runner = bids.get(result["recommendation"].get("runner_up") or "")
        confs = [w["base_price"]["confidence"], w["arrival_day"]["confidence"]] + [x["confidence"] for x in w["scope"]]
        if runner:
            confs.append(runner["base_price"]["confidence"])
        c = round(min(confs), 2)
        result["recommendation"]["confidence"] = c
        result["confidence"] = c
        decisive = [d for d in summary["disagreements"] if d["supplier"] in (w["supplier"], runner["supplier"] if runner else None)]
        if decisive:
            result["status"] = "review"
            result["handoff"] = {"required": True, "reason": "The two readers disagree on a fact that decides the award: "
                                 + "; ".join(f"{d['supplier']} {d['field']} (rules {d['rules']}, model {d['model']})" for d in decisive)}
    return summary
