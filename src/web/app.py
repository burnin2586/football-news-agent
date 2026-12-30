from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from src.delivery.email_sender import EmailDeliveryError, send_digest_email
from src.delivery.static_exporter import DEFAULT_DIST_DIR, export_static_site
from src.engine.briefing_detector import detect_coordinated_briefings, evaluate_baseline_alerts
from src.engine.financial_simulator import simulate_scr_scenario
from src.engine.inference import run_hypothesis_inference
from src.main import ensure_initialized_db, run_generate_report, run_ingest_and_infer, run_sync_players
from src.models import (
    DIMENSION_LABELS_EN,
    DIMENSION_LABELS_ZH,
    DimensionName,
    HypothesisSeed,
    RawNewsItem,
    SCRSimulationRequest,
    TierLevel,
)
from src.processor.classifier import enrich_and_classify_items
from src.storage.db import IntelDatabase

TEMPLATES_DIR = Path(__file__).resolve().parent.parent.parent / "templates"


class CreateHypothesisRequest(BaseModel):
    id: str = Field(..., min_length=2, max_length=40)
    title: str = Field(..., min_length=5, max_length=200)
    category: str = "自定义推演"
    action_window: str = "2027 观察期"
    initial_confidence: int = Field(default=55, ge=5, le=95)
    financial_constraint: str = "受欧足联 70% SCR 与薪资结构约束"
    management_prior: str = "遵循 KSE / Berta / Arteta 既有决策习惯"
    trigger_indicators: list[str] = Field(default_factory=list)
    weakening_indicators: list[str] = Field(default_factory=list)
    falsification_criteria: str = "官方公告或 Tier 1 明确证伪"


class ResolveHypothesisRequest(BaseModel):
    status: Literal["active", "confirmed", "partial", "falsified"]
    resolution_note: str = ""


class ManualSignalRequest(BaseModel):
    title: str = Field(..., min_length=4, max_length=300)
    summary: str = ""
    url: str = ""
    source_name: str = "Manual OSINT Drop-in"
    author: str = ""
    dimension: Literal["auto", "finance", "management", "performance", "media", "community"] = "auto"
    tier: TierLevel = "Tier 1"


class ProposalDecisionRequest(BaseModel):
    decision: Literal["approved", "rejected"]


