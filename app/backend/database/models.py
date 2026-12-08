import sqlalchemy as sa
from sqlalchemy import Column, Integer, Float, String, DateTime, Text, Boolean, JSON, ForeignKey, Index, UniqueConstraint, BigInteger, Date, Numeric
from sqlalchemy.orm import deferred, relationship
from sqlalchemy.sql import func, text
from .connection import Base


class ApiKey(Base):
    """Table to store API keys for various services"""

    __tablename__ = "api_keys"

    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # API key details
    provider = Column(String(100), nullable=False, index=True)  # e.g., "ANTHROPIC_API_KEY"
    key_value = Column(Text, nullable=False)  # The actual API key (encrypted in production)
    is_active = Column(Boolean, default=True)  # Enable/disable without deletion

    # Optional metadata
    description = Column(Text, nullable=True)  # Human-readable description
    last_used = Column(DateTime(timezone=True), nullable=True)  # Track usage

    user_id = Column(BigInteger().with_variant(Integer(), "sqlite"), ForeignKey("users.id"), nullable=False, index=True)

    __table_args__ = (UniqueConstraint("user_id", "provider", name="uq_api_key_user_provider"),)


class ReportRecipient(Base):
    """Extra email addresses a user binds to receive their reports.

    Each must be verified (the user clicks an emailed link) before it receives
    reports. Capped at 3 per user in the route layer. Scoped by user_id like
    every other owned table. Created lazily via Base.metadata.create_all — this
    table has no alembic migration (create_all is the schema source of truth)."""

    __tablename__ = "report_recipients"

    id = Column(BigInteger().with_variant(Integer(), "sqlite"), primary_key=True, index=True)
    user_id = Column(BigInteger().with_variant(Integer(), "sqlite"), ForeignKey("users.id"), nullable=False, index=True)
    email = Column(String(320), nullable=False)
    is_verified = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (UniqueConstraint("user_id", "email", name="uq_report_recipient_user_email"),)


class ReportSchedule(Base):
    """A user's scheduled auto-analyze: run the SOP for a list of tickers on a
    cron and email each rendered report to the user's verified recipients.

    Created by create_all (no migration). The cron is (un)registered with the
    APScheduler-backed SchedulerService as rows are created / toggled / deleted.
    Scoped by user_id like every other owned table."""

    __tablename__ = "report_schedules"

    id = Column(BigInteger().with_variant(Integer(), "sqlite"), primary_key=True, index=True)
    user_id = Column(BigInteger().with_variant(Integer(), "sqlite"), ForeignKey("users.id"), nullable=False, index=True)
    tickers = Column(JSON, nullable=False, default=list)  # list[str]
    analysis_config = Column(JSON, nullable=True)  # frozen Analyze settings; null = legacy defaults
    cron_expr = Column(String(120), nullable=False)  # interpreted in user timezone
    report_language = Column(String(4), nullable=False, default="en")  # "en" | "zh"
    is_enabled = Column(Boolean, nullable=False, default=True)
    last_run_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ScannerConfig(Base):
    """Saved configuration for the daily market scanner."""

    __tablename__ = "scanner_configs"

    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    name = Column(String(200), nullable=False)
    # 'sp500' | 'russell3000' | 'all_us' | 'custom'
    universe_kind = Column(String(50), nullable=False)
    # Only populated when universe_kind == 'custom'
    universe_tickers = Column(JSON, nullable=True)

    # 5-field cron expression in America/New_York; validated by APScheduler at save time
    cron_expr = Column(String(100), nullable=False, default="0 21 * * 1-5")
    is_enabled = Column(Boolean, nullable=False, default=True)
    top_n = Column(Integer, nullable=False, default=20)

    # Scoring weights override; null means use defaults from v2/scanner/scoring.py
    weights = Column(JSON, nullable=True)

    # Phase 5C — when universe_kind == 'watchlist', points at the UserWatchlist
    # row whose ``tickers`` list becomes the scan universe. Null for non-watchlist
    # kinds (sp500/nasdaq100/custom/etc.).
    user_watchlist_id = Column(
        Integer,
        ForeignKey("user_watchlists.id", ondelete="SET NULL", name="fk_scanner_configs_user_watchlist"),
        nullable=True,
        index=True,
    )

    # Phase 5E — when > 0, the scanner runs full SOP analysis on the top-N
    # watchlist entries after each scan completes and emits ONE bundled email
    # with all reports. 0 = disabled (default; the legacy behavior).
    auto_sop_top_n = Column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    # Phase 5E — whether the auto-SOP follow-up routes sections through the
    # persona router (more LLM calls, richer reports) or runs objective.
    auto_sop_use_personas = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default=sa.false(),
    )
    # When True, email the watchlist ticker list to the user's verified report
    # recipients after a scan completes. Delivery wiring is a later task.
    email_watchlist = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    # When True, also email the auto-SOP reports to those recipients.
    email_reports = Column(Boolean, nullable=False, default=False, server_default=sa.false())

    archived_at = Column(DateTime(timezone=True), nullable=True)
    user_id = Column(BigInteger().with_variant(Integer(), "sqlite"), ForeignKey("users.id"), nullable=False, index=True)


