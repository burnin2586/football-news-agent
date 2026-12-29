from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from src.collectors.football_data import collect_football_data_snapshot
from src.collectors.rss import collect_rss_for_club
from src.collectors.x_api import collect_x_for_clubs
from src.config_loader import load_app_config, load_baseline_config, load_hypotheses_seed
from src.delivery.email_sender import EmailDeliveryError, send_digest_email
from src.delivery.static_exporter import upload_snapshot_to_r2
from src.engine.briefing_detector import detect_coordinated_briefings, evaluate_baseline_alerts
from src.engine.financial_simulator import simulate_scr_scenario
from src.engine.inference import generate_strategic_report, run_hypothesis_inference
from src.main import run_generate_report, run_ingest_and_infer
from src.models import ClubConfig, RSSFeedConfig, RawNewsItem, SCRSimulationRequest
from src.processor.classifier import enrich_and_classify_items
from src.processor.filter import filter_and_deduplicate
from src.storage.db import IntelDatabase
from src.web.app import create_app


def test_configs_and_24m_contract_gate_alerts():
    app_cfg = load_app_config()
    baseline = load_baseline_config()
    hyp_seed = load_hypotheses_seed()

    assert [c.id for c in app_cfg.clubs] == ["arsenal"]
    assert len(baseline.squad) >= 15
    assert len(hyp_seed.hypotheses) >= 5

    alerts = evaluate_baseline_alerts(
        baseline.squad,
        baseline.financials,
        ref_date=date(2026, 12, 27),
    )
    assert alerts["scr_headroom_pct"] == pytest.approx(1.8)
    urgent_names = {p["name"] for p in alerts["urgent_core_renewals"]}
    assert "Martin Odegaard" in urgent_names
    assert "Kai Havertz" in urgent_names
    assert "Bukayo Saka" in alerts["pure_profit_assets"]
    assert "Ethan Nwaneri" in alerts["pure_profit_assets"]
    squad_names = {p.name for p in baseline.squad}
    assert "Gabriel Jesus" not in squad_names
    assert "Gabriel Martinelli" not in squad_names
    assert "Leandro Trossard" not in squad_names
    assert "Viktor Gyokeres" in squad_names
    assert "Bruno Guimaraes" in squad_names


def test_five_dimension_classifier_and_noise_filter():
    cfg = load_app_config()
    now = datetime(2026, 12, 27, 8, 0, tzinfo=timezone.utc)

    raw = [
        RawNewsItem(
            title="Swiss Ramble: Arsenal UEFA Squad Cost Ratio sits near 68% ahead of January",
            summary="Detailed breakdown of wage bill and amortisation headroom.",
            url="https://swissramble.substack.com/p/arsenal-finances-2026",
            source_name="Swiss Ramble",
            source_type="rss",
            tier="Tier 1",
            published_at=now - timedelta(hours=3),
        ),
        RawNewsItem(
            title="Andrea Berta opens formal contract extension talks with Bukayo Saka",
            summary="Arsenal sporting director accelerating renewal before summer.",
            url="https://www.nytimes.com/athletic/arsenal-berta-saka-deal",
            source_name="The Athletic",
            source_type="rss",
            author="David Ornstein",
            tier="Tier 1",
            published_at=now - timedelta(hours=2),
        ),
        RawNewsItem(
            title="Arsenal Supporters' Trust survey highlights ticket price and rotation concerns",
            summary="Matchgoing fans call for careful squad load management.",
            url="https://www.reddit.com/r/Gunners/comments/ast_survey",
            source_name="Reddit r/Gunners",
            source_type="reddit",
            tier="Community",
            published_at=now - timedelta(hours=4),
        ),
        # Blocked clickbait wrapped behind Google News
        RawNewsItem(
            title="Arsenal shock transfer rumor - CaughtOffside",
            summary="Clickbait",
            url="https://news.google.com/rss/articles/fake123",
            source_name="CaughtOffside (Google News)",
            source_type="rss",
            tier="Tier 2",
            published_at=now - timedelta(hours=1),
        ),
    ]

    filtered = filter_and_deduplicate(raw, cfg.settings, now=now)
    assert len(filtered) == 3
    classified = enrich_and_classify_items(filtered)
    by_url = {item.url: item for item in classified}

    assert by_url["https://swissramble.substack.com/p/arsenal-finances-2026"].dimension == "finance"
    assert by_url["https://www.nytimes.com/athletic/arsenal-berta-saka-deal"].dimension == "management"
    assert "Andrea Berta" in by_url["https://www.nytimes.com/athletic/arsenal-berta-saka-deal"].entities
    assert "Bukayo Saka" in by_url["https://www.nytimes.com/athletic/arsenal-berta-saka-deal"].entities
    assert by_url["https://www.reddit.com/r/Gunners/comments/ast_survey"].dimension == "community"


