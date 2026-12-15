"""Typed outputs for the planner and the report writer, plus the number verifier."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class HypothesisSpec(BaseModel):
    claim: str = Field(description="The hypothesis restated as one testable claim")
    metrics: list[str] = Field(description="Approved metric names this test relies on")
    segments: list[str] = Field(description="Segments to split by, for example customer_type or device")
    time_window: str = Field(description="Time window to analyse")
    success_test: str = Field(description="What result would support the claim")
    sources_needed: list[str] = Field(description="Subset of: usage, orders, tickets, calls, feedback")
    ambiguities: list[str] = Field(default_factory=list, description="Open questions for the PM, if any")
    kind: Literal["hypothesis", "question"] = Field(
        default="hypothesis", description="hypothesis: a claim to test. question: a request for a number, table or comparison.")
    undefined_terms: list[str] = Field(
        default_factory=list, description="Business metrics or KPIs the input names that are not in the approved metrics list")


class Claim(BaseModel):
    text: str = Field(description="One sentence that states the fact")
    value: float | None = Field(default=None, description="The key number in the sentence, exactly as in the cited query")
    query_id: str = Field(description="Id of the evidence (Q, C, P, U, T or V)")


class EvidenceSection(BaseModel):
    source: Literal["usage", "orders", "tickets", "calls", "feedback", "computed"]
    title: str
    claims: list[Claim]


class Range3(BaseModel):
    low: float
    base: float
    high: float


class Sizing(BaseModel):
    can_size: bool = Field(description="False when the data cannot support a size estimate")
    reason: str = Field(default="", description="Why it cannot be sized, or the method in one sentence")
    unit_orders: Range3 | None = Field(default=None, description="Lost orders over the data period")
    unit_revenue: Range3 | None = Field(default=None, description="Revenue at stake in USD over the data period")
    formula: str = Field(default="", description="Plain-language formula")
    assumptions: list[str] = Field(default_factory=list)
    claims: list[Claim] = Field(default_factory=list, description="Each sizing number with its P id")


class TriangulationRow(BaseModel):
    source: str
    signal: str
    stance: Literal["supports", "partly supports", "silent", "contradicts"]


class Recommendation(BaseModel):
    title: str
    impact: str
    effort: str = Field(description="Effort estimate, labelled as an estimate")
    risks: str
    validation: str = Field(description="Experiment or check to run next")


class Report(BaseModel):
    verdict: Literal["Supported", "Partially supported", "Not supported", "Inconclusive", "Answered", "Cannot answer"]
    confidence: Literal["High", "Medium", "Low"]
    confidence_reasons: list[str]
    headline: str
    recommendation_summary: str
    hypothesis_as_understood: str
    sizing: Sizing
    evidence: list[EvidenceSection]
    triangulation: list[TriangulationRow]
    recommendations: list[Recommendation]
    limitations: list[str]


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(0.011, 0.005 * max(abs(a), abs(b)))


def number_in(value: float, numbers: list[float]) -> bool:
    for n in numbers:
        if _close(value, n) or _close(value, n * 100) or _close(value * 100, n):
            return True
    return False


def verify_report(report: dict, queries: dict[str, dict]) -> dict:
    """Deterministic guardrail: every claim cites a real query, and its number appears in that result."""
    claims: list[dict] = []
    for sec in report.get("evidence", []):
        claims += [dict(c, section=sec.get("title", "")) for c in sec.get("claims", [])]
    claims += [dict(c, section="Sizing") for c in (report.get("sizing") or {}).get("claims", [])]
    bad = []
    for c in claims:
        q = queries.get(c.get("query_id", ""))
        if not q:
            bad.append({**c, "problem": "cites an id that does not exist"})
            continue
        if q.get("error"):
            bad.append({**c, "problem": "cites a failed query"})
            continue
        v = c.get("value")
        if v is not None and not number_in(float(v), q.get("numbers", [])):
            bad.append({**c, "problem": "number not found in the cited result"})
    total = len(claims)
    return {
        "total_claims": total,
        "verified": total - len(bad),
        "unverified": bad,
        "coverage": round((total - len(bad)) / total, 3) if total else 0.0,
        "passed": total > 0 and not bad,
    }
