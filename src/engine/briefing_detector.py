from __future__ import annotations

from collections import defaultdict
from datetime import date

from src.collectors.rss import TIER_RANK
from src.models import (
    BriefingCluster,
    FinancialBaseline,
    FixtureLoadSnapshot,
    PlayerMetricsRecord,
    SquadPlayer,
    StoredSignal,
    TierLevel,
)

EXCLUDED_BRIEFING_ENTITIES = {"Mikel Arteta"}


def detect_coordinated_briefings(
    signals: list[StoredSignal],
    min_distinct_sources: int = 2,
) -> list[BriefingCluster]:
    """Detect topics/players mentioned by >=2 distinct Official/Tier 1/Tier 2 sources within window."""
    grouped: dict[str, list[StoredSignal]] = defaultdict(list)
    for sig in signals:
        if sig.tier == "Community":
            continue
        for ent in sig.entities:
            if ent in EXCLUDED_BRIEFING_ENTITIES:
                continue
            grouped[ent].append(sig)

    clusters: list[BriefingCluster] = []
    for topic, topic_sigs in grouped.items():
        distinct_sources: list[str] = []
        seen_src: set[str] = set()
        for s in topic_sigs:
            label = (s.author or s.source_name).strip()
            key = label.lower()
            if label and key not in seen_src:
                seen_src.add(key)
                distinct_sources.append(label)

        if len(distinct_sources) < min_distinct_sources:
            continue

        best_tier: TierLevel = min((s.tier for s in topic_sigs), key=lambda t: TIER_RANK[t])
        sample_urls = list(dict.fromkeys(s.url for s in topic_sigs))[:3]
        clusters.append(
            BriefingCluster(
                topic=topic,
                signal_count=len(topic_sigs),
                distinct_sources=distinct_sources[:5],
                highest_tier=best_tier,
                interpretation=(
                    f"近 7 天有 {len(distinct_sources)} 家靠谱媒体（最高 {best_tier}）不约而同提到 {topic}，"
                    "往往意味着俱乐部或经纪人在释放口风试探市场。"
                ),
                sample_urls=sample_urls,
            )
        )

    clusters.sort(key=lambda c: (TIER_RANK[c.highest_tier], -len(c.distinct_sources), -c.signal_count))
    return clusters


def evaluate_baseline_alerts(
    squad: list[SquadPlayer],
    financials: FinancialBaseline | None,
    fixture_snapshot: FixtureLoadSnapshot | None = None,
    ref_date: date | None = None,
    player_metrics: dict[str, PlayerMetricsRecord] | None = None,
) -> dict:
    today = ref_date or date.today()
    metrics_map = player_metrics or {}
    urgent_core_renewals: list[dict] = []
    monetization_candidates: list[dict] = []
    pure_profit_assets: list[str] = []
    high_load_starters: list[str] = []
    injured_players: list[dict] = []

    for p in squad:
        months = p.months_remaining(today)
        m = metrics_map.get(p.name)
        effective_load = m.computed_load_risk if (m and m.sources) else p.minute_load_risk
        if p.is_academy_pure_profit:
            pure_profit_assets.append(p.name)
        if effective_load == "high":
            high_load_starters.append(p.name)
        if m and m.availability_status in ("i", "d") and m.injury_news:
            injured_players.append(
                {
                    "name": p.name,
                    "status": m.availability_status,
                    "chance_of_playing_pct": m.chance_of_playing_pct,
                    "news": m.injury_news,
                }
            )

        if months <= 24:
            entry = {
                "name": p.name,
                "position": p.position,
                "months_remaining": months,
                "contract_expiry": p.contract_expiry,
                "weekly_wage_gbp": p.est_weekly_wage_gbp,
                "book_value_gbp_m": p.est_book_value_gbp_m,
                "role": p.role,
            }
            if p.role in ("core_pillar", "core_starter", "rising_core"):
                urgent_core_renewals.append(entry)
            else:
                monetization_candidates.append(entry)

    scr_margin = None
    if financials is not None:
        scr_margin = round(financials.uefa_scr_limit_pct - financials.uefa_scr_est_pct, 1)

    congestion = fixture_snapshot.congestion_level if fixture_snapshot else "unknown"
    return {
        "scr_headroom_pct": scr_margin,
        "urgent_core_renewals": urgent_core_renewals,
        "monetization_candidates": monetization_candidates,
        "pure_profit_assets": pure_profit_assets,
        "high_load_starters": high_load_starters,
        "injured_players": injured_players,
        "fixture_congestion": congestion,
    }
