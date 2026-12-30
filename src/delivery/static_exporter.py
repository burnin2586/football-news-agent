from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from src.engine.briefing_detector import detect_coordinated_briefings, evaluate_baseline_alerts
from src.models import DIMENSION_LABELS_EN, DIMENSION_LABELS_ZH
from src.storage.db import IntelDatabase

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
TEMPLATES_DIR = PROJECT_ROOT / "templates"
DEFAULT_DIST_DIR = PROJECT_ROOT / "dist"
BUCKET_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")


def build_public_snapshot(db: IntelDatabase, tz_name: str = "Asia/Shanghai") -> dict:
    """Build a read-only, secret-free JSON snapshot for public deployment (e.g. arsenal.lyuboning.com)."""
    now_utc = datetime.now(timezone.utc)
    try:
        exported_local = now_utc.astimezone(ZoneInfo(tz_name)).strftime("%Y-%m-%d %H:%M %Z")
    except Exception:
        exported_local = now_utc.strftime("%Y-%m-%d %H:%M UTC")

    financials = db.get_financial_baseline()
    management = db.get_management_baseline()
    fixture_snap = db.get_fixture_snapshot()
    squad = db.list_squad()
    metrics_map = db.get_player_metrics_map()
    player_stats_meta = db.get_player_stats_meta()
    signals_14d = db.list_signals(days=14, limit=120)
    signals_7d = db.list_signals(days=7, limit=80)
    dim_counts = db.count_signals_by_dimension(days=7)
    briefings = detect_coordinated_briefings(signals_7d)
    alerts = evaluate_baseline_alerts(squad, financials, fixture_snap, player_metrics=metrics_map)
    hypotheses = db.list_hypotheses(include_evidence=True)
    track_record = db.get_track_record_summary()
    reports = db.list_reports(limit=5)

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

    signal_rows = [
        {
            **s.model_dump(),
            "dimension_zh": DIMENSION_LABELS_ZH[s.dimension],
            "dimension_en": DIMENSION_LABELS_EN[s.dimension],
            "published_at": s.published_at.isoformat(),
        }
        for s in signals_14d
    ]

    public_player_meta = (
        {
            **player_stats_meta.model_dump(),
            "reconciliation_proposals_created": 0,
            "warnings": [],
        }
        if player_stats_meta
        else None
    )

    return {
        "read_only": True,
        "exported_at": now_utc.isoformat(),
        "exported_at_local": exported_local,
        "overview": {
            "dimension_labels": DIMENSION_LABELS_ZH,
            "dimension_labels_en": DIMENSION_LABELS_EN,
            "dimension_counts_7d": dim_counts,
            "total_signals_7d": sum(dim_counts.values()),
            "alerts": alerts,
            "financials": financials.model_dump() if financials else None,
            "management": management.model_dump() if management else None,
            "fixture_snapshot": fixture_snap.model_dump() if fixture_snap else None,
            "player_stats_meta": public_player_meta,
            "briefings": [b.model_dump() for b in briefings],
            "hypotheses": [h.model_dump() for h in hypotheses],
            "track_record": track_record.model_dump(),
            "pending_proposals_count": 0,
        },
        "signals": signal_rows,
        "baseline": {
            "financials": financials.model_dump() if financials else None,
            "management": management.model_dump() if management else None,
            "player_stats_meta": public_player_meta,
            "squad": squad_rows,
            "proposals": [],
        },
        "reports": [r.model_dump(exclude={"html_body"}) for r in reports],
    }


def export_static_site(
    db: IntelDatabase,
    out_dir: Path = DEFAULT_DIST_DIR,
    tz_name: str = "Asia/Shanghai",
) -> tuple[Path, Path]:
    """Export read-only index.html + snapshot.json ready for Cloudflare Pages / lyuboning.com."""
    out_dir.mkdir(parents=True, exist_ok=True)
    snapshot = build_public_snapshot(db, tz_name=tz_name)
    snapshot_path = out_dir / "snapshot.json"
    snapshot_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")

    raw_html = (TEMPLATES_DIR / "dashboard.html").read_text(encoding="utf-8")
    static_flag = '<script>window.__STATIC_MODE__ = true;</script>\n</head>'
    static_html = raw_html.replace("</head>", static_flag, 1)
    index_path = out_dir / "index.html"
    index_path.write_text(static_html, encoding="utf-8")

    return index_path, snapshot_path


def upload_snapshot_to_r2(
    snapshot_path: Path,
    prefix: str = "arsenal-intel",
    bucket_name: str | None = None,
    account_id: str | None = None,
    api_token: str | None = None,
    client: httpx.Client | None = None,
) -> list[str]:
    """Upload snapshot.json (and dated archive) directly to Cloudflare R2 via REST API.

    Reuses the exact CLOUDFLARE_ACCOUNT_ID / CLOUDFLARE_API_TOKEN / R2_BUCKET_NAME secrets
    already configured for lyuboning.com.
    """
    resolved_bucket = (bucket_name or os.getenv("R2_BUCKET_NAME", "auto-news-digest")).strip()
    resolved_account = (account_id or os.getenv("CLOUDFLARE_ACCOUNT_ID", "")).strip()
    resolved_token = (api_token or os.getenv("CLOUDFLARE_API_TOKEN", "")).strip()
    clean_prefix = prefix.strip("/")

    if not BUCKET_NAME_RE.match(resolved_bucket):
        raise ValueError(f"无效的 R2_BUCKET_NAME: {resolved_bucket}")
    if not resolved_account or not resolved_token:
        raise RuntimeError("未配置 CLOUDFLARE_ACCOUNT_ID 或 CLOUDFLARE_API_TOKEN，无法上传快照到 R2。")

    raw_bytes = snapshot_path.read_bytes()
    date_slug = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    keys = [
        f"{clean_prefix}/snapshot.json" if clean_prefix else "snapshot.json",
        f"{clean_prefix}/archive/{date_slug}.json" if clean_prefix else f"archive/{date_slug}.json",
    ]

    owns_client = client is None
    http = client or httpx.Client(timeout=30.0)
    uploaded: list[str] = []
    try:
        for obj_key in keys:
            url = (
                f"https://api.cloudflare.com/client/v4/accounts/{resolved_account}"
                f"/r2/buckets/{resolved_bucket}/objects/{obj_key}"
            )
            resp = http.put(
                url,
                headers={
                    "Authorization": f"Bearer {resolved_token}",
                    "Content-Type": "application/json; charset=utf-8",
                },
                content=raw_bytes,
            )
            resp.raise_for_status()
            uploaded.append(f"{resolved_bucket}/{obj_key}")
    finally:
        if owns_client:
            http.close()

    return uploaded
