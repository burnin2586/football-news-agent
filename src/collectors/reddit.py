from __future__ import annotations

import calendar
from datetime import datetime, timezone

import feedparser
import httpx

from src.collectors.rss import TIER_RANK, format_http_error, match_journalist, strip_html
from src.models import ClubConfig, RawNewsItem, TierLevel

REDDIT_USER_AGENT = "python:football-news-agent:v0.1 (personal digest reader)"


def _infer_tier_from_flair(flair: str) -> TierLevel:
    lowered = flair.lower()
    if "official" in lowered:
        return "Official"
    if "tier 1" in lowered or "t1" == lowered.strip():
        return "Tier 1"
    if "tier 2" in lowered or "t2" == lowered.strip():
        return "Tier 2"
    return "Community"


def _flair_matches(flair: str, patterns: list[str]) -> bool:
    if not flair:
        return False
    lowered = flair.lower()
    return any(p.lower() in lowered for p in patterns)


def _collect_reddit_rss_fallback(
    club: ClubConfig,
    http: httpx.Client,
) -> tuple[list[RawNewsItem], list[str]]:
    assert club.reddit is not None
    sub = club.reddit.subreddit
    url = f"https://www.reddit.com/r/{sub}/.rss"
    items: list[RawNewsItem] = []
    warnings: list[str] = []

    try:
        resp = http.get(url)
        resp.raise_for_status()
    except Exception as exc:
        warnings.append(f"[Reddit] r/{sub} RSS 降级拉取受限({format_http_error(exc)})")
        return items, warnings

    parsed = feedparser.parse(resp.text)
    for entry in parsed.entries[: club.reddit.limit]:
        title = strip_html(entry.get("title", ""))
        link = (entry.get("link") or "").strip()
        if not title or not link:
            continue
        summary = strip_html(entry.get("summary") or "")
        matched_j = match_journalist(f"{title} {summary}", club.journalists)
        tier: TierLevel = matched_j.tier if matched_j else "Community"
        published = datetime.now(timezone.utc)
        for field in ("published_parsed", "updated_parsed"):
            if entry.get(field) is not None:
                published = datetime.fromtimestamp(calendar.timegm(entry[field]), tz=timezone.utc)
                break

        items.append(
            RawNewsItem(
                club_id=club.id,
                title=title,
                summary=summary[:400],
                url=link,
                source_name=f"Reddit r/{sub}",
                source_type="reddit",
                default_dimension="community" if tier == "Community" else "media",
                author=matched_j.name if matched_j else strip_html(entry.get("author", "")),
                tier=tier,
                published_at=published,
            )
        )
    return items, warnings


def collect_reddit_for_club(
    club: ClubConfig,
    client: httpx.Client | None = None,
) -> tuple[list[RawNewsItem], list[str]]:
    if club.reddit is None:
        return [], []

    cfg = club.reddit
    url = f"https://www.reddit.com/r/{cfg.subreddit}/hot.json"
    items: list[RawNewsItem] = []
    warnings: list[str] = []

    owns_client = client is None
    http = client or httpx.Client(
        timeout=15.0,
        follow_redirects=True,
        headers={"User-Agent": REDDIT_USER_AGENT},
    )

    try:
        try:
            resp = http.get(url, params={"limit": cfg.limit})
            resp.raise_for_status()
            payload = resp.json()
        except Exception as exc:
            warnings.append(f"[Reddit] r/{cfg.subreddit} JSON 拉取受限({format_http_error(exc)})，尝试切换 RSS 降级源")
            fb_items, fb_warnings = _collect_reddit_rss_fallback(club, http)
            return fb_items, warnings + fb_warnings

        children = payload.get("data", {}).get("children", [])
        for child in children:
            post = child.get("data", {})
            if post.get("stickied"):
                continue

            title = strip_html(post.get("title", ""))
            if not title:
                continue

            flair = (post.get("link_flair_text") or "").strip()
            if _flair_matches(flair, cfg.blocked_flairs):
                continue

            score = int(post.get("score") or 0)
            selftext = strip_html(post.get("selftext") or "")
            combined = f"{title} {selftext} {flair}"
            matched_j = match_journalist(combined, club.journalists)
            preferred_hit = _flair_matches(flair, cfg.preferred_flairs)

            if not preferred_hit and matched_j is None and score < cfg.min_score:
                continue

            flair_tier = _infer_tier_from_flair(flair)
            tier: TierLevel = flair_tier
            if matched_j is not None and TIER_RANK[matched_j.tier] < TIER_RANK[tier]:
                tier = matched_j.tier

            created_utc = post.get("created_utc")
            published_at = (
                datetime.fromtimestamp(float(created_utc), tz=timezone.utc)
                if created_utc
                else datetime.now(timezone.utc)
            )

            permalink = post.get("permalink") or ""
            post_url = (post.get("url") or "").strip()
            if not post_url or post.get("is_self"):
                post_url = f"https://www.reddit.com{permalink}" if permalink else post_url

            items.append(
                RawNewsItem(
                    club_id=club.id,
                    title=title,
                    summary=selftext[:400],
                    url=post_url,
                    source_name=f"Reddit r/{cfg.subreddit}",
                    source_type="reddit",
                    default_dimension="community" if tier == "Community" else "media",
                    author=matched_j.name if matched_j else (post.get("author") or ""),
                    tier=tier,
                    published_at=published_at,
                    score=score,
                    flair=flair,
                )
            )
    finally:
        if owns_client:
            http.close()

    return items, warnings
