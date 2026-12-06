"""Load an unsorted folder, classify each document by content, identify each
supplier and group a supplier's offer with its later revisions.

Nothing here depends on file names: a packet with every file renamed to
doc_01.txt ... must produce the same grouping.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .text import doc_date, repair_ocr, segment, Unit

TEXT_EXT = {".txt", ".md", ".eml", ".text", ".csv", ".tsv", ".json"}


@dataclass
class Doc:
    id: str
    path: str
    raw: str
    text: str                       # OCR-repaired, same length as raw
    ocr_repairs: int
    kind: str = "unknown"           # rfq | corrigendum | schedule | history | offer | unknown
    date: date | None = None
    entity: str | None = None       # display name of supplier
    entity_keys: set[str] = field(default_factory=set)
    domain: str | None = None
    refs: set[str] = field(default_factory=set)
    units: list[Unit] = field(default_factory=list)
    revision_cue: bool = False
    label: str = ""                 # own revision label e.g. 'rev1', 'add2', 'r1'

    def line(self, n: int) -> str:
        lines = self.raw.splitlines()
        return lines[n - 1].strip() if 0 < n <= len(lines) else ""

    def quote(self, a: int, b: int) -> str:
        lines = self.raw.splitlines()
        return " ".join(x.strip() for x in lines[a - 1:b])


def read_file(p: Path) -> str | None:
    ext = p.suffix.lower()
    if ext in TEXT_EXT or ext == "":
        try:
            return p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
            r = PdfReader(str(p))
            return "\n\f\n".join((pg.extract_text() or "") for pg in r.pages)
        except Exception:
            return None
    if ext == ".docx":
        try:
            import docx  # type: ignore
            d = docx.Document(str(p))
            parts = [para.text for para in d.paragraphs]
            for t in d.tables:
                for row in t.rows:
                    parts.append("| " + " | ".join(c.text for c in row.cells) + " |")
            return "\n".join(parts)
        except Exception:
            return None
    return None


# --------------------------------------------------------------------- classification
_RFQ_CUES = [r"request\s+for\s+(quotation|proposal)", r"\bwe\s+request\b", r"award\s+the\s+lowest", r"from\s+the\s+buyer",
             r"evaluation\s+currency", r"required\s+(services|items|scope|site\s+arrival)", r"\bbuyer\b.{0,30}\b(circular|memo|enquiry|instruction)",
             r"please\s+quote\s+for", r"evaluate\s+in\b", r"if\s+excluded,?\s+add", r"charge\s+(?:inr|rs)[^.]{0,30}per\s+(?:calendar\s+)?day", r"\benquiry\b", r"\brfq\b", r"invite", r"please\s+(submit|quote)",
             r"bidders?\s+shall", r"evaluation", r"compar(ed|ison)", r"adder", r"evaluated\s+cost", r"leveling|levelling",
             r"offers?\s+will\s+be", r"buyer:"]
_CORR_CUES = r"corrigendum|to\s+all\s+bidders|addendum\s+to\s+(the\s+)?(rfq|enquiry|tender)|amendment\s+to\s+(the\s+)?(rfq|enquiry|tender)"
_OFFER_CUES = [r"we\s+(are\s+pleased\s+to\s+)?(quote|offer|submit)", r"our\s+(offer|quote|quotation|price|rate)", r"\bquotation\b",
               r"\bproposal\b", r"\bregards\b", r"yours\s+(faithfully|truly|sincerely)", r"promised", r"\bfrom:\s"]
_REV_CUES = re.compile(r"supersed|\brevision\b|\brevised\b|\brev[\s\-]?\d|\baddendum\b|\badd[\s\-]?\d|further\s+to\s+our|"
                       r"with\s+reference\s+to\s+(footnote|our)|referring\s+to|clarification|-R\d\b|/R\d\b|confirm(ing|ation)", re.I)


def classify_csv(text: str) -> str | None:
    try:
        rows = list(csv.reader(io.StringIO(text)))
    except csv.Error:
        return None
    if not rows:
        return None
    head = [h.strip().lower() for h in rows[0]]
    if any("needs_delivery" in h or "predecessor" in h for h in head) or ("activity" in head and any("target" in h for h in head)):
        return "schedule"
    if any("promised" in h for h in head) and any("actual" in h for h in head):
        return "history"
    return None


def score(pats, text) -> int:
    return sum(1 for p in pats if re.search(p, text, re.I))


# --------------------------------------------------------------------- identity
GENERIC_MAIL = {"gmail", "yahoo", "outlook", "hotmail", "rediffmail", "mailbox", "live", "icloud", "proton", "protonmail", "zoho", "aol"}
SUFFIX = {"ltd", "limited", "pvt", "private", "llp", "inc", "co", "company", "corp", "corporation", "the", "and", "&",
          "india", "industries", "industrial", "group", "division", "solutions", "systems", "engineering", "projects",
          "works", "mfrs", "llc", "plc", "gmbh", "sa", "ag", "of"}
_CO_WORDS = re.compile(r"\b(ltd|limited|pvt|llp|inc|industries|engineering|electricals?|systems|solutions|equipments?|"
                       r"controls?|castings|pipes?|switchgear|transformers|airtech|hvac|electrotech|power|steel|cables|"
                       r"elevators?|pumps?|co\.|company|corporation|enterprises|technologies|infra|hydraulics|industrial|refrigeration|"
                       r"cooling|engineers|electro|electric|motors|valves|fabricators?|traders|agencies|associates|automation|"
                       r"instruments|projects|constructions?|builders|chemicals|polymers|metals|forgings|works|international|"
                       r"global|exports|tech|technik|fze|gmbh|llc)\b", re.I)


def tokens(name: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", name.lower()) if t not in SUFFIX and len(t) > 1]


def clean_name(s: str) -> str:
    s = re.sub(r"^\[.*?-\s*(?=[A-Z])", "", s.strip())       # "[SCANNED ... - NAME]"
    s = s.strip("[]* ").strip()
    s = re.sub(r"^(for|from|m/s\.?)\s+", "", s, flags=re.I)
    s = re.sub(r"\s*\|.*$", "", s)
    s = re.sub(r"\s+(-|–)\s+(?=[A-Z][A-Z]).*$", lambda m: m.group(0) if len(s) < 25 else "", s)
    return s.strip(" .,")


def title(s: str) -> str:
    """Title-case an all-caps letterhead, keeping short acronyms (LLP, HVAC-style
    words without vowels, and words of three letters or fewer) in capitals."""
    if s.isupper():
        def fix(w):
            core = w.strip(".()/&-")
            if len(core) <= 2 or not re.search(r"[AEIOUY]", core):
                return w
            return w.capitalize()
        return " ".join(fix(w) for w in s.split())
    return s


def _letterhead(lines: list[str]) -> str | None:
    for raw in lines[:4]:
        s = raw.strip()
        if not s:
            continue
        if re.match(r"^(from|to|date|subject|ref|quote|quotation|our ref)\b", s, re.I):
            return None
        m = re.match(r"^\[(.*)\]$", s)
        if m:
            return re.split(r"\s+-\s+", m.group(1))[-1].strip()
        letters = [c for c in s if c.isalpha()]
        if letters and sum(c.isupper() for c in letters) / len(letters) > 0.8 and len(s) < 90 and not re.search(r"\d{3,}", s):
            if re.search(r"request for|quotation|offer for|enquiry|^offer\b", s, re.I):
                return None
            return s
        # a short title-case line naming the firm, e.g. "Northwind Process Systems"
        words = s.split()
        if 1 <= len(words) <= 6 and all(w[0].isupper() or not w[0].isalpha() for w in words) and not re.search(r"[:,@]|\d{3,}", s) \
                and not re.search(r"\b(request|quotation|quote|offer|enquiry|addendum|amendment|revision|commercial|dear|subject|"
                                  r"proposal|tender|memo|circular|notice|invoice|re)\b", s, re.I):
            return s
        return None
    return None


def _signature(lines: list[str]) -> str | None:
    """Company named in the sign-off block, below 'Regards' / 'For <Company>'."""
    tail = [l.strip() for l in lines if l.strip() and not l.strip().startswith(">")]
    for l in reversed(tail[-12:]):
        m = re.match(r"^for\s+(.+)$", l, re.I)
        if m and _CO_WORDS.search(m.group(1)):
            return m.group(1).strip(" .")
    close = None
    for k in range(len(tail) - 1, max(-1, len(tail) - 14), -1):
        if re.match(r"^(regards|thanks|best|yours|sincerely|warm|cheers|thanking)", tail[k], re.I) or re.search(r"\bregards\b", tail[k], re.I):
            close = k
            break
    if close is None:
        return None
    titles = re.compile(r"\b(manager|engineer|head|director|sales|accounts?|executive|officer|lead|president|vp|gm|commercial|"
                        r"marketing|signatory|proprietor|partner|ceo|md|owner|regional|senior|sr\.?)\b", re.I)
    for l in tail[close + 1:]:
        parts = [p.strip() for p in re.split(r"[,|]", l)]
        for p in parts:
            if _CO_WORDS.search(p) and len(p.split()) <= 6 and not re.search(r"@|\d{3,}|:", p) and not titles.search(p):
                return p.strip(" .")
    m = re.search(r"\bregards,?\s*(.+)$", tail[close], re.I)
    if m:
        for p in re.split(r"[,|]", m.group(1)):
            p = p.strip()
            if _CO_WORDS.search(p) and not titles.search(p) and len(p.split()) <= 6:
                return p.strip(" .")
    return None


def _domain(text: str) -> str | None:
    m = re.search(r"^from:.*?@([a-z0-9.\-]+)", text, re.I | re.M)
    if not m:
        return None
    host = m.group(1).lower()
    first = host.split(".")[0]
    return None if first in GENERIC_MAIL else first


def _refs(text: str) -> set[str]:
    out = set()
    for m in re.finditer(r"\b[A-Z][A-Z0-9]{1,8}(?:[/\-][A-Z0-9]{1,10}){2,7}\b", text):
        r = m.group(0)
        if sum(c.isdigit() for c in r) >= 3:
            out.add(re.sub(r"[-/](REV|ADD|R|A)\d+$", "", r, flags=re.I))
    return out


def _label(text: str) -> str:
    head = " ".join(text.splitlines()[:8])
    m = re.search(r"\b(rev(?:ision)?|add(?:endum)?|amendment|r)[\s\-]*(\d+)\b", head, re.I)
    if m:
        kind = m.group(1).lower()
        kind = "rev" if kind.startswith(("rev", "r", "amend")) else "add"
        return f"{kind}{m.group(2)}"
    return ""


def load(folder: str | Path) -> list[Doc]:
    folder = Path(folder)
    docs: list[Doc] = []
    # posix paths and a case-sensitive sort: identical document ids and prompts on Windows, macOS and Linux
    files = sorted((p for p in folder.rglob("*") if p.is_file() and not p.name.startswith(".") and p.name.lower() not in {"gold.json"}),
                   key=lambda p: p.relative_to(folder).as_posix())
    for i, p in enumerate(files):
        raw = read_file(p)
        if raw is None or not raw.strip():
            continue
        text, n = repair_ocr(raw)
        docs.append(Doc(id=f"D{i + 1:02d}", path=p.relative_to(folder).as_posix(), raw=raw, text=text, ocr_repairs=n))
    return docs


def classify(docs: list[Doc]) -> None:
    for d in docs:
        c = classify_csv(d.text) if "," in d.text.splitlines()[0] else None
        if c:
            d.kind = c
            continue
        d.date = doc_date(d.text)
        d.units = segment(d.text)
        head = "\n".join(d.text.splitlines()[:12])
        if re.search(_CORR_CUES, head, re.I) and not re.search(r"(response|reply|respond\w*)\s+to\s+corrigendum|re:\s", head, re.I) and not re.search(r"^from:", head, re.I | re.M):
            d.kind = "corrigendum"
            continue
        rfq_s = score(_RFQ_CUES, d.text)
        off_s = score(_OFFER_CUES, d.text)
        if re.search(r"request\s+for\s+quotation|\benquiry\b|\brfq\b\s*(no|ref)?[:.]|procurement\s+circular|please\s+quote\s+for", head, re.I) and not re.search(r"\b(our|your)\s+(rfq|enquiry)\b|\bre:\s", head, re.I):
            rfq_s += 3
        d.kind = "rfq_candidate" if rfq_s >= off_s + 2 else "offer"
    cands = [d for d in docs if d.kind == "rfq_candidate"]
    if cands:
        best = max(cands, key=lambda d: (score(_RFQ_CUES, d.text), len(d.text)))
        for d in cands:
            d.kind = "rfq" if d is best else "offer"


def identify(docs: list[Doc], buyer_tokens: set[str], rfq_refs: set[str]) -> None:
    for d in docs:
        if d.kind != "offer":
            continue
        lines = d.raw.splitlines()
        d.domain = _domain(d.raw)
        lab = re.search(r"^\s*(?:supplier|vendor|bidder|tenderer|company|firm|offered\s+by)\s*:\s*(.+?)\s*$", d.raw, re.I | re.M)
        names = [n for n in ((lab.group(1) if lab else None), _letterhead(lines), _signature(lines)) if n]
        names = [clean_name(n) for n in names]
        names = [n for n in names if n and not (set(tokens(n)) and set(tokens(n)) <= buyer_tokens)]
        if not names and d.domain is None:
            m = re.search(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,3})\s+(offers|quotes|is pleased)\b", d.raw)
            if m:
                names = [m.group(1)]
        if not names and d.domain:
            fm = re.search(r"^from:\s*\"?([^<\"\n]+?)\"?\s*<", d.raw, re.I | re.M)
            if fm and set(tokens(fm.group(1))) & {t for t in re.split(r"[-_]", d.domain)}:
                names = [fm.group(1).strip()]
        if names:
            d.entity = title(names[0])
        elif d.domain:
            d.entity = " ".join(w.capitalize() for w in re.split(r"[-_]", d.domain))
        keys = set()
        for n in names:
            keys |= set(tokens(n))
        if d.domain:
            keys |= {t for t in re.split(r"[-_]", d.domain) if len(t) > 2}
        d.entity_keys = keys
        d.refs = _refs(d.text) - rfq_refs
        d.revision_cue = bool(_REV_CUES.search("\n".join(d.text.splitlines()[:14]))) or bool(re.search(r"supersed", d.text, re.I))
        d.label = _label(d.text)


def group_suppliers(docs: list[Doc]) -> dict[str, list[Doc]]:
    """Union-find over offer documents. Edges: same non-generic mail domain,
    shared supplier reference code, or matching distinctive name tokens."""
    offers = [d for d in docs if d.kind == "offer"]
    parent = list(range(len(offers)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        parent[find(i)] = find(j)

    def first_tok(d):
        t = tokens(d.entity or "")
        return t[0] if t else None

    for i, a in enumerate(offers):
        for j in range(i + 1, len(offers)):
            b = offers[j]
            if a.domain and a.domain == b.domain:
                union(i, j); continue
            if a.refs & b.refs:
                union(i, j); continue
            fa, fb = first_tok(a), first_tok(b)
            if fa and fb and fa == fb and len(fa) > 2:
                union(i, j); continue
            ka, kb = a.entity_keys, b.entity_keys
            if ka and kb and (fa in kb or fb in ka) and len(ka & kb) >= 1:
                union(i, j); continue
    groups: dict[int, list[Doc]] = {}
    for i, d in enumerate(offers):
        groups.setdefault(find(i), []).append(d)
    out = {}
    for g in groups.values():
        g.sort(key=lambda d: (d.date or date.min, d.revision_cue, d.label))
        base = next((d for d in g if not d.revision_cue), g[0])
        g.remove(base)
        g.insert(0, base)
        name = base.entity or next((d.entity for d in g if d.entity), base.path)
        # prefer a letterhead/signature name over a domain-derived one
        for d in g:
            if d.entity and not d.domain:
                name = d.entity
                break
        if base.domain and name.lower() == " ".join(re.split(r"[-_]", base.domain)).lower():
            for d in g:
                if d.entity and d.entity.lower() != name.lower():
                    name = d.entity
                    break
        while name in out:
            name += "*"
        out[name] = g
    return out
