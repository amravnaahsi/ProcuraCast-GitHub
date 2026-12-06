"""Invariance checks: the result must not depend on file names, folder layout,
file order, or which companies are bidding."""
import json
import random
import re
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from procuracast.level import run  # noqa: E402

PACKETS = sorted(p for s in ("dev", "blind", "blind2", "authored6", "fresh13") for p in (ROOT / "eval" / s).iterdir() if (p / "gold.json").exists())


def summary(res):
    return (res["status"], res["recommendation"]["landed_cost"] if res["recommendation"] else None,
            sorted([(b["landed_cost"]["point"], b["landed_cost"]["low"], b["landed_cost"]["high"]) for b in res["bids"]],
                   key=lambda x: tuple(v or 0 for v in x)))


@pytest.mark.parametrize("packet", PACKETS, ids=lambda p: p.name)
def test_rename_and_flatten(packet, tmp_path):
    files = [f for f in packet.rglob("*") if f.is_file() and f.name != "gold.json"]
    rnd = random.Random(packet.name)
    rnd.shuffle(files)
    for i, f in enumerate(files):
        ext = f.suffix if f.suffix in (".csv",) else ".txt"
        shutil.copy(f, tmp_path / f"doc_{i:02d}{ext}")
    assert summary(run(tmp_path)) == summary(run(packet))


@pytest.mark.parametrize("packet", PACKETS, ids=lambda p: p.name)
def test_supplier_identity_swap(packet, tmp_path):
    """Replace each supplier's distinctive name token with a neutral invented one."""
    base = run(packet)
    names = [b["supplier"] for b in base["bids"]]
    stop = {"india", "limited", "ltd", "pvt", "private", "systems", "industries", "engineering", "co", "the", "and"}
    swaps = {}
    for i, n in enumerate(names):
        toks = [t for t in re.findall(r"[A-Za-z]{4,}", n) if t.lower() not in stop]
        if toks:
            swaps[toks[0]] = f"Zeta{chr(65 + i)}quor"
    for f in packet.rglob("*"):
        if not f.is_file() or f.name == "gold.json":
            continue
        txt = f.read_text(encoding="utf-8")
        for a, b in swaps.items():
            txt = re.sub(re.escape(a), lambda m, b=b: b.upper() if m.group(0).isupper() else b, txt, flags=re.I)
        out = tmp_path / f.relative_to(packet)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(txt, encoding="utf-8")
    assert summary(run(tmp_path)) == summary(base)


def _rewrite(packet, tmp_path, fn):
    for f in packet.rglob("*"):
        if not f.is_file() or f.name == "gold.json":
            continue
        out = tmp_path / f.relative_to(packet)
        out.parent.mkdir(parents=True, exist_ok=True)
        txt = f.read_text(encoding="utf-8")
        out.write_text(txt if f.suffix == ".csv" else fn(txt), encoding="utf-8")


def _western(txt):
    """Indian digit grouping (1,23,45,000) -> Western (12,345,000)."""
    def fix(m):
        n = m.group(0).replace(",", "")
        return f"{int(n):,}"
    return re.sub(r"(?<![\d.])\d{1,2}(?:,\d{2})+,\d{3}(?![\d,])", fix, txt)


def _rupee_marker(txt):
    return re.sub(r"\bINR\s?", "Rs. ", txt)


@pytest.mark.parametrize("packet", PACKETS, ids=lambda p: p.name)
@pytest.mark.parametrize("fn", [_western, _rupee_marker], ids=["western-grouping", "rs-marker"])
def test_number_format_invariance(packet, fn, tmp_path):
    _rewrite(packet, tmp_path, fn)
    assert summary(run(tmp_path)) == summary(run(packet))
