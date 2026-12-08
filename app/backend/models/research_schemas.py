"""Pydantic request/response schemas for the research REST API.

Wrappers around the internal src.research.models dataclasses. The internal
types stay dataclasses (no Pydantic overhead in the pipeline hot path);
these schemas are the API boundary types.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


# Mirror the Literal types from src/research/models.py
HoldingStatus = Literal["holding", "watching", "considering_buy", "considering_short"]
RiskTolerance = Literal["conservative", "moderate", "aggressive"]
ReportGoal = Literal["new_entry", "hold_review", "exit_decision", "general_research"]
Direction = Literal["long", "short", "stand_aside"]
SampleQuality = Literal["strong", "moderate", "weak", "insufficient"]


class ResearchRunRequest(BaseModel):
    """POST /research/run body. Defaults mirror the CLI's defaults so
    on-demand callers can fire-and-forget with just a ticker."""

    ticker: str
    holding_status: HoldingStatus = "watching"
    target_position_pct: float = Field(default=0.05, ge=0.0, le=1.0)
    risk_tolerance: RiskTolerance = "moderate"
    report_goal: ReportGoal = "general_research"
    use_personas: bool = False

    @field_validator("ticker")
    @classmethod
    def _uppercase_ticker(cls, v: str) -> str:
        return v.strip().upper()


class TradePlanPayload(BaseModel):
    """API mirror of src.research.models.TradePlan."""

    direction: Direction
    entry_price: float | None
    target_price: float | None
    stop_price: float | None
    horizon_days: int = Field(ge=0)
    sizing_pct: float = Field(ge=0.0, le=1.0)
    confidence: int = Field(ge=0, le=100)
    rationale: str


class BacktestSummaryPayload(BaseModel):
    """API mirror of src.research.models.BacktestSummary."""

    matches_found: int = Field(ge=0)
    win_rate: float | None
    avg_pnl_pct: float | None
    max_drawdown_pct: float | None
    avg_holding_days: float | None
    sample_quality: SampleQuality
    caveat: str | None


class ResearchReportSummary(BaseModel):
    """List-mode response - one row per report, no body content."""

    model_config = ConfigDict(from_attributes=True)

    can_draft_strategy: bool = False
    can_ai_draft_strategy: bool = False
    can_ai_draft_scanner: bool = False
    id: int
    ticker: str
    scan_date: str
    created_at: datetime
    use_personas: bool
    duration_seconds: float | None


class ResearchReportDetail(BaseModel):
    """Full report including markdown body, plan, and backtest. The
    rendered_html field is fetched separately via /reports/{id}/html
    to keep the JSON response light when the consumer only wants the
    structured data."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    ticker: str
    scan_date: str
    created_at: datetime
    use_personas: bool
    persona_assignments: dict | None
    report_markdown: str
    duration_seconds: float | None
    plan: TradePlanPayload
    backtest: BacktestSummaryPayload


# ===========================================================================
# Phase 4 — Analyze (SOP) endpoint schemas
# ===========================================================================

from typing import Literal as _Literal

_Objective = _Literal[
    "target_price", "short_term", "medium_term", "long_term",
    "earnings_review", "general_research",
]
_RiskBand = _Literal["conservative", "balanced", "aggressive"]