def test_sqlite_briefing_radar_hypothesis_engine_and_proposal_approval(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    db = IntelDatabase(tmp_path / "intel.db")
    db.sync_baseline_and_hypotheses(load_baseline_config(), load_hypotheses_seed())

    now = datetime.now(timezone.utc)
    signals = enrich_and_classify_items(
        [
            RawNewsItem(
                title="David Ornstein: Arsenal progressing well in new contract talks with Bukayo Saka",
                summary=" club confident of locking down winger.",
                url="https://theathletic.com/saka-contract-ornstein",
                source_name="The Athletic",
                source_type="rss",
                author="David Ornstein",
                tier="Tier 1",
                published_at=now - timedelta(hours=5),
            ),
            RawNewsItem(
                title="Sami Mokbel: Bukayo Saka agreed new contract framework in boost for Arsenal",
                summary="Saka signs new contract terms in principle after Berta talks.",
                url="https://bbc.co.uk/sport/saka-contract-mokbel",
                source_name="BBC Sport",
                source_type="rss",
                author="Sami Mokbel",
                tier="Tier 1",
                published_at=now - timedelta(hours=3),
            ),
        ]
    )

    inserted, _ = db.upsert_signals(signals)
    assert inserted == 2
    # Idempotent re-upsert inserts 0 duplicates
    inserted_again, _ = db.upsert_signals(signals)
    assert inserted_again == 0

    hyps, briefings, mode, warns = run_hypothesis_inference(db)
    assert mode == "rule_engine"
    assert warns == []

    # Two distinct Tier 1 journalists mentioned Bukayo Saka -> Coordinated Briefing Cluster!
    saka_clusters = [b for b in briefings if b.topic == "Bukayo Saka"]
    assert len(saka_clusters) == 1
    assert saka_clusters[0].highest_tier == "Tier 1"

    # H-CORE-RENEW confidence must rise above baseline (76%) with linked evidence
    renew_hyp = next(h for h in hyps if h.id == "H-CORE-RENEW")
    assert renew_hyp.confidence > renew_hyp.baseline_confidence
    assert renew_hyp.trend == "rising"
    assert len(renew_hyp.evidence) == 2

    # Rule proposal extractor should propose a squad baseline review for Bukayo Saka
    proposals = db.list_baseline_proposals(status="pending")
    assert any(p.target_key == "Bukayo Saka" for p in proposals)
    target_prop = next(p for p in proposals if p.target_key == "Bukayo Saka")
    decided = db.decide_baseline_proposal(target_prop.id, "approved")
    assert decided.status == "approved"
    saka_row = next(p for p in db.list_squad() if p.name == "Bukayo Saka")
    assert "已确认更新" in saka_row.notes


def test_llm_inference_rejects_hallucinated_proposal_urls(tmp_path: Path):
    db = IntelDatabase(tmp_path / "llm_intel.db")
    db.sync_baseline_and_hypotheses(load_baseline_config(), load_hypotheses_seed())
    now = datetime.now(timezone.utc)
    db.upsert_signals(
        enrich_and_classify_items(
            [
                RawNewsItem(
                    title="Arsenal eye loan move for winger Antonio Nusa in January",
                    summary="Club exploring opportunistic deal.",
                    url="https://bbc.co.uk/sport/arsenal-nusa",
                    source_name="BBC Sport",
                    source_type="rss",
                    tier="Tier 1",
                    published_at=now - timedelta(hours=2),
                )
            ]
        )
    )

    def mock_llm(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "assessments": [
                                        {
                                            "id": "H-JAN-ATTACK",
                                            "confidence": 81,
                                            "trend": "rising",
                                            "rationale": "BBC 披露冬窗关注 Nusa 且受限于 68.2% SCR，租借或分期补强概率明显上升。",
                                        }
                                    ],
                                    "proposals": [
                                        {
                                            "target_type": "squad",
                                            "target_key": "Bukayo Saka",
                                            "proposed_change": "幻觉假链接提案应被丢弃",
                                            "evidence_url": "https://fake.example.com/not-in-db",
                                        }
                                    ],
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            },
        )

    hyps, _, mode, _ = run_hypothesis_inference(
        db,
        api_key="test-llm-key",
        client=httpx.Client(transport=httpx.MockTransport(mock_llm)),
    )
    assert mode == "llm"
    jan_hyp = next(h for h in hyps if h.id == "H-JAN-ATTACK")
    assert jan_hyp.confidence == 81
    assert db.list_baseline_proposals(status="pending") == []


