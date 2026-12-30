from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import uvicorn
from dotenv import load_dotenv

from src.collectors.football_data import collect_football_data_snapshot
from src.collectors.player_stats import collect_player_metrics_bundle
from src.collectors.reddit import collect_reddit_for_club
from src.collectors.rss import collect_rss_for_club
from src.collectors.x_api import collect_x_for_clubs
from src.config_loader import (
    DEFAULT_BASELINE_PATH,
    DEFAULT_CONFIG_PATH,
    DEFAULT_HYPOTHESES_PATH,
    load_app_config,
    load_baseline_config,
    load_hypotheses_seed,
)
from src.delivery.email_sender import send_digest_email
from src.delivery.static_exporter import DEFAULT_DIST_DIR, export_static_site, upload_snapshot_to_r2
from src.engine.inference import generate_strategic_report, run_hypothesis_inference
from src.models import RawNewsItem, StrategicReportRecord
from src.processor.classifier import enrich_and_classify_items
from src.processor.filter import filter_and_deduplicate
from src.storage.db import IntelDatabase

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "output"


def _load_fixture_items(path: Path) -> list[RawNewsItem]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return [RawNewsItem.model_validate(row) for row in data]


def ensure_initialized_db(
    db_path: Path | None = None,
    overwrite_baseline: bool = False,
) -> IntelDatabase:
    db = IntelDatabase(db_path)
    baseline = load_baseline_config(DEFAULT_BASELINE_PATH)
    hyp_seed = load_hypotheses_seed(DEFAULT_HYPOTHESES_PATH)
    db.sync_baseline_and_hypotheses(baseline, hyp_seed, overwrite=overwrite_baseline)
    return db


def run_sync_players(
    db: IntelDatabase | None = None,
    force_tm_refresh: bool = False,
    now: datetime | None = None,
) -> tuple[dict, list[RawNewsItem]]:
    """Sync 3-source Arsenal player stats (FPL + ESPN 4-comp + Transfermarkt JSON) into SQLite."""
    intel_db = db or ensure_initialized_db()
    squad = intel_db.list_squad()
    existing_metrics = intel_db.get_player_metrics_map()
    cached_espn = intel_db.load_espn_match_cache()
    prev_meta = intel_db.get_player_stats_meta()

    merged, new_espn, proposals, perf_signals, meta = collect_player_metrics_bundle(
        squad=squad,
        existing_metrics=existing_metrics,
        cached_espn_matches=cached_espn,
        last_tm_sync_at=prev_meta.last_tm_sync_at if prev_meta else "",
        force_tm_refresh=force_tm_refresh,
        now=now,
    )
    intel_db.upsert_player_metrics(merged)
    intel_db.save_espn_match_cache(new_espn)

    added_proposals = 0
    for prop in proposals:
        if intel_db.add_baseline_proposal(
            target_type=prop["target_type"],
            target_key=prop["target_key"],
            proposed_change=prop["proposed_change"],
            evidence_url=prop["evidence_url"],
            evidence_title=prop["evidence_title"],
        ):
            added_proposals += 1

    meta = meta.model_copy(update={"reconciliation_proposals_created": added_proposals})
    intel_db.save_player_stats_meta(meta)

    return (
        {
            "fpl_ok": meta.fpl_ok,
            "espn_ok": meta.espn_ok,
            "tm_ok": meta.tm_ok,
            "matched_players": meta.matched_players,
            "espn_cached_matches": meta.espn_cached_matches,
            "new_espn_matches": len(new_espn),
            "reconciliation_proposals_created": added_proposals,
            "warnings": meta.warnings,
        },
        perf_signals,
    )


