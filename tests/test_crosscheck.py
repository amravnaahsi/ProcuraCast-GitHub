"""The model cross-check: agreement raises confidence, a verified disagreement
on a deciding fact hands the decision to a person, and an invented quote counts
for nothing."""
import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from procuracast import crosscheck  # noqa: E402
from procuracast.level import run  # noqa: E402
from procuracast.packet import classify, load  # noqa: E402

PKT = ROOT / "eval" / "dev" / "p1"


def fake_model(res, docs, mutate=None):
    out = {"suppliers": []}
    for b in res["bids"]:
        ev = b["base_price"]["evidence"][0]
        out["suppliers"].append({
            "name": b["supplier"], "total_price": b["base_price"]["value"], "price_quote": ev["quote"][:60], "price_file": ev["file"],
            "arrival_day": b["arrival_day"]["value"], "arrival_quote": b["arrival_day"]["evidence"][0]["quote"][:50],
            "items": [{"id": s["item"], "status": s["status"], "quote": s["evidence"][0]["quote"][:60] if s["evidence"] else "",
                       "file": s["evidence"][0]["file"] if s["evidence"] else ""} for s in b["scope"]]})
    if mutate:
        mutate(out)
    return out


def test_agreement_raises_confidence():
    res = run(PKT)
    docs = load(PKT); classify(docs)
    before = res["recommendation"]["confidence"]
    summ = crosscheck.reconcile(res, fake_model(copy.deepcopy(res), docs), docs, {"model": "fake"})
    assert summ["agreements"] > 10 and not summ["disagreements"]
    assert res["status"] == "award" and res["recommendation"]["confidence"] >= before


def test_disagreement_on_winner_hands_off():
    res = run(PKT)
    docs = load(PKT); classify(docs)
    winner = res["recommendation"]["supplier"]

    def bump(out):
        for s in out["suppliers"]:
            if s["name"] == winner:
                s["total_price"] = s["total_price"] + 500000
    crosscheck.reconcile(res, fake_model(copy.deepcopy(res), docs, bump), docs, {"model": "fake"})
    assert res["status"] == "review" and res["handoff"]["required"]


def test_invented_quote_is_ignored():
    res = run(PKT)
    docs = load(PKT); classify(docs)

    def invent(out):
        s = out["suppliers"][0]
        s["total_price"] = 1.0
        s["price_quote"] = "We hereby offer the whole lot for one rupee."
    summ = crosscheck.reconcile(res, fake_model(copy.deepcopy(res), docs, invent), docs, {"model": "fake"})
    assert summ["unverified_quotes"] >= 1
    assert all(d["field"] != "price" for d in summ["disagreements"])


def test_replays_from_cassette_without_key(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    docs = load(PKT); classify(docs)
    res0 = run(PKT)
    from procuracast.rfq import read_requirements
    req = read_requirements(docs)
    prompt = crosscheck.build_prompt(docs, req.items)
    key = crosscheck._key("fake-model", prompt)
    (tmp_path / f"{key}.json").write_text(json.dumps({"meta": {"model": "fake-model"}, "response": fake_model(res0, docs)}))
    res = run(PKT, reader="dual", model="fake-model", cassette=tmp_path, live=False)
    assert res["crosscheck"]["agreements"] > 10 and res["run"]["llm_calls"] == 0
