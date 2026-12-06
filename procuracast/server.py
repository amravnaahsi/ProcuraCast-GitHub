"""MCP server for the ProcuraCast specialist suite (compliance, bid leveling, delivery risk).

Run: python -m procuracast.server   (stdio transport)

Tools
- level_bids_documents: pass the documents themselves (works across machines).
- level_bids_folder: pass a folder path on this machine; restricted to
  PROCURACAST_INBOX when that variable is set.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from .level import run
from .report import render
from .compliance import review as compliance_review
from .risk import assess as assess_risk
from .schema import Document, LevelingResult
from .suite import review_package

server = FastMCP("procuracast", log_level="WARNING")


def _finish(res: dict, include_report: bool) -> LevelingResult:
    if include_report:
        res["report_markdown"] = render(res)
    return LevelingResult.model_validate(res)


@server.tool()
def level_bids_documents(documents: list[Document], reader: str = "ai", include_report: bool = True) -> LevelingResult:
    """Level supplier bids against the buyer's RFQ and recommend an award or the
    one question that decides it. Pass every document in the package: the RFQ,
    each bid, later revisions or clarifications, and schedule.csv if there is one.
    File names do not matter. reader='ai' (default): Gemini reads, Python verifies
    every quote and number and decides (needs GEMINI_API_KEY or a recording; falls back
    to rules otherwise). reader='rules': offline rules engine only."""
    if reader not in ("ai", "rules", "dual"):
        raise ValueError("reader must be 'ai', 'rules' or 'dual'")
    with tempfile.TemporaryDirectory() as d:
        for i, doc in enumerate(documents):
            name = Path(doc.name).name or f"doc_{i}.txt"
            p = Path(d) / f"{i:02d}_{name}"
            if p.suffix.lower() not in (".txt", ".md", ".csv", ".eml"):
                p = p.with_suffix(p.suffix + ".txt")
            p.write_text(doc.text, encoding="utf-8")
        res = _level(d, reader)
        res["packet"] = "inline documents"
        return _finish(res, include_report)


@server.tool()
def level_bids_folder(folder: str, reader: str = "ai", include_report: bool = True) -> LevelingResult:
    """Level the procurement package in a folder on this machine (RFQ, bids,
    revisions, schedule.csv; any file names, text/Markdown/CSV/PDF/DOCX)."""
    return _finish(_level(_folder(folder), reader), include_report)


def _folder(folder: str) -> Path:
    path = Path(folder).expanduser().resolve(strict=True)
    inbox = os.environ.get("PROCURACAST_INBOX")
    if inbox and not path.is_relative_to(Path(inbox).expanduser().resolve()):
        raise ValueError("folder is outside PROCURACAST_INBOX")
    if not path.is_dir():
        raise ValueError("not a folder")
    return path


def _level(folder, reader: str) -> dict:
    if reader == "ai":
        from .ai_reader import run_ai
        return run_ai(folder)
    return run(folder, reader=reader)


def _tmp_packet(documents: list[Document], d: str) -> None:
    for i, doc in enumerate(documents):
        name = Path(doc.name).name or f"doc_{i}.txt"
        p = Path(d) / f"{i:02d}_{name}"
        if p.suffix.lower() not in (".txt", ".md", ".csv", ".eml"):
            p = p.with_suffix(p.suffix + ".txt")
        p.write_text(doc.text, encoding="utf-8")


@server.tool()
def check_compliance_documents(documents: list[Document]) -> dict:
    """Specification and submittal compliance. Pass the specification or RFQ and every supplier
    offer, datasheet or submittal. Returns, per supplier and per requirement: complies / deviates /
    missing / unverifiable, with quotes from both documents, Python-verified numbers and units,
    a confidence per finding, and the questions to send. Needs GEMINI_API_KEY (or a recording)."""
    with tempfile.TemporaryDirectory() as d:
        _tmp_packet(documents, d)
        res = compliance_review(d)
        res["packet"] = "inline documents"
        return res


@server.tool()
def assess_delivery_risk_documents(documents: list[Document], leveling: dict | None = None) -> dict:
    """Schedule and delivery risk with lead-time ranges. Pass the package documents including
    history.csv (past promised vs actual days) and schedule.csv. Optionally pass a bid-leveling
    result to reuse its suppliers and promised days. Returns P50/P80/P90 arrival, probability of
    missing the site target with a 90% interval, expected delay cost, drivers, actions and cited
    history rows. Advisory: it never changes the contractual award."""
    with tempfile.TemporaryDirectory() as d:
        _tmp_packet(documents, d)
        res = assess_risk(d, leveling=leveling)
        res["packet"] = "inline documents"
        return res


@server.tool()
def review_package_documents(documents: list[Document], reader: str = "ai") -> dict:
    """The whole suite in order: compliance -> bid leveling of eligible bids -> delivery risk ->
    award brief. Pass every document of the package. reader='ai' (Gemini reads, Python verifies;
    falls back to rules without a key) or 'rules' (offline)."""
    with tempfile.TemporaryDirectory() as d:
        _tmp_packet(documents, d)
        res = review_package(d, reader=reader)
        res["packet"] = "inline documents"
        return res


@server.tool()
def check_compliance_folder(folder: str) -> dict:
    """Specification and submittal compliance for a package folder on this machine (see
    check_compliance_documents)."""
    return compliance_review(_folder(folder))


@server.tool()
def assess_delivery_risk_folder(folder: str, leveling: dict | None = None) -> dict:
    """Schedule and delivery risk for a package folder on this machine (see
    assess_delivery_risk_documents)."""
    return assess_risk(_folder(folder), leveling=leveling)


@server.tool()
def review_package_folder(folder: str, reader: str = "ai") -> dict:
    """The whole suite on a package folder on this machine: compliance -> bid leveling of
    eligible bids -> delivery risk -> award brief, each step's output feeding the next."""
    return review_package(_folder(folder), reader=reader)


def main():
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