def create_app(db_path: Path | str | None = None, dist_dir: Path | None = None) -> FastAPI:
    db: IntelDatabase = ensure_initialized_db(Path(db_path) if db_path else None)
    resolved_dist = dist_dir or DEFAULT_DIST_DIR

    app = FastAPI(
        title="Arsenal Strategic Intelligence Platform",
        version="0.2.1",
    )

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        html = (TEMPLATES_DIR / "dashboard.html").read_text(encoding="utf-8")
        return HTMLResponse(content=html)

    @app.get("/api/overview")
    def get_overview() -> dict:
        financials = db.get_financial_baseline()
        management = db.get_management_baseline()
        fixture_snap = db.get_fixture_snapshot()
        squad = db.list_squad()
        player_metrics = db.get_player_metrics_map()
        player_stats_meta = db.get_player_stats_meta()
        signals_7d = db.list_signals(days=7, limit=80)
        dim_counts = db.count_signals_by_dimension(days=7)
        briefings = detect_coordinated_briefings(signals_7d)
        alerts = evaluate_baseline_alerts(squad, financials, fixture_snap, player_metrics=player_metrics)
        hypotheses = db.list_hypotheses(include_evidence=True)
        pending_proposals = db.list_baseline_proposals(status="pending")
        track_record = db.get_track_record_summary()

        return {
            "dimension_labels": DIMENSION_LABELS_ZH,
            "dimension_labels_en": DIMENSION_LABELS_EN,
            "dimension_counts_7d": dim_counts,
            "total_signals_7d": sum(dim_counts.values()),
            "alerts": alerts,
            "financials": financials.model_dump() if financials else None,
            "management": management.model_dump() if management else None,
            "fixture_snapshot": fixture_snap.model_dump() if fixture_snap else None,
            "player_stats_meta": player_stats_meta.model_dump() if player_stats_meta else None,
            "briefings": [b.model_dump() for b in briefings],
            "hypotheses": [h.model_dump() for h in hypotheses],
            "track_record": track_record.model_dump(),
            "pending_proposals_count": len(pending_proposals),
        }

    @app.get("/api/hypotheses")
    def list_hypotheses() -> list[dict]:
        return [h.model_dump() for h in db.list_hypotheses(include_evidence=True)]

    @app.post("/api/hypotheses")
    def add_hypothesis(req: CreateHypothesisRequest) -> dict:
        seed = HypothesisSeed(
            id=req.id.strip().upper(),
            title=req.title.strip(),
            category=req.category.strip(),
            action_window=req.action_window.strip(),
            initial_confidence=req.initial_confidence,
            financial_constraint=req.financial_constraint.strip(),
            management_prior=req.management_prior.strip(),
            trigger_indicators=[t.strip() for t in req.trigger_indicators if t.strip()],
            weakening_indicators=[w.strip() for w in req.weakening_indicators if w.strip()],
            falsification_criteria=req.falsification_criteria.strip(),
        )
        created = db.create_hypothesis(seed)
        return created.model_dump()

    @app.post("/api/hypotheses/{hypothesis_id}/resolve")
    def resolve_hypothesis_endpoint(hypothesis_id: str, req: ResolveHypothesisRequest) -> dict:
        try:
            updated = db.resolve_hypothesis(hypothesis_id, req.status, req.resolution_note)
            return {
                "hypothesis": updated.model_dump(),
                "track_record": db.get_track_record_summary().model_dump(),
            }
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/signals")
    def get_signals(
        days: int = Query(default=14, ge=1, le=90),
        dimension: str = Query(default="all"),
        tier: str = Query(default="all"),
        limit: int = Query(default=100, ge=1, le=200),
    ) -> list[dict]:
        sigs = db.list_signals(days=days, dimension=dimension, tier=tier, limit=limit)
        return [
            {
                **s.model_dump(),
                "dimension_zh": DIMENSION_LABELS_ZH[s.dimension],
                "dimension_en": DIMENSION_LABELS_EN[s.dimension],
                "published_at": s.published_at.isoformat(),
            }
            for s in sigs
        ]

    @app.post("/api/signals/manual")
    def ingest_manual_signal(req: ManualSignalRequest) -> dict:
        now_utc = datetime.now(timezone.utc)
        url = req.url.strip() or f"https://manual.arsenal-intel.local/note/{int(now_utc.timestamp())}"
        default_dim: DimensionName = "media" if req.dimension == "auto" else req.dimension
        raw_item = RawNewsItem(
            club_id="arsenal",
            title=req.title.strip(),
            summary=req.summary.strip(),
            url=url,
            source_name=req.source_name.strip() or "Manual OSINT Drop-in",
            source_type="manual",
            default_dimension=default_dim,
            dimension=None if req.dimension == "auto" else req.dimension,
            author=req.author.strip(),
            tier=req.tier,
            published_at=now_utc,
        )
        classified = enrich_and_classify_items([raw_item])
        if req.dimension != "auto":
            classified = [classified[0].model_copy(update={"dimension": req.dimension})]
        inserted, stored = db.upsert_signals(classified)
        hyps, briefings, mode, _ = run_hypothesis_inference(db)
        return {
            "inserted": inserted,
            "signal": stored[0].model_dump() if stored else None,
            "briefing_clusters": len(briefings),
            "engine_mode": mode,
            "hypotheses_updated": len(hyps),
        }

    @app.post("/api/simulator/scr")
    def simulate_scr(req: SCRSimulationRequest) -> dict:
        financials = db.get_financial_baseline()
        if financials is None:
            raise HTTPException(status_code=500, detail="未找到财务基准账本，请先执行 init-db。")
        squad = db.list_squad()
        result = simulate_scr_scenario(financials, squad, req)
        return result.model_dump()

    @app.get("/api/baseline")
    def get_baseline() -> dict:
        financials = db.get_financial_baseline()
        management = db.get_management_baseline()
        squad = db.list_squad()
        metrics_map = db.get_player_metrics_map()
        player_stats_meta = db.get_player_stats_meta()
        proposals = db.list_baseline_proposals(status="pending")
        squad_rows = []
        for p in squad:
            m = metrics_map.get(p.name)
            row = {
                **p.model_dump(),
                "months_remaining": p.months_remaining(),
                "in_24m_gate": p.in_24m_decision_gate(),
                "metrics": m.model_dump() if m else None,
            }
            if m and m.sources:
                row["minute_load_risk"] = m.computed_load_risk
            squad_rows.append(row)
        return {
            "financials": financials.model_dump() if financials else None,
            "management": management.model_dump() if management else None,
            "player_stats_meta": player_stats_meta.model_dump() if player_stats_meta else None,
            "squad": squad_rows,
            "proposals": [pr.model_dump() for pr in proposals],
        }

    @app.get("/api/players")
    def get_players() -> dict:
        meta = db.get_player_stats_meta()
        players = db.list_player_metrics()
        return {
            "meta": meta.model_dump() if meta else None,
            "players": [p.model_dump() for p in players],
        }

    @app.post("/api/players/sync")
    def trigger_players_sync(force_tm: bool = Query(default=False)) -> dict:
        summary, _ = run_sync_players(db=db, force_tm_refresh=force_tm)
        return summary

    @app.post("/api/proposals/{proposal_id}/decide")
    def decide_proposal(proposal_id: int, req: ProposalDecisionRequest) -> dict:
        try:
            updated = db.decide_baseline_proposal(proposal_id, req.decision)
            return updated.model_dump()
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/refresh")
    def trigger_refresh() -> dict:
        return run_ingest_and_infer(db=db)

    @app.post("/api/export-static")
    def trigger_static_export() -> dict:
        idx, snap = export_static_site(db, out_dir=resolved_dist)
        return {
            "status": "exported",
            "index_path": str(idx),
            "snapshot_path": str(snap),
        }

    @app.get("/api/reports")
    def get_reports() -> list[dict]:
        return [r.model_dump() for r in db.list_reports(limit=10)]

    @app.post("/api/reports/generate")
    def create_report() -> dict:
        rep = run_generate_report(db=db, send_email=False)
        return rep.model_dump()

    @app.post("/api/reports/{report_id}/send")
    def email_report(report_id: int) -> dict:
        reports = db.list_reports(limit=20)
        target = next((r for r in reports if r.id == report_id), None)
        if target is None:
            raise HTTPException(status_code=404, detail=f"未找到研报 #{report_id}")
        try:
            provider = send_digest_email(
                subject=target.title,
                html_body=target.html_body,
                text_body=target.markdown_body,
            )
            return {"status": "sent", "provider": provider, "report_id": report_id}
        except EmailDeliveryError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return app