def run_ingest_and_infer(
    db: IntelDatabase | None = None,
    config_path: Path = DEFAULT_CONFIG_PATH,
    disable_x: bool = False,
    lookback_hours: int | None = None,
    fixture_path: Path | None = None,
    skip_player_stats: bool = False,
) -> dict:
    """Ingest 5-dimension signals into SQLite and run hypothesis inference."""
    load_dotenv(PROJECT_ROOT / ".env")
    intel_db = db or ensure_initialized_db()
    app_cfg = load_app_config(config_path)
    arsenal = app_cfg.clubs[0]

    env_lookback = os.getenv("LOOKBACK_HOURS", "").strip()
    resolved_lookback = lookback_hours or (
        int(env_lookback) if env_lookback.isdigit() else app_cfg.settings.lookback_hours
    )

    now_utc = datetime.now(timezone.utc)
    warnings: list[str] = []
    raw_items: list[RawNewsItem] = []
    x_enabled = False

    if fixture_path is not None:
        raw_items.extend(_load_fixture_items(fixture_path))
        warnings.append(f"使用本地离线测试数据: {fixture_path.name}")
    else:
        rss_items, rss_warns = collect_rss_for_club(
            arsenal,
            trusted_publishers=app_cfg.settings.trusted_publishers,
        )
        raw_items.extend(rss_items)
        warnings.extend(rss_warns)

        reddit_items, reddit_warns = collect_reddit_for_club(arsenal)
        raw_items.extend(reddit_items)
        warnings.extend(reddit_warns)

        snap, fd_items, fd_warns = collect_football_data_snapshot(arsenal, now=now_utc)
        intel_db.save_fixture_snapshot(snap)
        raw_items.extend(fd_items)
        warnings.extend(fd_warns)

        if not skip_player_stats:
            ps_summary, ps_signals = run_sync_players(db=intel_db, now=now_utc)
            raw_items.extend(ps_signals)
            warnings.extend(ps_summary["warnings"])

        if not disable_x:
            x_items, x_warns, x_enabled = collect_x_for_clubs([arsenal], app_cfg.settings)
            raw_items.extend(x_items)
            warnings.extend(x_warns)

    filtered = filter_and_deduplicate(
        raw_items,
        app_cfg.settings,
        now=now_utc,
        lookback_hours=resolved_lookback,
    )
    classified = enrich_and_classify_items(filtered)
    newly_inserted, stored = intel_db.upsert_signals(classified)

    hypotheses, briefings, engine_mode, inf_warns = run_hypothesis_inference(intel_db)
    warnings.extend(inf_warns)
    dim_counts = intel_db.count_signals_by_dimension(days=7)

    return {
        "raw_fetched": len(raw_items),
        "filtered_batch": len(classified),
        "newly_inserted": newly_inserted,
        "dimension_counts_7d": dim_counts,
        "briefing_clusters": len(briefings),
        "hypotheses_count": len(hypotheses),
        "engine_mode": engine_mode,
        "x_api_enabled": x_enabled,
        "warnings": warnings,
    }


def run_generate_report(
    db: IntelDatabase | None = None,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    send_email: bool = False,
) -> StrategicReportRecord:
    load_dotenv(PROJECT_ROOT / ".env")
    intel_db = db or ensure_initialized_db()
    tz_name = os.getenv("DIGEST_TIMEZONE", "Asia/Shanghai")
    report = generate_strategic_report(intel_db, tz_name=tz_name)

    output_dir.mkdir(parents=True, exist_ok=True)
    md_path = output_dir / "latest_report.md"
    html_path = output_dir / "latest_report.html"
    md_path.write_text(report.markdown_body, encoding="utf-8")
    html_path.write_text(report.html_body, encoding="utf-8")

    print(f"[OK] 战略推演研报已生成 (#{report.id}) -> {md_path}")
    print(f"[OK] HTML 预览 -> {html_path}")

    if send_email:
        provider = send_digest_email(
            subject=report.title,
            html_body=report.html_body,
            text_body=report.markdown_body,
        )
        print(f"[OK] 研报已通过 {provider} 邮件通道发出。")

    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Arsenal Strategic Intelligence & Action Prediction Platform (v2)"
    )
    sub = parser.add_subparsers(dest="command")

    # 1. init-db
    p_init = sub.add_parser("init-db", help="Initialize SQLite database and sync baseline + hypotheses.")
    p_init.add_argument(
        "--reset-baseline",
        action="store_true",
        help="Overwrite SQLite baseline & hypotheses from YAML config files.",
    )

    # 2. ingest
    p_ing = sub.add_parser("ingest", help="Collect 5-dimension signals and update hypothesis inference.")
    p_ing.add_argument("--no-x", action="store_true", help="Disable optional X API collector.")
    p_ing.add_argument("--lookback-hours", type=int, default=None, help="Override lookback window in hours.")
    p_ing.add_argument("--fixture", type=Path, default=None, help="Offline JSON fixture of RawNewsItem list.")

    # 3. report
    p_rep = sub.add_parser("report", help="Generate periodic 5-dimension strategic report (and optional email).")
    p_rep.add_argument("--send", action="store_true", help="Send generated report via Resend / Gmail SMTP.")
    p_rep.add_argument("--ingest-first", action="store_true", help="Run 5-dimension ingest before generating report.")
    p_rep.add_argument("--no-x", action="store_true", help="Disable X API when --ingest-first is used.")

    # 4. serve
    p_srv = sub.add_parser("serve", help="Start local FastAPI intelligence workbench.")
    p_srv.add_argument("--host", type=str, default=None, help="Bind host (default 127.0.0.1).")
    p_srv.add_argument("--port", type=int, default=None, help="Bind port (default 8000).")

    # 5. export-static
    p_exp = sub.add_parser("export-static", help="Export read-only static site & optionally upload snapshot to Cloudflare R2.")
    p_exp.add_argument("--out-dir", type=Path, default=DEFAULT_DIST_DIR, help="Output directory (default: dist/).")
    p_exp.add_argument("--upload-r2", action="store_true", help="Upload snapshot.json directly to Cloudflare R2 bucket.")
    p_exp.add_argument("--r2-prefix", type=str, default="arsenal-intel", help="R2 object key prefix (default: arsenal-intel).")

    # 6. sync-players
    p_ply = sub.add_parser("sync-players", help="Sync 3-source Arsenal player stats (FPL + ESPN 4-comp + Transfermarkt JSON).")
    p_ply.add_argument("--force-tm", action="store_true", help="Force refresh Transfermarkt squad/contract/market-value data.")

    return parser


