from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import httpx

from src.collectors.rss import format_http_error
from src.models import ClubConfig, FixtureItem, FixtureLoadSnapshot, RawNewsItem

FOOTBALL_DATA_BASE_URL = "https://api.football-data.org/v4"


def collect_football_data_snapshot(
    club: ClubConfig,
    api_key: str | None = None,
    now: datetime | None = None,
    client: httpx.Client | None = None,
) -> tuple[FixtureLoadSnapshot, list[RawNewsItem], list[str]]:
    """Fetch structured standings, recent form, and upcoming 14-day fixture congestion.

    Gracefully returns an unconfigured snapshot when FOOTBALL_DATA_API_KEY is empty.
    """
    ref_now = now or datetime.now(timezone.utc)
    resolved_key = (api_key if api_key is not None else os.getenv("FOOTBALL_DATA_API_KEY", "")).strip()
    if not resolved_key:
        return (
            FixtureLoadSnapshot(
                source="unconfigured",
                fetched_at=ref_now.isoformat(),
            ),
            [],
            [],
        )

    owns_client = client is None
    http = client or httpx.Client(
        timeout=15.0,
        headers={"X-Auth-Token": resolved_key, "Accept": "application/json"},
    )
    warnings: list[str] = []
    signals: list[RawNewsItem] = []

    position: int | None = None
    points: int | None = None
    played: int | None = None
    recent_results: list[FixtureItem] = []
    upcoming_fixtures: list[FixtureItem] = []
    form_tokens: list[str] = []

    try:
        # 1. Premier League table standing
        try:
            st_resp = http.get(f"{FOOTBALL_DATA_BASE_URL}/competitions/PL/standings")
            st_resp.raise_for_status()
            standings = st_resp.json().get("standings", [])
            for table in standings:
                if table.get("type") != "TOTAL":
                    continue
                for row in table.get("table", []):
                    team = row.get("team", {})
                    if int(team.get("id") or 0) == club.football_data_team_id:
                        position = int(row.get("position") or 0) or None
                        points = int(row.get("points") or 0)
                        played = int(row.get("playedGames") or 0)
                        break
        except Exception as exc:
            warnings.append(f"[Football-Data] 英超积分榜拉取失败: {format_http_error(exc)}")

        # 2. Recent & upcoming matches window (-21d to +21d)
        date_from = (ref_now - timedelta(days=21)).strftime("%Y-%m-%d")
        date_to = (ref_now + timedelta(days=21)).strftime("%Y-%m-%d")
        try:
            m_resp = http.get(
                f"{FOOTBALL_DATA_BASE_URL}/teams/{club.football_data_team_id}/matches",
                params={"dateFrom": date_from, "dateTo": date_to},
            )
            m_resp.raise_for_status()
            matches = m_resp.json().get("matches", [])

            prev_dt: datetime | None = None
            for m in matches:
                utc_str = m.get("utcDate") or ""
                if not utc_str:
                    continue
                dt = datetime.fromisoformat(utc_str.replace("Z", "+00:00"))
                rest_days = int((dt - prev_dt).total_seconds() // 86400) if prev_dt else None
                prev_dt = dt

                home_team = m.get("homeTeam", {})
                away_team = m.get("awayTeam", {})
                is_home = int(home_team.get("id") or 0) == club.football_data_team_id
                opponent = (away_team.get("shortName") or away_team.get("name") or "Opponent") if is_home else (
                    home_team.get("shortName") or home_team.get("name") or "Opponent"
                )
                comp = (m.get("competition", {}) or {}).get("code") or "MATCH"
                status = m.get("status") or ""

                if status == "FINISHED":
                    ft = (m.get("score", {}) or {}).get("fullTime", {}) or {}
                    hg, ag = ft.get("home"), ft.get("away")
                    our_g, opp_g = (hg, ag) if is_home else (ag, hg)
                    outcome = "W" if (our_g or 0) > (opp_g or 0) else ("D" if our_g == opp_g else "L")
                    form_tokens.append(outcome)
                    recent_results.append(
                        FixtureItem(
                            utc_date=utc_str,
                            competition=comp,
                            opponent=opponent,
                            is_home=is_home,
                            status=status,
                            result_str=f"{outcome} {our_g}-{opp_g}",
                            rest_days_before=rest_days,
                        )
                    )
                elif dt >= ref_now:
                    upcoming_fixtures.append(
                        FixtureItem(
                            utc_date=utc_str,
                            competition=comp,
                            opponent=opponent,
                            is_home=is_home,
                            status=status,
                            rest_days_before=rest_days,
                        )
                    )
        except Exception as exc:
            warnings.append(f"[Football-Data] 赛程数据拉取失败: {format_http_error(exc)}")
    finally:
        if owns_client:
            http.close()

    horizon_14d = ref_now + timedelta(days=14)
    matches_14d = sum(
        1
        for f in upcoming_fixtures
        if datetime.fromisoformat(f.utc_date.replace("Z", "+00:00")) <= horizon_14d
    )
    if matches_14d >= 4:
        congestion = "high"
    elif matches_14d == 3:
        congestion = "moderate"
    else:
        congestion = "low"

    form_str = "-".join(form_tokens[-5:])
    pos_part = f"英超第 {position} 名（{points} 分 / {played} 轮）" if position else "积分榜待同步"
    summary_zh = (
        f"{pos_part}，近况 {form_str or '暂无'}；未来 14 天共 {matches_14d} 场正式比赛（负荷等级：{congestion.upper()}）。"
    )

    snapshot = FixtureLoadSnapshot(
        source="football_data_api",
        fetched_at=ref_now.isoformat(),
        league_position=position,
        league_points=points,
        played_games=played,
        recent_form=form_str,
        upcoming_14d_matches=matches_14d,
        congestion_level=congestion,  # type: ignore[arg-type]
        summary_zh=summary_zh,
        recent_results=recent_results[-5:],
        upcoming_fixtures=upcoming_fixtures[:5],
    )

    if position or upcoming_fixtures:
        signals.append(
            RawNewsItem(
                club_id=club.id,
                title=f"赛事与负荷快照：{summary_zh}",
                summary=summary_zh,
                url=f"https://www.football-data.org/team/{club.football_data_team_id}/{ref_now.strftime('%Y-%m-%d')}",
                source_name="football-data.org API",
                source_type="football_data",
                default_dimension="performance",
                dimension="performance",
                tier="Official",
                tone="cautious" if congestion == "high" else "neutral",
                entities=["Arteta", "Fixture Load"],
                published_at=ref_now,
            )
        )

    return snapshot, signals, warnings
