"""REST API for the per-stock research pipeline.

Endpoints:
    POST   /research/run                  run pipeline + persist + return detail (sync)
    GET    /research/reports              list reports newest-first
    GET    /research/reports/{id}         full detail JSON
    GET    /research/reports/{id}/html    rendered HTML payload

POST /research/run is SYNCHRONOUS (not BackgroundTasks like /pipeline/run).
A research run is short - 30-90s including 9-12 LLM calls - and the caller
typically wants the report back inline. Long-poll / streaming is deferred.
"""

from __future__ import annotations

import logging
import os
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.orm import Session

from app.backend.auth.dependencies import get_current_user
from app.backend.database import get_db
from app.backend.database.models import User
from app.backend.rate_limit import heavy_limit, rate_limited
from app.backend.services.api_key_service import ApiKeyError, ApiKeyService
from app.backend.services.ai_report_strategy import strategy_text
from app.backend.services.report_strategy_draft import eligible_report_ids
from app.backend.models.research_schemas import (
    AnalyzeReportDetail,
    AnalyzeRunRequest,
    BacktestSummaryPayload,
    BacktestVerdictAPI,
    ResearchReportDetail,
    ResearchReportSummary,
    ResearchRunRequest,
    SectionPayloadAPI,
    TradePlanPayload,
    VerdictPayload,
)
from app.backend.repositories.research_repository import ResearchReportRepository
from app.backend.repositories.scan_evidence import resolve_scan_evidence
from app.backend.services.report_delivery import email_report_html
from src.storage.mongo import StorageUnavailable
from src.research.backtest_signal import _closes, run_signal_backtest
from src.research.charts.render import render_equity_curve_png, render_kline_png
from src.research.html_render import render_html, render_sop
from src.research.models import AnalyzeRequest, ResearchRequest, SECTION_ORDER
from src.research.persist import analyze_to_db_kwargs, state_to_db_kwargs
from src.research.pipeline import run_research
from src.research.sections.conviction import conviction_total_score
from src.research.shared_data import fetch_shared_data
from src.research.sop_orchestrator import run_sop

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/research")


def _api_request_to_internal(req: ResearchRunRequest) -> ResearchRequest:
    """ResearchRunRequest (API) -> ResearchRequest (internal dataclass)."""
    return ResearchRequest(
        ticker=req.ticker,
        holding_status=req.holding_status,
        target_position_pct=req.target_position_pct,
        risk_tolerance=req.risk_tolerance,
        report_goal=req.report_goal,
        use_personas=req.use_personas,
        scanner_context=None,
    )


def _detail_from_row_and_plan(report, plan) -> ResearchReportDetail:
    """Compose ResearchReportDetail from the two ORM rows."""
    return ResearchReportDetail(
        id=report.id,
        ticker=report.ticker,
        scan_date=report.scan_date,
        created_at=report.created_at,
        use_personas=bool(report.use_personas),
        persona_assignments=report.persona_assignments_json,
        report_markdown=report.report_markdown,
        duration_seconds=report.duration_seconds,
        plan=TradePlanPayload(
            direction=plan.direction,
            entry_price=plan.entry_price,
            target_price=plan.target_price,
            stop_price=plan.stop_price,
            horizon_days=plan.horizon_days,
            sizing_pct=plan.sizing_pct,
            confidence=plan.confidence,
            rationale=plan.rationale,
        ),
        backtest=BacktestSummaryPayload(
            matches_found=plan.backtest_matches_found,
            win_rate=plan.backtest_win_rate,
            avg_pnl_pct=plan.backtest_avg_pnl_pct,
            max_drawdown_pct=plan.backtest_max_drawdown_pct,
            avg_holding_days=plan.backtest_avg_holding_days,
            sample_quality=plan.backtest_sample_quality,
            caveat=plan.backtest_caveat,
        ),
    )


