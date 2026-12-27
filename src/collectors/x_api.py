from __future__ import annotations

import os
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx

from src.collectors.rss import TIER_RANK, matches_club_keywords, strip_html
from src.models import ClubConfig, GlobalSettings, JournalistConfig, RawNewsItem

DEFAULT_X_API_BASE_URL = "https://api.twitterapi.io"


def _parse_x_timestamp(raw_ts: str | None) -> datetime:
    if not raw_ts:
        return datetime.now(timezone.utc)
    # Try ISO 8601 first
    try:
        dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    # Try RFC 2822 / Twitter classic format: "Wed Oct 10 20:19:24 +0000 2018"
    try:
        dt = parsedate_to_datetime(raw_ts)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)


def _extract_tweets(payload: dict) -> list[dict]:
    """Support common twitterapi.io response envelopes."""
    if isinstance(payload.get("tweets"), list):
        return payload["tweets"]
    data = payload.get("data")
    if isinstance(data, dict) and isinstance(data.get("tweets"), list):
        return data["tweets"]
    if isinstance(data, list):
        return data
    return []


def collect_x_for_clubs(
    clubs: list[ClubConfig],
    settings: GlobalSettings,
    api_key: str | None = None,
    base_url: str | None = None,
    client: httpx.Client | None = None,
) -> tuple[list[RawNewsItem], list[str], bool]:
    """Optional pay-as-you-go X API collector.

    Returns (items, warnings, x_api_enabled).
    Gracefully skips without error when X_API_KEY is empty.
    """
    resolved_key = (api_key if api_key is not None else os.getenv("X_API_KEY", "")).strip()
    if not resolved_key:
        return (
            [],
            ["未配置 X_API_KEY，本次自动跳过 X API 采集，仅使用零成本信源。"],
            False,
        )

    resolved_base = (
        base_url if base_url is not None else os.getenv("X_API_BASE_URL", DEFAULT_X_API_BASE_URL)
    ).rstrip("/")

    # Deduplicate handles across clubs so shared journalists (e.g. FabrizioRomano) are polled once
    handle_map: dict[str, tuple[JournalistConfig, list[ClubConfig]]] = {}
    for club in clubs:
        for journalist in club.journalists:
            key = journalist.x_handle.lstrip("@").lower()
            if not key:
                continue
            if key not in handle_map:
                handle_map[key] = (journalist, [club])
            else:
                existing_j, assigned_clubs = handle_map[key]
                best_j = existing_j if TIER_RANK[existing_j.tier] <= TIER_RANK[journalist.tier] else journalist
                if club not in assigned_clubs:
                    assigned_clubs.append(club)
                handle_map[key] = (best_j, assigned_clubs)

    handles_to_poll = list(handle_map.items())[: settings.x_api_max_handles_per_run]
    warnings: list[str] = []
    if len(handle_map) > settings.x_api_max_handles_per_run:
        warnings.append(
            f"[X API] 白名单记者数({len(handle_map)})超过单次上限({settings.x_api_max_handles_per_run})，已自动截断控成本。"
        )

    items: list[RawNewsItem] = []
    owns_client = client is None
    http = client or httpx.Client(
        timeout=15.0,
        headers={"X-API-Key": resolved_key, "Accept": "application/json"},
    )

    try:
        endpoint = f"{resolved_base}/twitter/user/last_tweets"
        for handle, (journalist, assigned_clubs) in handles_to_poll:
            try:
                resp = http.get(endpoint, params={"userName": handle})
                resp.raise_for_status()
                payload = resp.json()
            except Exception as exc:
                warnings.append(f"[X API] @{handle} 拉取失败: {exc}")
                continue

            tweets = _extract_tweets(payload)[: settings.x_api_max_tweets_per_handle]
            for tw in tweets:
                text = strip_html(tw.get("text") or tw.get("full_text") or "")
                if not text:
                    continue
                # Skip bare replies unless mentioning a tracked club
                is_reply = bool(tw.get("isReply") or tw.get("in_reply_to_status_id"))
                tweet_id = str(tw.get("id") or "")
                tweet_url = (tw.get("url") or "").strip() or (
                    f"https://x.com/{handle}/status/{tweet_id}" if tweet_id else f"https://x.com/{handle}"
                )
                published_at = _parse_x_timestamp(tw.get("createdAt") or tw.get("created_at"))
                likes = int(tw.get("likeCount") or tw.get("favorite_count") or 0)

                matched_clubs = [c for c in assigned_clubs if matches_club_keywords(text, c)]
                # If a club-exclusive beat reporter posts a short non-reply update without repeating club name,
                # skip ambiguous replies and require keyword match for multi-club reporters (e.g. Romano/Ornstein).
                if not matched_clubs:
                    if is_reply or len(assigned_clubs) > 1:
                        continue
                    # For single-club beat writers, still require keyword match to avoid off-topic personal tweets
                    continue

                headline = text.split("\n")[0][:180]
                for target_club in matched_clubs:
                    club_j = next(
                        (j for j in target_club.journalists if j.x_handle.lstrip("@").lower() == handle),
                        journalist,
                    )
                    items.append(
                        RawNewsItem(
                            club_id=target_club.id,
                            title=headline,
                            summary=text[:600],
                            url=tweet_url,
                            source_name=f"X @{club_j.x_handle} ({club_j.outlet})",
                            source_type="x_api",
                            author=club_j.name,
                            tier=club_j.tier,
                            published_at=published_at,
                            score=likes,
                        )
                    )
    finally:
        if owns_client:
            http.close()

    return items, warnings, True