class UniverseSnapshot(Base):
    """Resolved selection or execution universe, kept independently of its mutable Watchlist."""

    __tablename__ = "universe_snapshots"

    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger().with_variant(Integer(), "sqlite"), ForeignKey("users.id"), nullable=False, index=True)
    origin = Column(String(20), nullable=False)
    market = Column(String(12), nullable=False)
    tickers = Column(JSON, nullable=False)
    filters = Column(JSON, nullable=True)
    filter_version = Column(String(32), nullable=True)
    screener_snapshot_date = Column(Date, nullable=True)
    selected_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    source_watchlist_id = Column(Integer, ForeignKey("user_watchlists.id", ondelete="SET NULL"), index=True)
    source_snapshot_id = Column(Integer, ForeignKey("universe_snapshots.id"), index=True)


class ScanRun(Base):
    """A single execution of the scanner against a configured universe."""

    __tablename__ = "scan_runs"

    id = Column(Integer, primary_key=True, index=True)
    config_id = Column(Integer, ForeignKey("scanner_configs.id"), nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # PENDING -> RUNNING -> COMPLETE | ERROR
    status = Column(String(50), nullable=False, default="PENDING")
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    universe_snapshot_id = Column(Integer, ForeignKey("universe_snapshots.id", name="fk_run_universe"), index=True)
    detector_config = deferred(Column(JSON, nullable=True))
    outcomes = deferred(Column(JSON, nullable=True))
    universe_size = Column(Integer, nullable=True)
    error_message = Column(Text, nullable=True)


class WatchlistEntry(Base):
    """One ranked ticker produced by a ScanRun."""

    __tablename__ = "watchlist_entries"

    id = Column(Integer, primary_key=True, index=True)
    scan_run_id = Column(Integer, ForeignKey("scan_runs.id"), nullable=False, index=True)
    ticker = Column(String(20), nullable=False, index=True)

    composite_score = Column(Float, nullable=False)
    # 'bullish' | 'bearish' | 'neutral'
    direction = Column(String(20), nullable=False, default="neutral")
    event_score = Column(Float, nullable=False, default=0.0)
    quant_score = Column(Float, nullable=True)
    # Raw max |severity_z| pre-clip — tiebreaker when composite_score = 100.
    event_severity = Column(Float, nullable=False, default=0.0)

    # list of EventTrigger dicts (detector, severity_z, direction, reason, components, asof_date)
    triggers = Column(JSON, nullable=False, default=list)
    rank = Column(Integer, nullable=False)


class AnalystTargetSnapshot(Base):
    """Daily snapshot of analyst price-target consensus per ticker.

    Written by ``ScannerService`` at the start of each scan (one row per
    ``(ticker, asof_date)``; subsequent scans on the same day upsert).
    Read back by ``TargetPriceChangeDetector`` to compute N-day target
    drift — the signal that yfinance's static ``analyst_price_targets``
    can't express by itself.

    Storing the full mean/median/high/low spread gives the detector
    freedom to switch which point statistic it z-scores against; v1 uses
    ``target_median``.
    """

    __tablename__ = "analyst_target_snapshots"

    id = Column(Integer, primary_key=True, index=True)
    ticker = Column(String(20), nullable=False, index=True)
    # ISO YYYY-MM-DD; one snapshot per ticker per day (enforced below).
    asof_date = Column(String(10), nullable=False, index=True)

    target_mean = Column(Float, nullable=True)
    target_median = Column(Float, nullable=True)
    target_high = Column(Float, nullable=True)
    target_low = Column(Float, nullable=True)
    current_price = Column(Float, nullable=True)
    n_analysts = Column(Integer, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (UniqueConstraint("ticker", "asof_date", name="uq_target_snapshot_ticker_date"),)


class PipelineRun(Base):
    """One end-to-end scanner→agent pipeline execution.

    Created in ``PENDING`` by ``POST /pipeline/run``; the background task
    flips it to ``RUNNING`` then ``COMPLETE`` / ``ERROR``. JSON blobs hold
    the full watchlist + per-agent signals + final portfolio_manager
    decisions so the detail UI can render without re-running anything.
    """

    __tablename__ = "pipeline_runs"

    # UUID hex (not autoincrement) so we can return the run_id to the
    # client BEFORE the DB row is inserted (background task creates it).
    id = Column(String(32), primary_key=True, index=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    # ISO YYYY-MM-DD; the trading-day the scanner replayed against.
    scan_date = Column(String(10), nullable=False, index=True)

    # "balanced" | "value" | "growth" | "quick" | "custom"
    template = Column(String(50), nullable=False)
    # list[str] of analyst keys actually run for this pipeline.
    selected_analysts = Column(JSON, nullable=False)
    top_n = Column(Integer, nullable=False)
    universe = Column(String(50), nullable=False)

    # PENDING -> RUNNING -> COMPLETE | ERROR
    status = Column(String(50), nullable=False, default="PENDING", index=True)
    error = Column(Text, nullable=True)

    # JSON blobs — see v2.pipeline.orchestrator.PipelineResult shape.
    # Stored as JSON columns rather than a normalized schema because v1
    # query patterns are "fetch run by id" + "list recent runs"; no
    # cross-run aggregation needed yet.
    watchlist_json = Column(JSON, nullable=True)  # list[ScoredEntry.model_dump()]
    agent_decisions_json = Column(JSON, nullable=True)  # portfolio_manager output
    analyst_signals_json = Column(JSON, nullable=True)  # per-agent per-ticker signals
    duration_seconds = Column(Float, nullable=True)

    user_id = Column(BigInteger().with_variant(Integer(), "sqlite"), ForeignKey("users.id"), nullable=False, index=True)


class PipelineSchedule(Base):
    """Per-user config for the daily pipeline cron job.

    Wave 4 tenancy: this was a single-row id=1 singleton; it is now one row
    per user (``user_id`` FK). The route creates each user's row lazily on
    first ``GET /pipeline/schedule`` and the cron uses the seed owner's row.
    Keeping it as a table rather than a config file means we can hot-edit
    via the UI without redeploying.
    """

    __tablename__ = "pipeline_schedule"

    # Plain autoincrement PK. (Used to carry ``default=1`` for the singleton
    # convention — removed in Wave 4 so per-user rows don't all collide on
    # id=1. SQLite INTEGER PRIMARY KEY auto-increments natively; no DDL/
    # migration change is needed — the existing column already supports it.)
    id = Column(Integer, primary_key=True)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Opt-in switch — daily LLM cost is non-trivial, ship OFF by default
    # so the cron doesn't burn tokens on first install (plan §Top risks).
    enabled = Column(Boolean, nullable=False, default=False)

    # Pipeline parameters baked into the daily run.
    top_n = Column(Integer, nullable=False, default=5)
    template = Column(String(50), nullable=False, default="balanced")
    universe = Column(String(50), nullable=False, default="nasdaq100")
    model_name = Column(String(100), nullable=False, default="gpt-4.1")
    model_provider = Column(String(50), nullable=False, default="OpenAI")

    user_id = Column(BigInteger().with_variant(Integer(), "sqlite"), ForeignKey("users.id"), nullable=False, index=True)


class NotificationSubscription(Base):
    """One outbound notification target. Multiple rows per event_type are fine.

    ``channel`` discriminates how ``target`` is interpreted:
      * ``email``   → ``target`` is an email address sent via Resend API
      * ``webhook`` → ``target`` is an HTTPS URL POSTed by the WebhookHandler

    The dispatcher fans out the pipeline-completion event to every enabled
    row matching the event_type. Delivery attempts are recorded in
    ``NotificationDelivery`` for debugging.
    """

    __tablename__ = "notification_subscriptions"

    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    enabled = Column(Boolean, nullable=False, default=True, index=True)
    event_type = Column(String(50), nullable=False, default="pipeline.completed", index=True)
    channel = Column(String(20), nullable=False)  # 'email' | 'webhook'
    target = Column(String(500), nullable=False)
    label = Column(String(200), nullable=True)
    # Optional header value for webhook channel (e.g. "Bearer xxx" or
    # "X-Hub-Signature: ..."). Email channel ignores this.
    auth_header = Column(String(500), nullable=True)

    user_id = Column(BigInteger().with_variant(Integer(), "sqlite"), ForeignKey("users.id"), nullable=False, index=True)


class NotificationDelivery(Base):
    """Log of every dispatch attempt. Bounded by retention you set elsewhere.

    Keeping a full delivery audit lets the UI surface "this subscription
    silently failed" without users having to dig in server logs. We
    record both ok and error attempts so the absence of a row tells you
    the dispatcher never fired.
    """

    __tablename__ = "notification_deliveries"

    id = Column(Integer, primary_key=True, index=True)
    attempted_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    subscription_id = Column(
        Integer,
        ForeignKey("notification_subscriptions.id"),
        nullable=False,
        index=True,
    )
    run_id = Column(String(32), nullable=True, index=True)  # nullable for /test sends
    status = Column(String(10), nullable=False)  # 'ok' | 'error'
    http_code = Column(Integer, nullable=True)
    error_text = Column(Text, nullable=True)
    latency_ms = Column(Integer, nullable=True)


class ResearchReport(Base):
    """One per-ticker research run from src.research.pipeline.run_research.

    Lives alongside (not inside) PipelineRun — the research pipeline is a
    parallel A/B subsystem with its own state shape and its own daily cron.
    Cross-referencing is intentionally absent: each subsystem persists what
    its own pipeline produced.
    """

    __tablename__ = "research_reports"

    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    ticker = Column(String(20), nullable=False, index=True)
    scan_date = Column(String(10), nullable=False, index=True)  # YYYY-MM-DD

    # Serialized ResearchRequest dataclass (asdict)
    request_json = Column(JSON, nullable=False)

    # synthesizer output
    report_markdown = Column(Text, nullable=False)

    # final HTML payload (already rendered; served by GET /reports/{id}/html)
    rendered_html = Column(Text, nullable=False)

    # Phase 2 metadata: True when the run used the persona router. JSON
    # field stores the router's assignments dict (or null when objective).
    use_personas = Column(Boolean, nullable=False, default=False)
    persona_assignments_json = Column(JSON, nullable=True)

    # wall-clock seconds for the full run_research call
    duration_seconds = Column(Float, nullable=True)

    # Phase 4 — full SOP structured payload + AnalyzeRequest serialization
    source_scan_result_id = Column(Integer, ForeignKey("watchlist_entries.id", name="fk_report_scan_result", ondelete="SET NULL"), index=True)
    analyze_request_json = Column(JSON, nullable=True)
    sections_json = Column(JSON, nullable=True)

    user_id = Column(BigInteger().with_variant(Integer(), "sqlite"), ForeignKey("users.id"), nullable=False, index=True)

    __table_args__ = (Index("ix_research_reports_ticker_scan_date", "ticker", "scan_date"),)


class UserWatchlist(Base):
    """User-curated watchlist of tickers, shown in the left sidebar.

    Separate from ``WatchlistEntry`` (which is scanner output): this table
    holds named, hand-picked ticker lists the user maintains via the UI.
    """

    __tablename__ = "user_watchlists"

    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    name = Column(String(200), nullable=False, index=True)
    # list[str] of uppercased tickers; defaults to empty list
    latest_selection_id = Column(Integer, ForeignKey("universe_snapshots.id", name="fk_watchlist_selection",
                                                    use_alter=True), nullable=True)
    tickers = Column(JSON, nullable=False, default=list)

    user_id = Column(BigInteger().with_variant(Integer(), "sqlite"), ForeignKey("users.id"), nullable=False, index=True)

    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_user_watchlist_user_name"),)


class AnalyzeFlow(Base):
    """Saved AnalyzeFlow template — a named canvas layout the UI loads back.

    Phase 5D persists the React Flow canvas state for the Analyze panel.
    The canvas itself is visual scaffolding; what we persist is the
    *effective* configuration the orchestrator needs:

      * ``included_sections`` — list[str] of SECTION_ORDER names enabled
      * ``persona_overrides`` — dict[section_name -> persona_name] for
        sections the user explicitly pinned a persona on. Absent or None
        means defer to the router (when use_personas) or run objective.
      * ``use_personas`` — convenience toggle stored alongside; overrides
        still take precedence when set even if this is False.

    Intentionally NOT FK'd to ResearchReport: templates are reusable
    across runs and across tickers.
    """

    __tablename__ = "analyze_flows"

    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    name = Column(String(200), nullable=False, index=True)
    included_sections = Column(JSON, nullable=False, default=list)  # list[str]
    persona_overrides = Column(JSON, nullable=True)  # dict[section_name, persona_name]
    use_personas = Column(Boolean, nullable=False, default=False)
    debate_rounds = Column(Integer, nullable=False, default=1, server_default=text("1"))

    user_id = Column(BigInteger().with_variant(Integer(), "sqlite"), ForeignKey("users.id"), nullable=False, index=True)

    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_analyze_flow_user_name"),)


class ResearchTradePlan(Base):
    """One TradePlan + inlined BacktestSummary, 1-to-1 with ResearchReport.

    Inlined rather than two separate tables because the backtest result
    is always paired with the plan it replayed; no query patterns benefit
    from splitting. ON DELETE CASCADE so deleting a report cleans up the
    plan automatically.
    """

    __tablename__ = "research_trade_plans"

    id = Column(Integer, primary_key=True, index=True)
    report_id = Column(
        Integer,
        ForeignKey("research_reports.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    # ---- TradePlan fields ----
    # 'long' | 'short' | 'stand_aside'
    direction = Column(String(20), nullable=False)
    entry_price = Column(Float, nullable=True)  # null when stand_aside
    target_price = Column(Float, nullable=True)
    stop_price = Column(Float, nullable=True)
    horizon_days = Column(Integer, nullable=False, default=0)
    sizing_pct = Column(Float, nullable=False, default=0.0)
    confidence = Column(Integer, nullable=False, default=0)  # 0-100
    rationale = Column(Text, nullable=False, default="")

    # ---- BacktestSummary fields (inlined) ----
    backtest_matches_found = Column(Integer, nullable=False, default=0)
    backtest_win_rate = Column(Float, nullable=True)
    backtest_avg_pnl_pct = Column(Float, nullable=True)
    backtest_max_drawdown_pct = Column(Float, nullable=True)
    backtest_avg_holding_days = Column(Float, nullable=True)
    # 'strong' | 'moderate' | 'weak' | 'insufficient'
    backtest_sample_quality = Column(String(20), nullable=False, default="insufficient")
    backtest_caveat = Column(Text, nullable=True)


class Strategy(Base):
    """Phase 6: a saved StrategySpec. Spec lives in spec_json; version bumps
    every time user accepts an AI patch or manually edits."""

    __tablename__ = "strategies"

    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    name = Column(String(200), nullable=False, index=True)
    description = Column(Text, nullable=True)
    spec_json = Column(JSON, nullable=False)
    version = Column(Integer, nullable=False, default=1, server_default="1")

    user_id = Column(BigInteger().with_variant(Integer(), "sqlite"), ForeignKey("users.id"), nullable=False, index=True)

    # Historical identifiers survive deletion of the mutable report and scan result.
    source_report_id = Column(Integer, nullable=True)
    source_scan_result_id = Column(Integer, nullable=True)
    universe_snapshot_id = Column(Integer, ForeignKey("universe_snapshots.id"), nullable=True)
    draft_report_id = Column(Integer, ForeignKey("research_reports.id", ondelete="SET NULL"), unique=True)
    report_proposal_key = Column(String(60), unique=True)

    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_strategy_user_name"),)


class ConfirmedStrategyRevision(Base):
    """Append-only record of the exact settings approved for an Analyze backtest."""

    __tablename__ = "confirmed_strategy_revisions"
    id = Column(Integer, primary_key=True)
    strategy_id = Column(Integer, ForeignKey("strategies.id", ondelete="CASCADE"), nullable=False)
    version = Column(Integer, nullable=False)
    spec_json = Column(JSON, nullable=False)
    source_report_id = Column(Integer, nullable=False)
    source_scan_result_id = Column(Integer, nullable=True)
    universe_snapshot_id = Column(Integer, ForeignKey("universe_snapshots.id"), nullable=False)
    confirmed_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    __table_args__ = (UniqueConstraint("strategy_id", "version", name="uq_confirmed_strategy_version"),)


class LabChatMessage(Base):
    """Phase 6: one chat turn under a Strategy. AI proposals include a
    spec_patch_json + the resulting spec_snapshot_json if accepted."""

    __tablename__ = "lab_chat_messages"

    id = Column(Integer, primary_key=True, index=True)
    strategy_id = Column(
        Integer,
        ForeignKey("strategies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    role = Column(String(20), nullable=False)  # 'user' | 'assistant' | 'user_manual_edit'
    content = Column(Text, nullable=False)
    spec_snapshot_json = Column(JSON, nullable=True)  # spec AFTER accept
    spec_patch_json = Column(JSON, nullable=True)  # raw AI patch
    patch_accepted = Column(Boolean, nullable=True)  # null if N/A

    user_id = Column(BigInteger().with_variant(Integer(), "sqlite"), ForeignKey("users.id"), nullable=False, index=True)


class Backtest(Base):
    """Phase 6: one backtest run on a Strategy's spec snapshot."""

    __tablename__ = "backtests"

    id = Column(Integer, primary_key=True, index=True)
    strategy_id = Column(
        Integer,
        ForeignKey("strategies.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    spec_snapshot_json = Column(JSON, nullable=False)
    start_date = Column(String(10), nullable=False)
    end_date = Column(String(10), nullable=False)
    midpoint_date = Column(String(10), nullable=False)
    universe_size = Column(Integer, nullable=False)

    confirmed_revision_id = Column(Integer, ForeignKey("confirmed_strategy_revisions.id", ondelete="CASCADE"), unique=True)
    confirmed_revision = relationship("ConfirmedStrategyRevision")

    @property
    def confirmed_version(self):
        return self.confirmed_revision.version if self.confirmed_revision else None

    @property
    def source_report_id(self):
        return self.confirmed_revision.source_report_id if self.confirmed_revision else None

    @property
    def source_scan_result_id(self):
        return self.confirmed_revision.source_scan_result_id if self.confirmed_revision else None

    @property
    def universe_snapshot_id(self):
        return self.confirmed_revision.universe_snapshot_id if self.confirmed_revision else None

    # IS metrics
    is_total_return = Column(Float, nullable=True)
    is_cagr = Column(Float, nullable=True)
    is_sharpe = Column(Float, nullable=True)
    is_sortino = Column(Float, nullable=True)
    is_max_drawdown = Column(Float, nullable=True)
    is_calmar = Column(Float, nullable=True)
    is_win_rate = Column(Float, nullable=True)
    is_profit_factor = Column(Float, nullable=True)
    is_n_trades = Column(Integer, nullable=True)
    is_avg_holding_days = Column(Float, nullable=True)

    # OOS metrics
    oos_total_return = Column(Float, nullable=True)
    oos_cagr = Column(Float, nullable=True)
    oos_sharpe = Column(Float, nullable=True)
    oos_sortino = Column(Float, nullable=True)
    oos_max_drawdown = Column(Float, nullable=True)
    oos_calmar = Column(Float, nullable=True)
    oos_win_rate = Column(Float, nullable=True)
    oos_profit_factor = Column(Float, nullable=True)
    oos_n_trades = Column(Integer, nullable=True)
    oos_avg_holding_days = Column(Float, nullable=True)

    degradation_ratio = Column(Float, nullable=True)
    benchmark_cagr = Column(Float, nullable=True)
    verdict_label = Column(String(30), nullable=False)
    verdict_text = Column(Text, nullable=False)

    trades_json = Column(JSON, nullable=False)
    equity_curve_is = Column(JSON, nullable=False)
    equity_curve_oos = Column(JSON, nullable=False)
    benchmark_curve = Column(JSON, nullable=True)

    duration_seconds = Column(Float, nullable=True)
    error_message = Column(Text, nullable=True)

    user_id = Column(BigInteger().with_variant(Integer(), "sqlite"), ForeignKey("users.id"), nullable=False, index=True)


class TickerSnapshot(Base):
    """Per-ticker per-day snapshot of all filterable Screener metrics.

    Built nightly by SnapshotBuilder; queried by ScreenerRepository.
    PK on (ticker, snapshot_date) makes daily upserts idempotent.
    """

    __tablename__ = "ticker_snapshots"

    id = Column(BigInteger().with_variant(Integer(), "sqlite"), primary_key=True, autoincrement=True)
    ticker = Column(String(20), nullable=False)
    market = Column(String(8), nullable=False)
    snapshot_date = Column(Date, nullable=False)

    # Price / volume
    price = Column(Numeric(12, 4))
    prev_close = Column(Numeric(12, 4))
    change_pct = Column(Numeric(8, 4))
    volume = Column(BigInteger)
    avg_volume_10d = Column(BigInteger)
    rel_volume = Column(Numeric(6, 3))

    # Market cap
    market_cap = Column(Numeric(20, 2))

    # Valuation
    pe_ttm = Column(Numeric(10, 3))
    pe_forward = Column(Numeric(10, 3))
    pb = Column(Numeric(10, 3))
    ps = Column(Numeric(10, 3))
    peg = Column(Numeric(10, 3))

    # Growth
    eps_growth_yoy = Column(Numeric(10, 4))
    revenue_growth_yoy = Column(Numeric(10, 4))

    # Profitability
    roe = Column(Numeric(10, 4))
    profit_margin = Column(Numeric(10, 4))

    # Dividend
    dividend_yield_pct = Column(Numeric(8, 4))

    # Risk
    beta = Column(Numeric(8, 3))

    # Classification
    sector = Column(String(64))
    industry = Column(String(128))
    exchange = Column(String(16))

    # Analyst
    analyst_rating = Column(String(16))
    analyst_count = Column(Integer)
    target_mean_price = Column(Numeric(12, 4))

    # Earnings dates
    recent_earnings_date = Column(Date)
    upcoming_earnings_date = Column(Date)

    # Performance windows
    perf_1d = Column(Numeric(8, 4))
    perf_5d = Column(Numeric(8, 4))
    perf_1m = Column(Numeric(8, 4))
    perf_3m = Column(Numeric(8, 4))
    perf_ytd = Column(Numeric(8, 4))
    perf_1y = Column(Numeric(8, 4))

    # Meta
    data_source = Column(String(16))
    last_updated = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("ticker", "snapshot_date", name="uq_snapshot_ticker_date"),
        Index("idx_snapshot_date", "snapshot_date"),
        Index("idx_snapshot_market_date", "market", "snapshot_date"),
        Index("idx_snapshot_sector", "sector", "snapshot_date"),
    )


class ScreenerPreset(Base):
    """A saved Screener filter set, optionally run on a daily cron."""

    __tablename__ = "screener_presets"

    id = Column(BigInteger().with_variant(Integer(), "sqlite"), primary_key=True, autoincrement=True)
    name = Column(String(120), nullable=False)
    market = Column(String(8))  # 'US' | 'CN' | None(all)
    filters_json = Column(JSON, nullable=False, default=dict)
    sort_by = Column(String(32), nullable=False, default="market_cap")
    sort_dir = Column(String(4), nullable=False, default="desc")
    schedule_enabled = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    # Per-preset cron cadence, evaluated in the owner's timezone. server_default
    # = 22:05 daily so rows predating this column keep the old global preset-cron
    # time; users can now set a per-preset frequency/time.
    cron_expr = Column(String(100), nullable=False, server_default="5 22 * * *")
    notify_channels = Column(JSON)  # ["email","webhook"]
    last_run_at = Column(DateTime(timezone=True))
    last_match_count = Column(Integer)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    user_id = Column(BigInteger().with_variant(Integer(), "sqlite"), ForeignKey("users.id"), nullable=False, index=True)


class User(Base):
    __tablename__ = "users"
    id = Column(BigInteger().with_variant(Integer(), "sqlite"), primary_key=True, autoincrement=True)
    email = Column(String(255), unique=True, nullable=False, index=True)
    hashed_password = Column(String(255), nullable=True)  # null = OAuth-only account
    full_name = Column(String(120))
    is_active = Column(Boolean, nullable=False, server_default=text("true"))
    is_superuser = Column(Boolean, nullable=False, server_default=text("false"))
    # Password signups land False and must verify via emailed token; OAuth
    # logins arrive verified from the provider. Gated by REQUIRE_EMAIL_VERIFICATION.
    is_verified = Column(Boolean, nullable=False, server_default=text("false"))
    # IANA timezone name used to interpret this user's scheduled-report crons
    # (read by the scheduler in a separate task). Existing rows backfill to ET.
    timezone = Column(String(64), nullable=False, server_default="America/New_York")
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class OAuthAccount(Base):
    __tablename__ = "oauth_accounts"
    id = Column(BigInteger().with_variant(Integer(), "sqlite"), primary_key=True, autoincrement=True)
    user_id = Column(BigInteger().with_variant(Integer(), "sqlite"), ForeignKey("users.id"), nullable=False, index=True)
    provider = Column(String(16), nullable=False)  # 'google' | 'github'
    provider_account_id = Column(String(128), nullable=False)
    email = Column(String(255))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (UniqueConstraint("provider", "provider_account_id", name="uq_oauth_provider_account"),)


class UserPaperAccount(Base):
    __tablename__ = "user_paper_accounts"
    id = Column(Integer, primary_key=True)
    user_id = Column(BigInteger().with_variant(Integer(), "sqlite"), ForeignKey("users.id"), nullable=False, unique=True)
    initial_cash = Column(Numeric(24, 6), nullable=False)
    cash = Column(Numeric(24, 6), nullable=False)
    realized_pnl = Column(Numeric(24, 6), nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class UserPaperPosition(Base):
    __tablename__ = "user_paper_positions"
    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey("user_paper_accounts.id"), nullable=False, index=True)
    ticker = Column(String(20), nullable=False)
    quantity = Column(Numeric(24, 6), nullable=False)
    cost_basis = Column(Numeric(24, 6), nullable=False)
    last_price = Column(Numeric(24, 6), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    __table_args__ = (UniqueConstraint("account_id", "ticker", name="uq_user_paper_position"),)


class UserPaperTrade(Base):
    __tablename__ = "user_paper_trades"
    id = Column(Integer, primary_key=True)
    account_id = Column(Integer, ForeignKey("user_paper_accounts.id"), nullable=False, index=True)
    ticker = Column(String(20), nullable=False)
    side = Column(String(4), nullable=False)
    quantity = Column(Numeric(24, 6), nullable=False)
    price = Column(Numeric(24, 6), nullable=False)
    notional = Column(Numeric(24, 6), nullable=False)
    realized_pnl = Column(Numeric(24, 6), nullable=False)
    cash_after = Column(Numeric(24, 6), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class PaperSleeve(Base):
    """One book in the paper-trading forward test.

    Three sleeves run side by side off the same scanner output so their
    equity curves are directly comparable:
      * ``scanner_agent``  — scanner picks filtered through the LLM agents
      * ``scanner_only``   — scanner picks taken straight, no agent
      * ``spy_benchmark``  — buy-and-hold SPY control
    ``name`` is unique so each book is addressed by its stable key.
    """

    __tablename__ = "paper_sleeves"

    id = Column(Integer, primary_key=True, index=True)
    # "scanner_agent" | "scanner_only" | "spy_benchmark"
    name = Column(String(50), nullable=False, unique=True, index=True)
    starting_cash = Column(Float, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class PaperPosition(Base):
    """One lot held (or formerly held) by a sleeve.

    Opened at ``entry_date``/``entry_price`` with ``status='open'``; the
    weekly mark-to-market close fills ``exit_date``/``exit_price`` and flips
    ``status`` to 'closed'. Exit fields stay null while the lot is open.
    """

    __tablename__ = "paper_positions"

    id = Column(Integer, primary_key=True, index=True)
    sleeve_id = Column(Integer, ForeignKey("paper_sleeves.id"), nullable=False, index=True)
    ticker = Column(String(20), nullable=False, index=True)
    shares = Column(Float, nullable=False)
    entry_date = Column(String(10), nullable=False)  # ISO YYYY-MM-DD
    entry_price = Column(Float, nullable=False)
    exit_date = Column(String(10), nullable=True)  # ISO YYYY-MM-DD; null while open
    exit_price = Column(Float, nullable=True)
    status = Column(String(10), nullable=False, default="open")  # 'open' | 'closed'


class PaperOrder(Base):
    """Audit log of every order the broker attempted for a sleeve.

    Records both fills and rejections so the absence of a row means the
    broker never tried. ``week_key`` (ISO week, e.g. "2026-W24") groups the
    orders belonging to one weekly rebalance.
    """

    __tablename__ = "paper_orders"

    id = Column(Integer, primary_key=True, index=True)
    sleeve_id = Column(Integer, ForeignKey("paper_sleeves.id"), nullable=False, index=True)
    ticker = Column(String(20), nullable=False, index=True)
    side = Column(String(10), nullable=False)  # 'buy' | 'sell'
    qty = Column(Float, nullable=False)
    price = Column(Float, nullable=False)
    status = Column(String(10), nullable=False)  # 'filled' | 'rejected'
    week_key = Column(String(10), nullable=False, index=True)  # ISO week, e.g. "2026-W24"
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class PaperEquityMark(Base):
    """Daily mark-to-market equity for a sleeve — one row per (sleeve, date).

    The unique (sleeve_id, date) constraint makes the daily write idempotent
    and gives every sleeve a single comparable equity curve.
    """

    __tablename__ = "paper_equity_marks"

    id = Column(Integer, primary_key=True, index=True)
    sleeve_id = Column(Integer, ForeignKey("paper_sleeves.id"), nullable=False, index=True)
    date = Column(String(10), nullable=False, index=True)  # ISO YYYY-MM-DD
    equity = Column(Float, nullable=False)

    __table_args__ = (UniqueConstraint("sleeve_id", "date", name="uq_paper_equity_sleeve_date"),)
