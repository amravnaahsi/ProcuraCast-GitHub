"""Compliance guards, risk statistics and the suite hand-off."""
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from procuracast import risk  # noqa: E402
from procuracast.compliance import review  # noqa: E402
from procuracast.suite import review_package  # noqa: E402

SIM = ROOT / "eval" / "compliance_sim"


def _score(folder, kind):
    gold = json.loads((folder / "gold.json").read_text())
    res = review(folder, response=json.loads((SIM / f"{folder.name}_{kind}.json").read_text()))
    bad = 0
    for gname, want in gold["suppliers"].items():
        sup = next(s for s in res["suppliers"] if gname.split()[0].lower() in s["supplier"].lower())
        for key, exp in want.items():
            kw = gold["requirements"][key].lower()
            line = next(l for l in sup["findings"] if kw in ((l.get("parameter") or "") + " " + (l.get("required") or "")).lower())
            bad += line["status"] != exp
    return bad


def test_compliance_guards_fix_sloppy_reader():
    """Unit errors, waved-through deviations, an approved-equal and an invented quote are all corrected."""
    for c in ("c1", "c2", "c3"):
        assert _score(ROOT / "eval" / "compliance" / c, "sloppy") == 0


def test_hp_to_kw_conversion():
    from procuracast.compliance import judge
    req = {"operator": "<=", "value": 30, "unit": "kW", "text": "Motor output not exceeding 30 kW", "quote": ""}
    resp = {"status": "deviates", "offered": "40 HP", "offered_value": 40, "offered_unit": "HP", "quote": "Motor: 40 HP, TEFC, IE3",
            "file": "submittal_aquaflow.txt"}
    docs = __import__("procuracast.packet", fromlist=["load"]).load(ROOT / "eval" / "compliance" / "c1")
    assert judge(req, resp, docs)["status"] == "complies"


def _obs(slips, cens=()):
    return [risk.Obs(s, i in cens, i, "", "x", None, 1.0) for i, s in enumerate(slips)]


def test_kaplan_meier_matches_empirical_without_censoring():
    o = _obs([1, 2, 3, 4])
    c = risk.kaplan_meier(o)
    assert risk.survival(c, 2) == 0.5 and risk.survival(c, 0) == 1.0 and risk.survival(c, 4) == 0.0


def test_censored_order_keeps_upper_tail_open():
    o = _obs([2, 5, 9], cens={2})
    c = risk.kaplan_meier(o)
    assert risk.survival(c, 9) > 0          # the open order could still slip further
    assert risk.quantile(c, o, 0.9) is None


def test_forecast_interval_coverage():
    """Calibration: with 30 past orders, the P80 slip covers ~80% of new orders."""
    rnd = random.Random(7)
    hits = trials = 0
    for _ in range(400):
        hist = _obs([rnd.gammavariate(2, 5) for _ in range(30)])
        p80 = risk.quantile(risk.kaplan_meier(hist), hist, 0.8)
        hits += rnd.gammavariate(2, 5) <= p80
        trials += 1
    assert 0.72 <= hits / trials <= 0.88


def test_suite_excludes_noncompliant_cheapest_bid():
    sim = json.loads((SIM / "s1_careful.json").read_text())
    r = review_package(ROOT / "eval" / "suite" / "s1", reader="rules", compliance_response=sim)
    assert r["status"] == "award"
    assert r["specialists"]["bid_leveling"]["recommendation"]["supplier"].startswith("Palani")
    kav = next(b for b in r["specialists"]["bid_leveling"]["bids"] if b["supplier"].startswith("Kaveri"))
    assert kav["eligible"] is False
    assert r["specialists"]["delivery_risk"]["advisory_only"] is True
