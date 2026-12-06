"""Match supplier clauses to the buyer's required items and read their polarity.

Polarity lexicon
----------------
The cue phrases come from the way suppliers actually write qualifications in
Indian and international quotations: "by others", "in client's scope",
"extra at actuals", "on chargeable basis", "supply only", "quoted separately",
"not in our numbers", "at no extra cost", "factored in". Exclusion lists often
sit under a heading ("Exclusions:", "By others:") with bare bullets, so a
heading passes its polarity to the lines under it. See docs/LEXICON.md for the
sources behind each group.

Precedence inside one clause: withdrawal of an exclusion > explicit exclusion >
conditional/ambiguous wording > inclusion. A clause that only restricts
("supervision only", "weather-proof only") counts as an exclusion of the item
it matches.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from .text import clauses, list_parts

WITHDRAW_EXCL = re.compile(
    r"withdraw\w*\s+(?:all\s+|the\s+)?exclusions?|now\s+(?:fully\s+)?includ|now\s+also\s+|we\s+(?:shall|will)\s+now\s+also|"
    r"(?:is|are)\s+now\s+(?:fully\s+)?included|now\s+(?:carry\s+out|supply|provide)|no\s+longer\s+excluded", re.I)
EXCL = re.compile(
    r"\bexclud\w*|\bexclusions?\s+(?:on|of|for|regarding)\b|\bexcl\.(?!\s*(?:gst|taxes|vat))|\bnot\s+(?:be\s+)?(?:included|includ\w+|part\s+of|in\s+(?:our|the|this)\b|covered|considered|provided|offered|supplied)|"
    r"\boutside\s+(?:of\s+)?(?:our|the)\b|\bnot\s+in\s+(?:our\s+)?(?:scope|supply|numbers|offer|price)|"
    r"\b(?:in|to|under)\s+(?:the\s+)?(?:buyer|client|purchaser|owner|customer|employer|your)'?s?\s+(?:account|scope)|\bin\s+[A-Z][\w\-]+'s\s+account|"
    r"\b(?:client|buyer|owner|purchaser|customer|employer)'?s?\s+scope|"
    r"\bby\s+(?:others|purchaser|the\s+purchaser|client|the\s+client|buyer|the\s+buyer|owner|the\s+owner|customer|site\s+\w+\s+contractor|main\s+contractor|civil\s+contractor)(?![\w\-])|"
    r"\b(?:to\s+be\s+)?(?:arranged|provided|borne|procured|supplied|furnished)\s+(?:separately\s+)?(?:by|separately)\b|"
    r"\bbilled\s+(?:extra|separately)|\bbilled\s+on\b|\b(?:charged|chargeable|payable)\s+(?:extra|separately)|\bchargeable\s+basis|"
    r"\bextra\s+at\s+actuals|(?<!no )\bat\s+extra\s+cost|\bat\s+actuals\b|\bquoted\s+separately|\bon\s+request\b|"
    r"\bsupply[\s\-]+only\b|\bowner[\s\-]+supplied|\battract\w*\s+extra|\bnot\s+part\s+of\b|"
    r"\bare\s+not\s+in\s+our|\bnot\s+our\s+scope|\bwill\s+be\s+extra|(?<!no )\bat\s+additional\s+cost|(?<!no )\bextra\s+cost\b|"
    r"\bfree\s+issue\s+by|\b(?:buyer|client|purchaser|owner|customer|employer)\s+to\s+(?:supply|provide|arrange|furnish|procure|bear)|"
    r"\bnot\s+offered\b|\b(?:is|are)\s+not\s+(?:included|offered|in)", re.I)
NON_SUBST = re.compile(r"\bnon-(?:[A-Z]{2,}|[A-Z][a-z]*\s+\d)")
RESTRICT = re.compile(r"\b\w[\w\- ]{0,30}\s+only\b|\bonly\s+\w", re.I)
AMBIG = re.compile(
    r"\bsubject\s+to\b|\bwhere\s+coordinated|\bas\s+per\s+(?:utility|site|final|client)\b|\bat\s+execution\s+stage|"
    r"\bto\s+be\s+(?:finali[sz]ed|confirmed|decided|discussed|agreed)|\bfinali[sz]ed\s+at\b|\btba\b|\btbc\b|\btbd\b|"
    r"\bdepending\s+on\b|\bmutually\s+agreed|\bif\s+required\b|\bas\s+applicable\b|\bwhere\s+applicable|"
    r"\bwill\s+be\s+considered\b|\bshall\s+be\s+considered\b|\bas\s+per\s+actual|\bto\s+the\s+extent\b", re.I)
INCL = re.compile(
    r"\binclud\w*|\binclusive\b|\bcover(?:s|ed)\b|\bfactored\s+in|\bpart\s+of\s+(?:our|the)\s+(?:offer|supply|price|scope)|"
    r"\bwithin\s+(?:our|the|a)\s+(?:revised\s+)?(?:firm\s+)?(?:unit\s+)?(?:price|rate|offer)|\bfree\s+of\s+cost|"
    r"\bat\s+no\s+(?:extra|additional)\s+(?:cost|charge)|\bwe\s+(?:will|shall)\s+(?:also\s+)?(?:arrange|provide|supply|carry\s+out|include)|"
    r"\bwe\s+(?:offer|quote)\b|\bscope\s+of\s+supply|\bour\s+(?:price|rate)\s+covers|\bwith\b|\bcomplete\s+with\b|"
    r"\bincl\b\.?|\bcomes?\s+with\b|\b(?:is|are)\s+(?:provided|supplied|enclosed|furnished|offered)\b|(?<!to be )\b(?:provided|enclosed|furnished)\s*[.;]|"
    r"\bwill\s+be\s+(?:submitted|provided|supplied|furnished|given)\b", re.I)
WEAK_INCL = re.compile(r"\bwith\b|\bwe\s+(?:offer|quote)\b|\bcomplete\s+with\b", re.I)
BLANKET_EXCL = re.compile(r"(?:any|all)\s*(?:items?|things?|works?|scope|other\s+items?)?\s*(?:not|which\s+(?:is|are)\s+not)\s+(?:specifically\s+|explicitly\s+|expressly\s+|clearly\s+)?(?:mentioned|listed|stated|included|covered|specified)"
                          r"(?:\s+(?:above|herein|in\s+this\s+(?:offer|quotation)))?\s*(?:is|are|shall\s+be|will\s+be|stands?)?\s*(?:treated\s+as\s+)?excluded|anything\s+(?:else\s+)?not\s+(?:mentioned|listed|stated)\s+(?:above\s+)?(?:is|are|shall\s+be)\s+excluded", re.I)
ALL_INCL = re.compile(r"all\s+(?:the\s+)?required\s+items\s+(?:are\s+)?included|includes\s+all\s+(?:the\s+)?required\s+items|all[\s\-]+inclusive|withdraw\w*\s+all\s+exclusions", re.I)

_STOP = set("""a an the and or of for to in on at by with from per as is are be into onto up all any each its our your their
this that these those including include includes included inclusive inclusions supply supplied required item items lump sum inr rs nos no
complete full set sets total only buyer client site works work our we us offer price rate unit using not part quote
quotation offered beyond extra charges charge charged chargeable actuals cost costs basis separately others account arranged
provided borne excluded exclude excludes exclusion exclusions excl scope purchaser owner customer will shall remain remains
stand stands also now fully no any may can be been being has have had which who whom please kindly note notes procured procure supplied supply furnished furnish arrange arranged""".split())

_SYN = {
    "isolators": "isolat", "isolator": "isolat", "isolation": "isolat", "mounts": "mount", "mounting": "mount",
    "offloading": "unload", "offload": "unload", "unloading": "unload", "shifting": "unload", "hoisting": "hoist",
    "rigging": "rig", "rigged": "rig", "craneage": "crane", "hydra": "crane",
    "testing": "test", "tests": "test", "tested": "test", "witnessing": "witness", "witnessed": "witness",
    "inspection": "inspect", "inspections": "inspect", "commissioning": "commission", "commissioned": "commission",
    "erection": "erect", "erected": "erect", "installation": "install", "installing": "install",
    "filling": "fill", "first": "first",
    "liaison": "approval", "noc": "approval", "approvals": "approval", "statutory": "approval", "inspectorate": "approval",
    "enclosure": "canopy", "acoustic": "canopy", "fasteners": "bolt", "fastener": "bolt", "bolts": "bolt",
    "terminations": "termination", "kits": "kit", "drums": "drum", "reels": "drum", "gaskets": "gasket",
    "cables": "cable", "cabling": "cable", "relays": "relay", "panels": "panel", "plates": "plate",
    "architraves": "architrave", "jambs": "architrave", "frames": "frame", "pits": "pit", "earthing": "earth",
    "freight": "freight", "transport": "freight", "transportation": "freight", "carriage": "freight", "transit": "transit",
    "racks": "rack", "manifolds": "manifold", "valves": "valve", "controllers": "controller", "tanks": "tank",
    "drives": "vfd", "drive": "vfd", "pads": "pad", "welds": "weld", "blasting": "blast", "primer": "prime", "priming": "prime",
    "scaffolding": "scaffold", "scaffolds": "scaffold", "silencer": "silenc", "stacks": "stack", "piping": "pipe", "pipes": "pipe",
    "balancing": "balanc", "walled": "wall", "litre": "l", "liter": "l", "litres": "l", "lines": "pipe", "line": "pipe", "adjusting": "adjust", "placement": "place", "placing": "place", "positioning": "place",
}


def norm_tokens(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9][a-z0-9\-/+]*", text.lower()):
        for t in re.split(r"[/\-]", w):
            t = t.strip("-+")
            if not t or t in _STOP or (len(t) < 2):
                continue
            t = _SYN.get(t, t)
            if len(t) > 4 and t.endswith("s") and not t.endswith("ss"):
                t = _SYN.get(t[:-1], t[:-1])
            out.append(t)
    return out


@dataclass
class ItemModel:
    id: str
    weights: dict[str, float]
    acronyms: set[str]
    unique: set[str] = None  # tokens no other item uses


def build_models(items, corpus_texts: list[str], unit_words: set[str] | None = None) -> list[ItemModel]:
    """Token weights per item: rarer across the item list = more distinctive.
    Words naming the order's own unit ('panel' in a 12-panel order) describe
    the product, not the scope item, so they are left out."""
    drop = {w for w in (unit_words or set()) if w}
    toks = [set(norm_tokens(re.sub(r"\bper\s+\w+", " ", it.description))) - drop for it in items]
    df: dict[str, int] = {}
    for ts in toks:
        for t in ts:
            df[t] = df.get(t, 0) + 1
    n = max(len(items), 1)
    models = []
    for it, ts in zip(items, toks):
        w = {}
        for t in ts:
            if t.isdigit() and len(t) < 3:
                continue
            idf = math.log(1 + n / df[t])
            w[t] = idf * (0.6 if t.isdigit() else 1.0)
        models.append(ItemModel(it.id, w, it.acronyms, {t for t in ts if df[t] == 1}))
    return models


def match(model: ItemModel, text: str) -> float:
    """Recall of the item's weighted tokens, or (for a short phrase) the share
    of the phrase that belongs to the item when at least two tokens agree."""
    ts = set(norm_tokens(text))
    if not model.weights or not ts:
        return 0.0
    tot = sum(model.weights.values())
    hit_keys = [k for k in model.weights if k in ts]
    hit = sum(model.weights[k] for k in hit_keys)
    acr = any(re.search(r"\b" + re.escape(a) + r"\b", text, re.I) for a in model.acronyms if len(a) >= 3)
    s = hit / tot
    content = [t for t in ts if not t.isdigit()]
    single = (len(hit_keys) == 1 and len(content) <= 2 and len(hit_keys[0]) >= 4 and not hit_keys[0].isdigit()
              and hit_keys[0] in (model.unique or set()))
    if (len(hit_keys) >= 2 or single) and content:
        prec = len([t for t in content if t in model.weights]) / len(content)
        if hit >= 0.15 * tot or single:
            s = max(s, 0.75 * prec)
    if acr:
        s = max(s, 0.5) + 0.15
    return min(s, 1.0)


def polarity(clause: str, heading: str = "", in_priced_row: bool = False) -> tuple[str | None, str]:
    """Return (polarity, strength) for one clause."""
    if WITHDRAW_EXCL.search(clause):
        return "incl", "strong"
    if re.search(r"\bincluded\b", clause, re.I) and re.search(r"\bremain\w*\s+excluded|\bexclud", clause, re.I):
        # mixed statement; resolved by the clause splitter, otherwise ambiguous
        pass
    if EXCL.search(clause) or NON_SUBST.search(clause):
        return "excl", "strong"
    if AMBIG.search(clause):
        return "ambig", "medium"
    if re.search(r"\bonly\b", clause, re.I) and not re.search(r"\b(not\s+only|only\s+if)\b", clause, re.I):
        return "restrict", "medium"
    if heading == "excl":
        return "excl", "heading"
    if heading == "incl":
        return "incl", "heading"
    if INCL.search(clause):
        weak = bool(WEAK_INCL.search(clause)) and not re.search(r"\binclud\w*|\binclusive|\bcover|\bfactored|\bfree\s+of|\bno\s+(extra|additional)", clause, re.I)
        return "incl", "weak" if weak else "strong"
    if in_priced_row or re.search(r"\|\s*included\s*\|", clause, re.I):
        return "incl", "strong"
    return None, ""


@dataclass
class ScopeHit:
    item: str
    status: str            # included | excluded | ambiguous
    strength: str
    score: float
    clause: str
    unit_index: int


def scope_hits(doc, models: list[ItemModel], threshold: float = 0.34) -> list[ScopeHit]:
    hits: list[ScopeHit] = []
    for ui, u in enumerate(doc.units):
        if u.kind == "heading":
            continue
        if u.kind == "row":
            cells = [c for c in u.cells if c]
            row_text = " | ".join(cells)
            inc = any(re.fullmatch(r"(?i)included|incl\.?|yes|inclusive", c.strip()) for c in cells)
            exc = any(re.fullmatch(r"(?i)excluded|not\s+included|no|extra|by\s+others", c.strip()) for c in cells)
            pol = "incl" if inc else ("excl" if exc else None)
            # a priced row describing the offered product implies what it is 'with'
            priced = any(re.search(r"\d{2,}", c) for c in cells[2:]) if len(cells) > 2 else False
            if pol is None and priced:
                # the priced product line names what is supplied: '(Seismic+BMS)', '(<75 dBA canopy)', 'with VFD panel'
                p2, st = polarity(cells[1] if len(cells) > 1 else row_text, "")
                pol, strength = (p2, st) if p2 and p2 != "restrict" else ("incl", "weak")
            else:
                strength = "strong"
            if pol is None:
                continue
            desc = " ".join(c for c in cells if not re.fullmatch(r"(?i)[\d,./\-\s]+|included|lot|\d+\s*\w*|inr.*|rs.*", c.strip()))
            for m in models:
                sc = match(m, desc)
                if sc >= threshold:
                    hits.append(ScopeHit(m.id, _status(pol), strength, sc, row_text, ui))
            continue
        from .text import sentences
        for sent in sentences(u.text):
            for cl in clauses(sent):
                pol, strength = polarity(cl, u.heading)
                if pol is None:
                    continue
                parts = list_parts(cl)
                # a part with its own cue keeps it ("price (inclusive of X) and exclusion on Y")
                part_pol = []
                for p in parts:
                    pp, ps = polarity(p, "")
                    part_pol.append((p, pp or pol, ps if pp else strength))
                for m in models:
                    scored = [(match(m, p), pp, ps) for p, pp, ps in part_pol]
                    best = max(scored, key=lambda x: x[0], default=(0.0, pol, strength))
                    whole = 0.85 * match(m, cl)
                    if best[0] >= threshold and best[0] >= whole * 0.8:
                        sc, st, stg = best
                    elif whole >= threshold:
                        sc, st, stg = whole, pol, strength
                    else:
                        continue
                    if st == "restrict":
                        # "only X" restricts scope: the matched item is not fully offered
                        st, stg = "excl", "medium"
                    hits.append(ScopeHit(m.id, _status(st), stg, sc, cl, ui))
    return hits


def _status(pol: str) -> str:
    return {"incl": "included", "excl": "excluded", "ambig": "ambiguous", "restrict": "excluded"}[pol]


FREIGHT_TOKENS = {"freight", "transit", "transport", "carriage", "delivery"}
FOR_SITE = re.compile(r"\b(?:F\.?O\.?R\.?|free\s+on\s+road)\s+(?!works\b|factory\b|our\b)([A-Z][\w\-]+|site|destination|project)|\bdelivered\s+(?:at\s+|to\s+)?(?:site|[A-Z][a-z]+)|\bDDP\b|\bdoor\s+delivery\b|\bdelivered\s+duty\s+paid", re.I)
EX_WORKS = re.compile(r"\bex[\s\-]?works\b|\bEXW\b|\bex[\s\-]?factory\b|\bex[\s\-]?godown\b|\bF\.?O\.?B\.?\s+(?:factory|works|plant)\b", re.I)


def delivery_term_hits(doc, items) -> list[ScopeHit]:
    """'FOR <site>' (free on road to destination) includes freight; 'ex-works'
    excludes it. Weaker than an explicit statement about freight."""
    freight_items = [it.id for it in items if FREIGHT_TOKENS & set(norm_tokens(it.description))]
    if not freight_items:
        return []
    out = []
    for ui, u in enumerate(doc.units):
        t = u.text if u.kind != "row" else " | ".join(u.cells)
        ex = EX_WORKS.search(t)
        fo = FOR_SITE.search(t)
        if ex and not re.search(r"convert|instead|rather\s+than|from\s+ex", t, re.I):
            out += [ScopeHit(i, "excluded", "medium", 0.5, ex.group(0), ui) for i in freight_items]
        elif fo:
            out += [ScopeHit(i, "included", "medium", 0.5, fo.group(0), ui) for i in freight_items]
    return out


_RANK = {"strong": 3, "heading": 2.5, "medium": 2, "weak": 1}


def resolve(hits: list[ScopeHit]) -> dict[str, ScopeHit]:
    """One status per item for one document. The most specific clause wins:
    higher match score first, then stronger wording; exclusions break ties."""
    best: dict[str, ScopeHit] = {}
    for h in hits:
        cur = best.get(h.item)
        key = (round(h.score, 2) + 0.12 * _RANK.get(h.strength, 1) + (0.05 if h.status == "excluded" else 0) + (0.04 if h.status == "ambiguous" else 0))
        if cur is None:
            best[h.item] = h
            best[h.item]._key = key  # type: ignore[attr-defined]
        elif key > cur._key:  # type: ignore[attr-defined]
            best[h.item] = h
            best[h.item]._key = key  # type: ignore[attr-defined]
    return best