def main(argv: list[str] | None = None) -> int:
    load_dotenv(PROJECT_ROOT / ".env")
    args = build_parser().parse_args(argv)
    cmd = args.command or "ingest"

    if cmd == "init-db":
        db = ensure_initialized_db(overwrite_baseline=getattr(args, "reset_baseline", False))
        print(f"[OK] 状态库已初始化并同步基准账本 -> {db.db_path}")
        print(f"  - 一线队阵容基准: {len(db.list_squad())} 人")
        print(f"  - 活跃推演命题: {len(db.list_hypotheses())} 条")
        return 0

    if cmd == "ingest":
        db = ensure_initialized_db()
        stats = run_ingest_and_infer(
            db=db,
            disable_x=getattr(args, "no_x", False),
            lookback_hours=getattr(args, "lookback_hours", None),
            fixture_path=getattr(args, "fixture", None),
        )
        print(
            f"[OK] 五维采集与推演完成（引擎: {stats['engine_mode']}） | "
            f"原始 {stats['raw_fetched']} -> 清洗 {stats['filtered_batch']} -> 新增入库 {stats['newly_inserted']}"
        )
        print(f"  - 近7日五维信号分布: {stats['dimension_counts_7d']}")
        print(f"  - 协同放风簇: {stats['briefing_clusters']} 个 | 活跃推演命题: {stats['hypotheses_count']} 条")
        for w in stats["warnings"]:
            print(f"  [!] {w}")
        return 0

    if cmd == "report":
        db = ensure_initialized_db()
        if getattr(args, "ingest_first", False):
            run_ingest_and_infer(db=db, disable_x=getattr(args, "no_x", False))
        run_generate_report(db=db, send_email=getattr(args, "send", False))
        return 0

    if cmd == "serve":
        ensure_initialized_db()
        host = args.host or os.getenv("WEB_HOST", "127.0.0.1")
        port = args.port or int(os.getenv("WEB_PORT", "8000"))
        print(f"[OK] 启动阿森纳战略情报工作台 -> http://{host}:{port}")
        uvicorn.run("src.web.app:create_app", factory=True, host=host, port=port, reload=False)
        return 0

    if cmd == "export-static":
        db = ensure_initialized_db()
        tz_name = os.getenv("DIGEST_TIMEZONE", "Asia/Shanghai")
        idx_path, snap_path = export_static_site(db, out_dir=args.out_dir, tz_name=tz_name)
        print(f"[OK] 只读静态展示站已导出 -> {idx_path}")
        print(f"[OK] 公开快照数据 -> {snap_path}")
        if getattr(args, "upload_r2", False):
            uploaded = upload_snapshot_to_r2(snap_path, prefix=args.r2_prefix)
            for key in uploaded:
                print(f"[OK] 快照已上传 Cloudflare R2 -> {key}")
        return 0

    if cmd == "sync-players":
        db = ensure_initialized_db()
        summary, _ = run_sync_players(db=db, force_tm_refresh=getattr(args, "force_tm", False))
        print(
            f"[OK] 三源球员数据同步完成 | FPL={summary['fpl_ok']} ESPN={summary['espn_ok']} TM={summary['tm_ok']} | "
            f"匹配 {summary['matched_players']} 人 | ESPN 缓存 {summary['espn_cached_matches']} 场 "
            f"(新增 {summary['new_espn_matches']} 场) | 新增账本对账提案 {summary['reconciliation_proposals_created']} 条"
        )
        for w in summary["warnings"]:
            print(f"  [!] {w}")
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