def test_football_data_connector_and_x_collector_degrade_cleanly(monkeypatch):
    monkeypatch.delenv("FOOTBALL_DATA_API_KEY", raising=False)
    monkeypatch.delenv("X_API_KEY", raising=False)
    cfg = load_app_config()
    snap, sigs, warns = collect_football_data_snapshot(cfg.clubs[0])
    assert snap.source == "unconfigured"
    assert sigs == []
    assert warns == []

    x_items, x_warns, x_en = collect_x_for_clubs(cfg.clubs, cfg.settings)
    assert x_items == []
    assert x_en is False
    assert any("X_API_KEY" in w for w in x_warns)


def test_email_delivery_resend_and_smtp_fallback(monkeypatch):
    monkeypatch.setenv("EMAIL_PROVIDER", "auto")
    monkeypatch.setenv("EMAIL_TO", "user@example.com")
    monkeypatch.setenv("RESEND_API_KEY", "re_key")

    def resend_fail(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="bad gateway")

    monkeypatch.setenv("SMTP_USER", "me@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", "app_pw")
    smtp_called = {}
    monkeypatch.setattr("src.delivery.email_sender.send_via_smtp", lambda **kw: smtp_called.update(kw))

    used = send_digest_email(
        "Strategic Report",
        "<p>Report</p>",
        "Report",
        client=httpx.Client(transport=httpx.MockTransport(resend_fail)),
    )
    assert used == "smtp"
    assert smtp_called["smtp_user"] == "me@gmail.com"

    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    monkeypatch.delenv("SMTP_USER", raising=False)
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)
    with pytest.raises(EmailDeliveryError):
        send_digest_email("Report", "<p>x</p>", "x")


