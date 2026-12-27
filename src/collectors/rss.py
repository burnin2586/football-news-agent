from __future__ import annotations

import calendar
import html
import re
from datetime import datetime, timezone
from typing import Iterable

import feedparser
import httpx

from src.models import ClubConfig, JournalistConfig, RawNewsItem, TierLevel

USER_AGENT = "FootballNewsAgent/0.1 (+https://github.com/burnin2586; personal-digest)"
HTML_TAG_RE = re.compile(r"<[^>]+>")

TIER_RANK: dict[TierLevel, int] = {
    "Official": 0,
    "Tier 1": 1,
    "Tier 2": 2,
    "Community": 3,
}


def strip_html(text: str) -> str:
    cleaned = HTML_TAG_RE.sub(" ", text or "")
    cleaned = html.unescape(cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def match_journalist(text: str, journalists: Iterable[JournalistConfig]) -> JournalistConfig | None:
    lowered = text.lower()
    best: JournalistConfig | None = None
    for j in journalists:
        name_hit = j.name.lower() in lowered
        handle_hit = j.x_handle.lower() in lowered
        if name_hit or handle_hit:
            if best is None or TIER_RANK[j.tier] < TIER_RANK[best.tier]:
                best = j
    return best


def matches_club_keywords(text: str, club: ClubConfig) -> bool:
    lowered = text.lower()
    return any(kw.lower() in lowered for kw in club.keywords)


def _parse_entry_time(entry: dict) -> datetime:
    for field in ("published_parsed", "updated_parsed"):
        parsed = entry.get(field)
        if parsed is not None:
            ts = calendar.timegm(parsed)
            return datetime.fromtimestamp(ts, tz=timezone.utc)
    return datetime.now(timezone.utc)


def format_http_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.TimeoutException):
        return "请求超时"
    return str(exc).splitlines()[0]


def _extract_rss_publisher(entry: dict, title: str) -> str:
    source_obj = entry.get("source")
    if isinstance(source_obj, dict) and source_obj.get("title"):
        return strip_html(str(source_obj["title"]))
    if " - " in title:
        candidate = title.rsplit(" - ", 1)[-1].strip()
        if 2 <= len(candidate) <= 45:
            return candidate
    return ""


def collect_rss_for_club(
    club: ClubConfig,
    client: httpx.Client | None = None,
    trusted_publishers: list[str] | None = None,
) -> tuple[list[RawNewsItem], list[str]]:
    items: list[RawNewsItem] = []
    warnings: list[str] = []

    owns_client = client is None
    http = client or httpx.Client(timeout=20.0, follow_redirects=True, headers={"User-Agent": USER_AGENT})

    try:
        for feed_cfg in club.rss_feeds:
            resp = None
            last_exc: Exception | None = None
            for _attempt in range(2):
                try:
                    resp = http.get(feed_cfg.url)
                    resp.raise_for_status()
                    last_exc = None
                    break
                except Exception as exc:
                    last_exc = exc
            if last_exc is not None or resp is None:
                warnings.append(
                    f"[RSS] {club.name_zh} - {feed_cfg.name} 拉取失败: {format_http_error(last_exc or RuntimeError('unknown'))}"
                )
                continue

            parsed = feedparser.parse(resp.text)
            for entry in parsed.entries:
                title = strip_html(entry.get("title", ""))
                link = (entry.get("link") or "").strip()
                if not title or not link:
                    continue

                summary = strip_html(entry.get("summary") or entry.get("description") or "")
                author = strip_html(entry.get("author") or "")
                publisher = _extract_rss_publisher(entry, title)
                combined = f"{title} {summary} {author} {publisher}"

                matched_j = match_journalist(combined, club.journalists)
                if feed_cfg.require_keyword_match and not (
                    matches_club_keywords(combined, club) or matched_j is not None
                ):
                    continue

                tier: TierLevel = feed_cfg.default_tier
                is_trusted_pub = False
                if trusted_publishers and publisher:
                    pub_lower = publisher.lower()
                    if any(tp.lower() in pub_lower for tp in trusted_publishers):
                        is_trusted_pub = True
                        if TIER_RANK["Tier 2"] < TIER_RANK[tier]:
                            tier = "Tier 2"
                        if any(t1 in pub_lower for t1 in ("bbc", "the athletic", "the guardian", "arsenal.com", "swiss ramble", "financial times")):
                            if TIER_RANK["Tier 1"] < TIER_RANK[tier]:
                                tier = "Tier 1"

                # Strict publisher whitelist gate (eliminates Mid-Day / VAVEL / NewsBreak / Tapmad aggregators)
                if feed_cfg.strict_publisher_whitelist and not is_trusted_pub:
                    continue
                if matched_j is not None and TIER_RANK[matched_j.tier] < TIER_RANK[tier]:
                    tier = matched_j.tier
                if not author and matched_j is not None:
                    author = matched_j.name

                source_display = (
                    f"{publisher} ({feed_cfg.name})"
                    if publisher and publisher.lower() not in feed_cfg.name.lower()
                    else feed_cfg.name
                )

                items.append(
                    RawNewsItem(
                        club_id=club.id,
                        title=title,
                        summary=summary[:500],
                        url=link,
                        source_name=source_display,
                        source_type="rss",
                        default_dimension=feed_cfg.default_dimension,
                        author=author,
                        tier=tier,
                        published_at=_parse_entry_time(entry),
                    )
                )
    finally:
        if owns_client:
            http.close()

    return items, warnings
