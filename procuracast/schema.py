"""Shared data formats. Every specialist in the suite reads and writes these
shapes, so one specialist's output can be another's input."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Evidence(BaseModel):
    doc: str = Field(description="document id within the packet")
    file: str = Field(description="file path as supplied")
    lines: list[int] = Field(description="first and last line, 1-based")
    quote: str = Field(description="verbatim source text")


class Fact(BaseModel):
    value: float | int | None
    confidence: float = Field(ge=0, le=1, description="evidence score: agreement and clarity of the cited statements, not a calibrated probability")
    evidence: list[Evidence]
    note: str = ""


class ScopeItem(BaseModel):
    item: str
    description: str
    status: Literal["included", "excluded", "ambiguous", "not stated"]
    adder: float | int
    charged: float | int | list[float | int] = Field(description="amount added; [low, high] when unresolved")
    confidence: float
    evidence: list[Evidence]


class Landed(BaseModel):
    point: float | int | None = Field(description="landed cost; null when it depends on an open question")
    low: float | int | None
    high: float | int | None = Field(description="null means unbounded (e.g. a withdrawn price)")


class BidResult(BaseModel):
    supplier: str
    documents: list[str]
    base_price: Fact
    partial_price: dict | None
    arrival_day: Fact
    delay_charge: float | int | None
    scope: list[ScopeItem]
    landed_cost: Landed
    conditional_offers_ignored: list[dict]
    arithmetic_corrections: list[str]
    flags: list[str]


class Question(BaseModel):
    to: str
    question: str
    why: str = ""
    break_even: float | None = None
    item: str | None = None
    evidence: list[Evidence] = []


class Recommendation(BaseModel):
    supplier: str
    landed_cost: float | int | None
    currency: str
    runner_up: str | None
    margin: float | int | None
    confidence: float | None


class Handoff(BaseModel):
    required: bool
    reason: str | None


class RunInfo(BaseModel):
    engine: str
    model: str | None
    llm_calls: int
    cost_usd: float
    seconds: float


class LevelingResult(BaseModel):
    schema_: str = Field(alias="schema")
    packet: str
    status: Literal["award", "clarify", "review"] = Field(description="award: recommend; clarify: ask the listed questions; review: a person must check")
    recommendation: Recommendation | None
    confidence: float | None
    handoff: Handoff
    questions: list[Question]
    requirements: dict
    bids: list[BidResult]
    ranking: list[dict]
    documents: list[dict]
    run: RunInfo
    crosscheck: dict | None = None
    report_markdown: str | None = None

    model_config = {"populate_by_name": True}


class Document(BaseModel):
    name: str = Field(description="file name; any name works, content decides the role")
    text: str = Field(description="full text of the document")
