"""Command line: python -m procuracast <packet-folder> [--out DIR] [--reader rules|dual] [--model M] [--offline]"""
import argparse
import json
import sys
from pathlib import Path

from .level import run
from .report import render


def main(argv=None):
    try:  # Windows consoles default to a code page that cannot print some report characters
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(prog="procuracast", description="Level supplier bids in a folder against its RFQ.")
    ap.add_argument("packet", help="folder holding the RFQ, bids, revisions and schedule (any file names)")
    ap.add_argument("--out", help="write decision.json and buyer-report.md here")
    ap.add_argument("--reader", choices=["ai", "rules", "dual"], default="ai", help="ai: Gemini reads, Python verifies and decides (falls back to rules without a key); rules: offline only")
    ap.add_argument("--model", help="Gemini model for --reader dual (default gemini-2.5-flash)")
    ap.add_argument("--cassette", help="folder of recorded model responses")
    ap.add_argument("--offline", action="store_true", help="replay recordings only; never call the network")
    ap.add_argument("--json", action="store_true", help="print JSON instead of the report")
    ap.add_argument("--specialist", choices=["leveling", "compliance", "risk", "suite"], default="leveling",
                    help="leveling (default), compliance, risk, or suite (all three in order)")
    a = ap.parse_args(argv)
    if a.specialist != "leveling":
        if a.specialist == "compliance":
            from .compliance import review
            res = review(a.packet, model=a.model, cassette=a.cassette, live=not a.offline)
        elif a.specialist == "risk":
            from .risk import assess
            res = assess(a.packet)
        else:
            from .suite import review_package
            res = review_package(a.packet, reader=a.reader, live=not a.offline)
        from .pretty import compliance_text, risk_text, suite_text
        txt = json.dumps(res, indent=1, ensure_ascii=False, default=str)
        readable = {"compliance": compliance_text, "risk": risk_text, "suite": suite_text}[a.specialist](res)
        if a.out:
            Path(a.out).mkdir(parents=True, exist_ok=True)
            (Path(a.out) / f"{a.specialist}.json").write_text(txt, encoding="utf-8")
            (Path(a.out) / f"{a.specialist}-report.md").write_text(readable, encoding="utf-8")
        print(txt if a.json else readable)
        return 0
    if a.reader == "ai":
        from .ai_reader import run_ai
        res = run_ai(a.packet, model=a.model, cassette=a.cassette, live=not a.offline)
    else:
        res = run(a.packet, reader=a.reader, model=a.model, cassette=a.cassette, live=not a.offline)
    report = render(res)
    if a.out:
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "decision.json").write_text(json.dumps(res, indent=1, ensure_ascii=False))
        (out / "buyer-report.md").write_text(report, encoding="utf-8")
    print(json.dumps(res, indent=1, ensure_ascii=False) if a.json else report)
    return 0 if res["status"] in ("award", "clarify", "review") else 1


if __name__ == "__main__":
    sys.exit(main())
