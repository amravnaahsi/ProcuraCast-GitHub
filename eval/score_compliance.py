"""Score the compliance specialist against compliance answer keys.
Usage: python eval/score_compliance.py [--sim careful|sloppy] [packet folders...]
Without --sim it uses recorded/live Gemini replies."""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from procuracast.compliance import review  # noqa: E402


def toks(s):
    return {t for t in re.findall(r"[a-z0-9]{3,}", (s or "").lower()) if t not in {"ltd", "pvt", "limited", "india"}}


def main(argv):
    sim = argv[argv.index("--sim") + 1] if "--sim" in argv else None
    folders = [Path(a) for a in argv[1:] if not a.startswith("--") and a not in ("careful", "sloppy")] or \
        sorted((Path(__file__).parent / "compliance").iterdir())
    tot = ok_n = 0
    for f in folders:
        gold = json.loads((f / "gold.json").read_text())
        resp = None
        if sim:
            resp = json.loads((Path(__file__).parent / "compliance_sim" / f"{f.name}_{sim}.json").read_text())
        res = review(f, response=resp)
        if res["status"] != "reviewed":
            print(f"AI-FAIL {f.name}: {res['handoff']['reason']}")
            continue
        for gname, want in gold["suppliers"].items():
            sup = max(res["suppliers"], key=lambda s: len(toks(s["supplier"]) & toks(gname)))
            for key, expected in want.items():
                kw = gold["requirements"][key].lower()
                line = next((l for l in sup["findings"] if kw in (l.get("parameter") or "").lower()), None) or \
                    next((l for l in sup["findings"] if kw in ((l.get("parameter") or "") + " " + (l.get("required") or "")).lower()), None)
                got = line["status"] if line else "not found"
                tot += 1
                ok = got == expected
                ok_n += ok
                if not ok:
                    print(f"  XX {f.name} {gname:24} {key:10} expected {expected:12} got {got:12} {line['notes'] if line else ''}")
        print(f"{f.name}: verdicts " + ", ".join(f"{s['supplier']}={s['verdict']}" for s in res["suppliers"]))
    print(f"\nCompliance findings correct: {ok_n}/{tot}")


if __name__ == "__main__":
    main(sys.argv)