def test_fastapi_workbench_endpoints_and_report_generation(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    db_file = tmp_path / "web_intel.db"
    fixture_file = tmp_path / "fixture.json"
    now = datetime.now(timezone.utc)
    fixture_file.write_text(
        json.dumps(
            [
                {
                    "club_id": "arsenal",
                    "title": "Ornstein: Andrea Berta prepares summer release clause move while monitoring Saka load",
                    "summary": "Arsenal sporting director laying early groundwork.",
                    "url": "https://theathletic.com/arsenal-berta-summer-plan",
                    "source_name": "The Athletic",
                    "source_type": "rss",
                    "author": "David Ornstein",
                    "tier": "Tier 1",
                    "published_at": (now - timedelta(hours=3)).isoformat(),
                }
            ]
        ),
        encoding="utf-8",
    )

    db = IntelDatabase(db_file)
    db.sync_baseline_and_hypotheses(load_baseline_config(), load_hypotheses_seed())
    stats = run_ingest_and_infer(db=db, fixture_path=fixture_file)
    assert stats["newly_inserted"] == 1

    rep = run_generate_report(db=db, output_dir=tmp_path / "out", send_email=False)
    assert "阿森纳周期观察简报" in rep.title
    assert (tmp_path / "out" / "latest_report.md").is_file()

    app = create_app(db_path=db_file)

    async def exercise_api():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_home = await client.get("/")
            assert r_home.status_code == 200
            assert "阿森纳五维战略情报与动作推演工作台" in r_home.text

            r_ov = await client.get("/api/overview")
            assert r_ov.status_code == 200
            ov = r_ov.json()
            assert ov["total_signals_7d"] == 1
            assert len(ov["hypotheses"]) >= 5

            r_base = await client.get("/api/baseline")
            assert r_base.status_code == 200
            assert len(r_base.json()["squad"]) >= 15

            r_create = await client.post(
                "/api/hypotheses",
                json={
                    "id": "H-CUSTOM-LW",
                    "title": "夏窗引进左边锋新主力",
                    "category": "引援策略",
                    "action_window": "2027 夏窗",
                    "initial_confidence": 65,
                    "trigger_indicators": ["nusa", "williams"],
                },
            )
            assert r_create.status_code == 200
            assert r_create.json()["id"] == "H-CUSTOM-LW"

            r_reps = await client.get("/api/reports")
            assert r_reps.status_code == 200
            assert len(r_reps.json()) == 1

    asyncio.run(exercise_api())


def test_strict_publisher_whitelist_drops_unknown_aggregators():
    cfg = load_app_config()
    club = ClubConfig(
        id="arsenal",
        name_zh="阿森纳",
        name_en="Arsenal",
        keywords=["arsenal", "saka"],
        rss_feeds=[
            RSSFeedConfig(
                name="Google News - Strict",
                url="https://news.google.com/rss/search?q=Arsenal",
                default_tier="Community",
                default_dimension="media",
                require_keyword_match=True,
                strict_publisher_whitelist=True,
            )
        ],
    )
    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <item>
    <title>Arsenal eye January winger - BBC</title>
    <link>https://news.google.com/rss/articles/bbc1</link>
    <source url="https://www.bbc.co.uk">BBC</source>
  </item>
  <item>
    <title>Arsenal boss stays cautious over Saka - Mid-Day</title>
    <link>https://news.google.com/rss/articles/midday1</link>
    <source url="https://www.mid-day.com">Mid-Day</source>
  </item>
  <item>
    <title>Arsenal predicted XI - VAVEL.com</title>
    <link>https://news.google.com/rss/articles/vavel1</link>
    <source url="https://www.vavel.com">VAVEL.com</source>
  </item>
</channel></rss>"""

    mock_client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, text=rss_xml)))
    items, warns = collect_rss_for_club(
        club,
        client=mock_client,
        trusted_publishers=cfg.settings.trusted_publishers,
    )
    assert warns == []
    assert len(items) == 1
    assert "BBC" in items[0].source_name
    assert items[0].tier == "Tier 1"


def test_scr_financial_simulator_pure_profit_and_breach_detection():
    baseline = load_baseline_config()

    # 1. Heavy £75m striker + £230k/wk without sales -> must breach 70% UEFA SCR cap
    breach_res = simulate_scr_scenario(
        baseline.financials,
        baseline.squad,
        SCRSimulationRequest(
            incoming_fee_gbp_m=75.0,
            incoming_contract_years=7,  # capped at 5y amortization by rule!
            incoming_weekly_wage_gbp=230000,
        ),
    )
    assert breach_res.verdict == "breach"
    assert breach_res.projected_scr_pct > 70.0
    # 75 * 1.08 / 5 = 16.2m/yr (verifies 5-year cap even when 7-year contract requested)
    assert breach_res.incoming_annual_amort_m == pytest.approx(16.2)

    # 2. Selling academy pure-profit player books £0 book value & 100% PSR profit
    pure_profit_res = simulate_scr_scenario(
        baseline.financials,
        baseline.squad,
        SCRSimulationRequest(
            outgoing_player_name="Bukayo Saka",
            outgoing_sale_fee_gbp_m=100.0,
        ),
    )
    assert pure_profit_res.outgoing_book_value_m == 0.0
    assert pure_profit_res.psr_profit_on_sale_m == 100.0
    assert pure_profit_res.verdict == "feasible"

    # 3. Selling purchased player (Mikel Merino, £13.5m book value) at £25m yields £11.5m PSR profit
    merino_res = simulate_scr_scenario(
        baseline.financials,
        baseline.squad,
        SCRSimulationRequest(
            outgoing_player_name="Mikel Merino",
            outgoing_sale_fee_gbp_m=25.0,
        ),
    )
    assert merino_res.outgoing_book_value_m == pytest.approx(13.5)
    assert merino_res.psr_profit_on_sale_m == pytest.approx(11.5)


def test_v21_manual_dropin_resolution_track_record_and_static_export(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    db_file = tmp_path / "v21.db"
    dist_dir = tmp_path / "dist"
    app = create_app(db_path=db_file, dist_dir=dist_dir)

    async def exercise_v21():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Manual OSINT Drop-in
            r_man = await client.post(
                "/api/signals/manual",
                json={
                    "title": "Swiss Ramble: Arsenal commercial revenue surge improves UEFA SCR headroom",
                    "summary": "Wage bill stable while UCL revenue rises £20m.",
                    "source_name": "Swiss Ramble",
                    "dimension": "finance",
                    "tier": "Tier 1",
                },
            )
            assert r_man.status_code == 200
            assert r_man.json()["inserted"] == 1
            assert r_man.json()["signal"]["dimension"] == "finance"

            # 2. Backend SCR Simulator endpoint
            r_sim = await client.post(
                "/api/simulator/scr",
                json={
                    "incoming_fee_gbp_m": 25.0,
                    "incoming_contract_years": 5,
                    "incoming_weekly_wage_gbp": 100000,
                },
            )
            assert r_sim.status_code == 200
            assert r_sim.json()["verdict"] in ("feasible", "tight", "breach")

            # 3. Resolve two hypotheses and check weighted track-record hit rate
            r_res1 = await client.post(
                "/api/hypotheses/H-JAN-ATTACK/resolve",
                json={"status": "confirmed", "resolution_note": "冬窗成功以租借附选项引进边锋"},
            )
            assert r_res1.status_code == 200
            assert r_res1.json()["track_record"]["weighted_hit_rate_pct"] == 100.0

            r_res2 = await client.post(
                "/api/hypotheses/H-BERTA-SUMMER/resolve",
                json={"status": "partial", "resolution_note": "仅部分前置推进"},
            )
            assert r_res2.status_code == 200
            # (1 confirmed + 0.5 partial) / 2 = 75.0%
            assert r_res2.json()["track_record"]["weighted_hit_rate_pct"] == 75.0

            # 4. Export read-only static site
            r_exp = await client.post("/api/export-static")
            assert r_exp.status_code == 200
            idx_html = (dist_dir / "index.html").read_text(encoding="utf-8")
            snap_data = json.loads((dist_dir / "snapshot.json").read_text(encoding="utf-8"))
            assert "window.__STATIC_MODE__ = true;" in idx_html
            assert snap_data["read_only"] is True
            assert snap_data["overview"]["track_record"]["weighted_hit_rate_pct"] == 75.0
            assert snap_data["baseline"]["proposals"] == []

    asyncio.run(exercise_v21())


def test_r2_snapshot_uploader_puts_latest_and_dated_archive(tmp_path: Path):
    snap_file = tmp_path / "snapshot.json"
    snap_file.write_text('{"read_only": true}', encoding="utf-8")

    put_urls: list[str] = []

    def cf_handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT"
        assert request.headers.get("Authorization") == "Bearer cf-test-token"
        put_urls.append(str(request.url))
        return httpx.Response(200, json={"success": True})

    uploaded = upload_snapshot_to_r2(
        snapshot_path=snap_file,
        prefix="arsenal-intel",
        bucket_name="auto-news-digest",
        account_id="acct123",
        api_token="cf-test-token",
        client=httpx.Client(transport=httpx.MockTransport(cf_handler)),
    )
    assert len(uploaded) == 2
    assert uploaded[0] == "auto-news-digest/arsenal-intel/snapshot.json"
    assert uploaded[1].startswith("auto-news-digest/arsenal-intel/archive/")
    assert "accounts/acct123/r2/buckets/auto-news-digest/objects/arsenal-intel/snapshot.json" in put_urls[0]
