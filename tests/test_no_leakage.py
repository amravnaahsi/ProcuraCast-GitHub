"""The engine must not contain anything specific to the evaluation packets:
no supplier or buyer names, and no expected costs or adder amounts."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CODE = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "procuracast").glob("*.py")).lower()
GENERIC = {"india", "limited", "private", "systems", "industries", "industrial", "engineering", "electric", "electrical",
           "electricals", "power", "energy", "cables", "steel", "pumps", "fire", "thermal", "solutions", "controls",
           "elevator", "elevators", "building", "buildings", "heavy", "infra", "projects", "process", "equipment",
           "equipments", "cooling", "refrigeration", "hydraulics", "switchgear", "transformers", "castings", "pipes",
           "panels", "valves", "flow", "green", "critical", "fluid", "technology", "works", "fabrication", "structures",
           "commercial", "company", "division", "electro", "engineers", "global", "international", "airtech", "hvac",
           "electrotech", "abb", "sa", "mep", "dg", "mv", "it", "apc", "jci", "co", "delta", "pipe", "tech", "field", "sound"}


def packet_terms():
    names, numbers = set(), set()
    for gold in (ROOT / "eval").rglob("gold.json"):
        g = json.loads(gold.read_text())
        for n in list(g.get("landed", {})) + ([g["winner"]] if g.get("winner") else []):
            for t in re.findall(r"[a-z]+", n.lower().replace("_", " ")):
                if len(t) >= 4 and t not in GENERIC:
                    names.add(t)
        for v in g.get("landed", {}).values():
            if v:
                numbers.add(str(v))
    for rfq in (ROOT / "eval").rglob("*"):
        if rfq.is_file() and rfq.suffix in (".txt", ".md") and re.search(r"rfq|enquiry", rfq.name, re.I):
            for m in re.finditer(r"(?:INR|Rs\.?)\s*([\d,]{5,})", rfq.read_text()):
                numbers.add(m.group(1).replace(",", ""))
    return names, numbers


def test_no_packet_names_in_code():
    names, _ = packet_terms()
    found = sorted(n for n in names if re.search(r"\b" + n + r"\b", CODE))
    assert not found, f"packet-specific names in engine code: {found}"


def test_no_expected_numbers_in_code():
    _, numbers = packet_terms()
    digits = re.sub(r"[,_]", "", CODE)
    found = sorted(n for n in numbers if re.search(r"(?<!\d)" + n + r"(?!\d)", digits))
    assert not found, f"expected values in engine code: {found}"