class AnalyzeConfig(BaseModel):
    """Reusable analysis settings, also persisted in scheduled snapshots."""
    objective: _Objective = "general_research"
    position_budget_usd: float | None = Field(default=None, ge=0.0)
    already_holds: bool = False
    cost_basis_usd: float | None = Field(default=None, ge=0.0)
    risk_tolerance: _RiskBand = "balanced"
    use_personas: bool = False
    debate_rounds: int = Field(
        default=1,
        ge=1,
        le=5,
        description=(
            "Number of debate rounds (two independent statements per round, "
            "then one verdict). Used when use_personas=True. Default 1."
        ),
    )
    included_sections: list[str] | None = Field(
        default=None,
        min_length=1,
        description="If null, all sections run. An explicit list must contain at least one valid section.",
    )
    persona_overrides: dict[str, str] | None = Field(
        default=None,
        description=(
            "Phase 5D — explicit persona pin per section. Sections absent "
            "from the dict fall through to the router or objective mode."
        ),
    )
    report_language: Literal["en", "zh"] = Field(
        default="en",
        description=(
            "Phase 7 i18n — output language for the generated report. "
            "'en' (default) keeps Phase 4-6 English behavior; 'zh' prepends "
            "a respond-in-中文 instruction to every section LLM prompt."
        ),
    )
    market: Literal["us", "cn"] = Field(
        default="us",
        description=(
            "Phase 8 — which market the ticker belongs to. 'us' (default) "
            "uses SPY + SPDR sector ETFs as benchmarks. 'cn' swaps to "
            "000300.SH (沪深300) + SW1 (申万一级) sector indices."
        ),
    )

    @field_validator("included_sections")
    @classmethod
    def _known_sections(cls, value):
        from src.research.models import SECTION_ORDER
        if value is not None and set(value) - set(SECTION_ORDER):
            raise ValueError("Unknown analysis section")
        return value


class AnalyzeRunRequest(AnalyzeConfig):
    """POST /research/analyze body."""
    resume_run_id: str | None = None
    force_rerun: bool = False
    source_scan_result_id: (
        Annotated[int, Field(gt=0, strict=True)] |
        Annotated[str, Field(pattern=r"^[a-fA-F0-9]{24}$", strict=True)] | None
    ) = None
    ticker: str

    @field_validator("ticker")
    @classmethod
    def _uppercase_ticker(cls, v: str) -> str:
        return v.strip().upper()


class SectionPayloadAPI(BaseModel):
    """API mirror of SectionPayload (just the bits we expose to consumers)."""
    name: str
    markdown: str
    structured: dict | list | None = None
    skipped: bool
    persona_used: str | None = None
    skip_reason: str | None = None


class BacktestVerdictAPI(BaseModel):
    """API mirror of BacktestVerdict."""
    signal: str
    window_start: str
    window_end: str
    n_signals: int
    win_rate_20d: float | None
    avg_return_20d: float | None
    t_stat: float | None
    significant: bool
    verdict: str


class VerdictPayload(BaseModel):
    """The impatient-reader takeaway, lifted from the executive_summary
    section: a 5-level call + 0-100 confidence + one-line rationale.

    ``stock_score`` is the conviction / setup-quality score (deterministic
    weighted total from the conviction section), surfaced as the headline
    number on the verdict card. ``confidence_score`` (how confident the LLM
    is in the recommendation) is kept for old clients / reports that lack a
    conviction section."""
    recommendation: Literal["strong_buy", "buy", "hold", "sell", "strong_sell"]
    confidence_score: int = Field(ge=0, le=100)
    stock_score: int | None = Field(default=None, ge=0, le=100)
    one_liner: str = ""


class AnalyzeReportDetail(BaseModel):
    source_scan_result_id: int | None = None
    source_scan_evidence: dict | None = None
    analysis_market_evidence: dict | None = None
    analysis_run_id: str | None = None
    analysis_status: str | None = None
    storage_status: str | None = None
    mongo_report_id: str | None = None
    reused: bool = False
    usage: dict = Field(default_factory=dict)
    """Response from POST /research/analyze and GET /research/reports/{id}/analyze."""
    model_config = ConfigDict(from_attributes=True)

    can_draft_strategy: bool = False
    can_ai_draft_strategy: bool = False
    can_ai_draft_scanner: bool = False
    id: int
    ticker: str
    scan_date: str
    created_at: datetime
    duration_seconds: float | None

    objective: _Objective
    position_budget_usd: float | None
    already_holds: bool
    cost_basis_usd: float | None
    risk_tolerance: _RiskBand
    use_personas: bool
    persona_assignments: dict | None = None

    sections: dict[str, SectionPayloadAPI]
    backtest: BacktestVerdictAPI | None
    verdict: VerdictPayload | None = None
