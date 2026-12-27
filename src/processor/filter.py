from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from src.collectors.rss import TIER_RANK
from src.models import GlobalSettings, RawNewsItem

TRACKING_QUERY_PREFIXES = ("utm_", "fbclid", "gclid", "ref", "mc_", "spm", "s", "t")
NON_ALNUM_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff]+")


def canonicalize_url(raw_url: str) -> str:
    parsed = urlparse(raw_url.strip())
    netloc = parsed.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    if netloc.startswith("m."):
        netloc = netloc[2:]
    if netloc == "twitter.com":
        netloc = "x.com"

    clean_params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not any(k.lower().startswith(prefix) for prefix in TRACKING_QUERY_PREFIXES)
    ]
    path = parsed.path.rstrip("/")
    return urlunparse((parsed.scheme.lower() or "https", netloc, path, "", urlencode(clean_params), ""))


def _extract_domain(raw_url: str) -> str:
    netloc = urlparse(raw_url).netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    return netloc


def _title_tokens(title: str) -> set[str]:
    normalized = NON_ALNUM_RE.sub(" ", title.lower()).strip()
    return {tok for tok in normalized.split() if len(tok) >= 3}


def _titles_are_near_duplicates(title_a: str, title_b: str, threshold: float = 0.65) -> bool:
    tokens_a = _title_tokens(title_a)
    tokens_b = _title_tokens(title_b)
    if not tokens_a or not tokens_b:
        return title_a.strip().lower() == title_b.strip().lower()
    intersection = len(tokens_a & tokens_b)
    union = len(tokens_a | tokens_b)
    return (intersection / union) >= threshold


def is_blocked_item(item: RawNewsItem, settings: GlobalSettings) -> bool:
    domain = _extract_domain(item.url)
    if any(blocked in domain for blocked in settings.blocked_domains):
        return True

    source_and_suffix = item.source_name.lower()
    if " - " in item.title:
        source_and_suffix = f"{source_and_suffix} {item.title.rsplit(' - ', 1)[-1].lower()}"
    for pub in settings.blocked_publishers:
        if pub.lower() in source_and_suffix:
            return True

    combined = f"{item.title} {item.summary}".lower()
    for kw in settings.blocked_keywords:
        if kw.lower() in combined:
            return True
    return False


def filter_and_deduplicate(
    items: list[RawNewsItem],
    settings: GlobalSettings,
    now: datetime | None = None,
    lookback_hours: int | None = None,
) -> list[RawNewsItem]:
    """Filter by lookback window and noise rules, then deduplicate preserving highest-tier source."""
    reference_now = now or datetime.now(timezone.utc)
    hours = lookback_hours if lookback_hours is not None else settings.lookback_hours
    cutoff = reference_now - timedelta(hours=hours)

    candidates: list[RawNewsItem] = []
    for item in items:
        published = item.published_at
        if published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
        if published < cutoff:
            continue
        if is_blocked_item(item, settings):
            continue
        candidates.append(item)

    # Sort best-first so deduplication always retains highest-tier / highest-signal record
    candidates.sort(
        key=lambda x: (
            TIER_RANK[x.tier],
            0 if x.source_type == "x_api" else (1 if x.source_type == "rss" else 2),
            -x.score,
            -x.published_at.timestamp(),
        )
    )

    kept: list[RawNewsItem] = []
    seen_urls: set[str] = set()

    for item in candidates:
        canon_url = canonicalize_url(item.url)
        if canon_url in seen_urls:
            continue
        if any(_titles_are_near_duplicates(item.title, prev.title) for prev in kept):
            continue
        seen_urls.add(canon_url)
        kept.append(item)

    return kept[: settings.max_items_per_club_for_llm]
