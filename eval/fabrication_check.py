"""Show that a made-up answer from the AI reader is caught.

The reply used here is deliberately faulty: a simulated 'sloppy' reader reply written for
testing (eval/compliance_sim/c1_sloppy.json, written by Claude, not produced by Gemini). It
claims a pump meets the noise limit and supplies a quote that does not exist in the supplier's
documents. ProcuraCast checks every quote against the source, so that claim counts for
nothing and the item is reported as missing, flagged as a possible fabrication.

    python eval/fabrication_check.py
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from procuracast.compliance import review  # noqa: E402

reply = json.loads((ROOT / "eval/compliance_sim/c1_sloppy.json").read_text())
claims = [(s["name"], r) for s in reply["suppliers"] for r in s["responses"]]
res = review(ROOT / "eval/compliance/c1", response=reply, live=False)
caught = 0
for sup in res["suppliers"]:
    for f in sup["findings"]:
        notes = " ".join(f.get("notes") or [])
        if "fabrication" in notes:
            caught += 1
            claim = next((r for s, r in claims if s.lower() == sup["supplier"].lower()
                          and str(r.get("id")) == str(f["requirement"])), {})
            print(f"Supplier      : {sup['supplier']}")
            print(f"Requirement   : {f['required']}")
            print(f"AI reader said: {claim.get('status', '?')}, quoting \"{claim.get('quote', '?')}\"")
            print(f"Check result  : {f['status'].upper()}: {notes}")
            print()
print(f"Made-up claims caught: {caught}")