@router.post("/run", response_model=ResearchReportDetail)
def trigger_run(
    req: ResearchRunRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ResearchReportDetail:
    """Run the research pipeline, persist the report + plan, return detail."""
    # The legacy pipeline (src/research/pipeline.py + modules) is NOT wired for
    # per-user keys and would fall back to the host's .env keys — a host-key
    # leak for a normal user. Gate it to superusers (seed/admin) only; everyone
    # else uses the per-user-key-wired /research/analyze route.
    if not current_user.is_superuser:
        raise HTTPException(
            status_code=403,
            detail="The legacy /research/run endpoint is deprecated for regular users — use /research/analyze.",
        )
    internal_req = _api_request_to_internal(req)
    t0 = time.monotonic()
    try:
        state = run_research(internal_req)
    except Exception as e:
        logger.exception("research run failed for %s", req.ticker)
        raise HTTPException(500, f"research pipeline failed: {type(e).__name__}: {e}")
    duration = time.monotonic() - t0

    # Render HTML AFTER pipeline so module_results are populated
    html = render_html(state)
    state["rendered_html"] = html

    report_kwargs, plan_kwargs = state_to_db_kwargs(state, duration_seconds=duration)
    repo = ResearchReportRepository(db)
    report_row = repo.create_with_plan(report=report_kwargs, plan=plan_kwargs, user_id=current_user.id)
    plan_row = repo.get_plan_for_report(report_row.id)
    return _detail_from_row_and_plan(report_row, plan_row)


@router.get("/reports", response_model=list[ResearchReportSummary])
def list_reports(
    ticker: str | None = None,
    scan_date: str | None = None,
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ResearchReportSummary]:
    if limit < 1 or limit > 200:
        raise HTTPException(400, "limit must be between 1 and 200")
    rows = ResearchReportRepository(db).list_reports(
        user_id=current_user.id,
        ticker=ticker.upper() if ticker else None,
        scan_date=scan_date,
        limit=limit,
    )
    eligible = eligible_report_ids(db, rows, current_user.id)
    ai_reports = [row for row in rows if strategy_text(row)]
    ai_eligible = {row.id for row in ai_reports}
    ai_scanner = eligible_report_ids(db, ai_reports, current_user.id, require_rules=False)
    return [ResearchReportSummary.model_validate(row).model_copy(update={
                "can_draft_strategy": row.id in eligible,
                "can_ai_draft_strategy": row.id in ai_eligible,
                "can_ai_draft_scanner": row.id in ai_scanner,
            }) for row in rows]


@router.get("/reports/{report_id}", response_model=ResearchReportDetail)
def get_report(
    report_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ResearchReportDetail:
    repo = ResearchReportRepository(db)
    report = repo.get_by_id(report_id, user_id=current_user.id)
    if not report:
        raise HTTPException(404, f"No research report with id {report_id}")
    plan = repo.get_plan_for_report(report_id)
    if not plan:
        raise HTTPException(500, f"Report {report_id} has no paired plan row")
    return _detail_from_row_and_plan(report, plan)


@router.get("/reports/{report_id}/html", response_class=HTMLResponse)
def get_report_html(
    report_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> HTMLResponse:
    report = ResearchReportRepository(db).get_by_id(report_id, user_id=current_user.id)
    if not report:
        raise HTTPException(404, f"No research report with id {report_id}")
    return HTMLResponse(content=report.rendered_html or "<html></html>")


@router.post("/reports/{report_id}/email")
def email_report(
    report_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict:
    """Email a saved report's rendered HTML to the caller's verified recipients.

    400 when the caller has no verified report emails yet."""
    report = ResearchReportRepository(db).get_by_id(report_id, user_id=current_user.id)
    if not report:
        raise HTTPException(404, f"No report with id {report_id}")
    result = email_report_html(
        db, current_user.id, ticker=report.ticker, html=report.rendered_html or ""
    )
    if not result["sent"] and not result["failed"]:
        raise HTTPException(
            400,
            "No verified report emails. Add and verify one in Settings -> Report emails.",
        )
    return result


@router.delete("/reports/{report_id}", status_code=204)
def delete_report(
    report_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    """Delete a saved report (used by the sidebar Recent Reports list)."""
    if not ResearchReportRepository(db).delete(report_id, user_id=current_user.id):
        raise HTTPException(404, f"No research report with id {report_id}")
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Phase 4 — POST /research/analyze (SOP pipeline)
# ---------------------------------------------------------------------------


# Provider (display name) -> the *_API_KEY env-var / stored-key name. Mirrors
# the suffix convention inside src/llm/models.get_model. Per-user keys are
# stored keyed by these exact names (see ApiKey.provider, e.g. "DEEPSEEK_API_KEY"),
# so this is also the name require_api_key / get_api_keys_dict look up.
_PROVIDER_KEY_NAME = {
    "Anthropic": "ANTHROPIC_API_KEY",
    "DeepSeek": "DEEPSEEK_API_KEY",
    "Google": "GOOGLE_API_KEY",
    "Groq": "GROQ_API_KEY",
    "Kimi": "MOONSHOT_API_KEY",
    "OpenAI": "OPENAI_API_KEY",
    "OpenRouter": "OPENROUTER_API_KEY",
    "xAI": "XAI_API_KEY",
}

# Defaults match src/research/llm.py so the route requires the SAME provider's
# key the pipeline will actually call (override via RESEARCH_MODEL_PROVIDER).
_DEFAULT_RESEARCH_PROVIDER = "DeepSeek"


def _configured_provider_key_name() -> str | None:
    """The *_API_KEY name for the provider the research pipeline will call.

    Resolved from RESEARCH_MODEL_PROVIDER (the var src/research/llm.py reads),
    mapped by the known suffix convention. Falls back to "<UPPER>_API_KEY" for
    any provider not in the table so a clear key name is still surfaced.
    """
    provider = os.environ.get("RESEARCH_MODEL_PROVIDER", _DEFAULT_RESEARCH_PROVIDER)
    if provider.lower() == "ollama":
        return None
    return _PROVIDER_KEY_NAME.get(provider, f"{provider.upper()}_API_KEY")


def _to_analyze_request(req: AnalyzeRunRequest) -> AnalyzeRequest:
    """Convert the API schema to the internal dataclass."""
    return AnalyzeRequest(
        ticker=req.ticker,
        objective=req.objective,
        position_budget_usd=req.position_budget_usd,
        already_holds=req.already_holds,
        cost_basis_usd=req.cost_basis_usd,
        risk_tolerance=req.risk_tolerance,
        use_personas=req.use_personas,
        included_sections=(
            set(req.included_sections) if req.included_sections is not None
            else set(SECTION_ORDER)
        ),
        persona_overrides=req.persona_overrides,
        debate_rounds=req.debate_rounds,
        report_language=req.report_language,
        market=req.market,
    )


def _report_to_detail(row, *, report_dict, can_draft_strategy=False, can_ai_draft_scanner=False) -> AnalyzeReportDetail:
    """Compose AnalyzeReportDetail from a DB row + the in-memory
    AnalyzeReport dict. report_dict is the live result from run_sop
    (with SectionPayload objects), not the DB JSON."""
    arq = row.analyze_request_json or {}
    sections_api: dict[str, SectionPayloadAPI] = {}
    for name, payload in (report_dict.get("sections") or {}).items():
        if name.startswith("_"):
            continue  # skip magic keys like _persona_assignments
        sections_api[name] = SectionPayloadAPI(
            name=payload.name,
            markdown=payload.markdown,
            structured=payload.structured if isinstance(payload.structured, (dict, list)) else None,
            skipped=payload.skipped,
            persona_used=payload.persona_used,
            skip_reason=payload.skip_reason,
        )
    bt = report_dict.get("backtest")
    backtest_api = BacktestVerdictAPI(
        signal=bt.signal, window_start=bt.window_start, window_end=bt.window_end,
        n_signals=bt.n_signals, win_rate_20d=bt.win_rate_20d,
        avg_return_20d=bt.avg_return_20d, t_stat=bt.t_stat,
        significant=bt.significant, verdict=bt.verdict,
    ) if bt is not None else None

    # Lift the verdict (buy/sell/hold + scores) out of the sections so the
    # frontend can show a top-of-report card. The headline number is the
    # conviction stock-score; confidence_score is kept as a fallback.
    verdict_api: VerdictPayload | None = None
    sections = report_dict.get("sections") or {}
    exec_p = sections.get("executive_summary")
    exec_struct = getattr(exec_p, "structured", None)
    if isinstance(exec_struct, dict):
        rec = exec_struct.get("recommendation")
        conf = exec_struct.get("confidence_score")
        if rec in ("strong_buy", "buy", "hold", "sell", "strong_sell") and isinstance(
            conf, (int, float)
        ):
            verdict_api = VerdictPayload(
                recommendation=rec,
                confidence_score=int(conf),
                stock_score=conviction_total_score(sections.get("conviction")),
                one_liner=exec_struct.get("overall_view") or "",
            )

    return AnalyzeReportDetail(
        can_draft_strategy=can_draft_strategy,
        can_ai_draft_strategy=bool(strategy_text(row)),
        can_ai_draft_scanner=can_ai_draft_scanner,
        id=row.id,
        ticker=row.ticker,
        scan_date=row.scan_date,
        created_at=row.created_at,
        duration_seconds=row.duration_seconds,
        source_scan_result_id=row.source_scan_result_id,
        source_scan_evidence=arq.get("source_scan_evidence"),
        analysis_market_evidence=arq.get("analysis_market_evidence"),
        analysis_run_id=report_dict.get('analysis_run_id', arq.get('analysis_run_id')),
        analysis_status=report_dict.get('analysis_status', arq.get('analysis_status')),
        storage_status=report_dict.get('storage_status', arq.get('storage_status')),
        mongo_report_id=report_dict.get('mongo_report_id', arq.get('mongo_report_id')),
        reused=report_dict.get('reused', False), usage=report_dict.get('usage', arq.get('usage', {})),
        objective=arq.get("objective", "general_research"),
        position_budget_usd=arq.get("position_budget_usd"),
        already_holds=arq.get("already_holds", False),
        cost_basis_usd=arq.get("cost_basis_usd"),
        risk_tolerance=arq.get("risk_tolerance", "balanced"),
        use_personas=arq.get("use_personas", False),
        persona_assignments=report_dict.get("persona_assignments"),
        sections=sections_api,
        backtest=backtest_api,
        verdict=verdict_api,
    )


@router.post("/analyze", response_model=AnalyzeReportDetail)
@rate_limited(heavy_limit())
def trigger_analyze(
    req: AnalyzeRunRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> AnalyzeReportDetail:
    """Run the SOP pipeline, persist, return AnalyzeReportDetail.

    SYNCHRONOUS — full SOP takes 60-120s (~14 LLM calls). Long-poll /
    streaming is deferred.
    """
    internal_req = _to_analyze_request(req)
    if req.source_scan_result_id is not None:
        try:
            evidence = resolve_scan_evidence(db, req.source_scan_result_id, user_id=current_user.id,
                                             ticker=req.ticker, market=req.market)
        except StorageUnavailable as error:
            raise HTTPException(503, "Scan archive unavailable") from error
        if evidence is None:
            raise HTTPException(404, "Unknown or unauthorized source scan result")
        internal_req.source_scan_evidence = evidence

    # Per-user keys (multi-tenant): fetch the LOGGED-IN user's stored keys and
    # FAIL FAST if they lack the configured provider's key, so the host's keys
    # are never spent on a user's behalf. (The seed superuser/owner falls back
    # to env inside require_api_key, matching ApiKeyService policy.)
    svc = ApiKeyService(db, current_user.id)
    provider_key = _configured_provider_key_name()
    api_keys = svc.get_api_keys_dict()
    try:
        if provider_key is not None and not (provider_key == "DEEPSEEK_API_KEY" and api_keys.get("SILICONFLOW_API_KEY")):
            svc.require_api_key(provider_key)
    except ApiKeyError as e:
        raise HTTPException(status_code=400, detail=str(e))
    t0 = time.monotonic()
    try:
        report = run_sop(internal_req, api_keys=api_keys, owner_id=current_user.id,
                         force_rerun=req.force_rerun, resume_run_id=req.resume_run_id)
    except ValueError as e:
        # Belt-and-suspenders: a deep "No API key ..." from get_model's
        # no-fallback path (e.g. a section configured for a different provider
        # the user has no key for) is the user's problem to fix, not a 500.
        msg = str(e)
        if "Checkpoint" in msg or "Resume and force" in msg:
            raise HTTPException(status_code=409, detail=msg)
        if "Unknown or unauthorized" in msg:
            raise HTTPException(status_code=404, detail=msg)
        if "Historical prices unavailable" in msg:
            raise HTTPException(status_code=503, detail=msg)
        if "API key" in msg:
            logger.warning("analyze blocked: missing provider key for %s: %s", req.ticker, msg)
            raise HTTPException(status_code=400, detail=msg)
        logger.exception("analyze run failed for %s", req.ticker)
        raise HTTPException(500, f"analyze pipeline failed: {type(e).__name__}: {e}")
    except Exception as e:
        logger.exception("analyze run failed for %s", req.ticker)
        raise HTTPException(500, f"analyze pipeline failed: {type(e).__name__}: {e}")
    duration = time.monotonic() - t0

    # Render once without report_id to get the persisted HTML; we re-render
    # below with the freshly-inserted id so K-line <img> tags point at the
    # right URL.
    html = render_sop(report)
    report["rendered_html"] = html

    report_kwargs = analyze_to_db_kwargs(internal_req, report, duration_seconds=duration)
    repo = ResearchReportRepository(db)
    row = repo.create_analyze(report=report_kwargs, user_id=current_user.id)

    # Re-render with the freshly-allocated report id so the K-line chart
    # <img> tag can point at /research/reports/{id}/chart/kline-daily.png.
    # Update the persisted row in place.
    try:
        html_with_id = render_sop(report, report_id=row.id)
        row.rendered_html = html_with_id
        db.commit()
        db.refresh(row)
        report["rendered_html"] = html_with_id
    except Exception as e:
        logger.exception("re-render with report_id failed (keeping initial HTML): %s", e)

    eligible = eligible_report_ids(db, [row], current_user.id)
    ai_scanner = bool(strategy_text(row)) and bool(eligible_report_ids(db, [row], current_user.id, require_rules=False))
    return _report_to_detail(row, report_dict=report, can_draft_strategy=row.id in eligible,
                             can_ai_draft_scanner=ai_scanner)


# ---------------------------------------------------------------------------
# Phase 5A — chart PNG endpoint
# ---------------------------------------------------------------------------

_CHART_TYPES = {"kline-daily", "kline-weekly", "equity-curve"}


@router.get(
    "/reports/{report_id}/chart/{chart_type}.png",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}}},
)
def get_report_chart(
    report_id: int,
    chart_type: str,
    db: Session = Depends(get_db),
):
    """Regenerate a chart PNG on demand for the given report.

    No cache (v1): each request re-fetches shared data and re-renders.
    Cheap enough (~200ms) for the dev environment; revisit with ETag /
    file cache once we have multiple concurrent users.
    """
    if chart_type not in _CHART_TYPES:
        raise HTTPException(404, f"unknown chart type: {chart_type}")

    report = ResearchReportRepository(db).get_by_id_unscoped(report_id)
    if not report:
        raise HTTPException(404, f"No research report with id {report_id}")

    try:
        shared = fetch_shared_data(report.ticker, report.scan_date)
    except Exception as e:
        logger.exception("fetch_shared_data failed for chart endpoint: %s", e)
        raise HTTPException(500, f"failed to load shared data: {type(e).__name__}")

    closes = _closes(shared)

    if chart_type == "kline-daily":
        png = render_kline_png(closes, kind="daily")
    elif chart_type == "kline-weekly":
        png = render_kline_png(closes, kind="weekly")
    else:  # equity-curve
        verdict = run_signal_backtest(shared, signal="auto")
        idx = verdict.signal_indices or []
        png = render_equity_curve_png(closes, idx, horizon=20)

    return Response(content=png, media_type="image/png")


@router.get('/history')
def mongo_report_history(limit: int = 50, current_user: User = Depends(get_current_user)):
    from src.storage.mongo import get_store, json_value
    store = get_store()
    rows = store.execute(lambda database: list(database.reports.find({'owner_id': str(current_user.id)},
        {'sections': 0, 'backtest': 0}).sort('created_at', -1).limit(min(200, max(1, limit))))) or []
    return {'reports': json_value(rows), 'storage_status': store.status}


@router.get('/history/{history_id}')
def mongo_report_detail(history_id: str, current_user: User = Depends(get_current_user)):
    from bson import ObjectId
    from src.storage.mongo import get_store, json_value
    if not ObjectId.is_valid(history_id):
        raise HTTPException(404, 'Report not found')
    row = get_store().execute(lambda database: database.reports.find_one({'_id': ObjectId(history_id),
        'owner_id': str(current_user.id)}))
    if row is None:
        raise HTTPException(404, 'Report not found')
    return json_value(row)


@router.get('/history/{history_id}/artifacts/{file_id}')
def mongo_report_artifact(history_id: str, file_id: str, current_user: User = Depends(get_current_user)):
    from bson import ObjectId
    from gridfs import GridFS
    from fastapi.responses import Response
    from src.storage.mongo import get_store
    if not ObjectId.is_valid(history_id) or not ObjectId.is_valid(file_id):
        raise HTTPException(404, 'Artifact not found')
    def read(database):
        report = database.reports.find_one({'_id': ObjectId(history_id), 'owner_id': str(current_user.id)})
        artifact = next((a for a in (report or {}).get('artifacts', []) if str(a['file_id']) == file_id), None)
        return (GridFS(database).get(artifact['file_id']).read(), artifact['mime']) if artifact else None
    result = get_store().execute(read)
    if result is None:
        raise HTTPException(404, 'Artifact not found')
    return Response(content=result[0], media_type=result[1])


@router.get('/model-status')
async def analysis_model_status(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    provider = os.environ.get('RESEARCH_MODEL_PROVIDER', _DEFAULT_RESEARCH_PROVIDER)
    model = os.environ.get('RESEARCH_MODEL_NAME', 'deepseek-chat')
    key_name = _configured_provider_key_name()
    if key_name is not None:
        keys = ApiKeyService(db, current_user.id).get_api_keys_dict()
        ready = bool(keys.get(key_name) or (key_name == 'DEEPSEEK_API_KEY' and keys.get('SILICONFLOW_API_KEY')))
        return {'provider': provider, 'model': model, 'ready': ready, 'requires_key': True}
    import httpx
    base = os.environ.get('OLLAMA_BASE_URL', 'http://' + os.environ.get('OLLAMA_HOST', 'localhost') + ':11434')
    try:
        async with httpx.AsyncClient(timeout=2) as client:
            response = await client.get(base.rstrip('/') + '/api/tags')
            response.raise_for_status()
            names = {item['name'] for item in response.json().get('models', [])}
        ready = model in names or model + ':latest' in names
    except Exception:
        ready = False
    return {'provider': provider, 'model': model, 'ready': ready, 'requires_key': False}
