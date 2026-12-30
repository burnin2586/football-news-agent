from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from src.collectors.rss import format_http_error
from src.models import (
    PlayerMetricsRecord,
    PlayerStatsSyncMeta,
    RawNewsItem,
    SquadPlayer,
)

FPL_BOOTSTRAP_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
ESPN_BASE_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer"
ESPN_ARSENAL_TEAM_ID = "359"
TM_API_BASE_URL = "https://tmapi-alpha.transfermarkt.technology"
TM_ARSENAL_CLUB_ID = "11"

OFFICIAL_ESPN_LEAGUES = {
    "eng.1",
    "uefa.champions",
    "eng.fa",
    "eng.league_cup",
    "eng.charity",
}

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
}

# Explicit aliases across FPL, ESPN, Transfermarkt, and baseline.yaml
PLAYER_ALIASES: dict[str, str] = {
    "bukayo saka": "Bukayo Saka",
    "saka": "Bukayo Saka",
    "declan rice": "Declan Rice",
    "rice": "Declan Rice",
    "kai havertz": "Kai Havertz",
    "havertz": "Kai Havertz",
    "william saliba": "William Saliba",
    "saliba": "William Saliba",
    "martin odegaard": "Martin Odegaard",
    "odegaard": "Martin Odegaard",
    "bruno guimaraes": "Bruno Guimaraes",
    "bruno guimaraes rodriguez moura": "Bruno Guimaraes",
    "bruno g": "Bruno Guimaraes",
    "viktor gyokeres": "Viktor Gyokeres",
    "gyokeres": "Viktor Gyokeres",
    "gabriel": "Gabriel Magalhaes",
    "gabriel magalhaes": "Gabriel Magalhaes",
    "gabriel dos santos magalhaes": "Gabriel Magalhaes",
    "eberechi eze": "Eberechi Eze",
    "eze": "Eberechi Eze",
    "martin zubimendi": "Martin Zubimendi",
    "martin zubimendi ibanez": "Martin Zubimendi",
    "zubimendi": "Martin Zubimendi",
    "jurrien timber": "Jurrien Timber",
    "j timber": "Jurrien Timber",
    "timber": "Jurrien Timber",
    "ben white": "Ben White",
    "benjamin white": "Ben White",
    "white": "Ben White",
    "ezri konsa": "Ezri Konsa",
    "ezri konsa ngoyo": "Ezri Konsa",
    "konsa": "Ezri Konsa",
    "mikel merino": "Mikel Merino",
    "mikel merino zazon": "Mikel Merino",
    "merino": "Mikel Merino",
    "piero hincapie": "Piero Hincapie",
    "piero hincapie reyna": "Piero Hincapie",
    "hincapie": "Piero Hincapie",
    "david raya": "David Raya",
    "david raya martin": "David Raya",
    "raya": "David Raya",
    "riccardo calafiori": "Riccardo Calafiori",
    "calafiori": "Riccardo Calafiori",
    "noni madueke": "Noni Madueke",
    "chukwunonso madueke": "Noni Madueke",
    "madueke": "Noni Madueke",
    "kepa arrizabalaga": "Kepa Arrizabalaga",
    "kepa arrizabalaga revuelta": "Kepa Arrizabalaga",
    "arrizabalaga": "Kepa Arrizabalaga",
    "kepa": "Kepa Arrizabalaga",
    "christos tzolis": "Christos Tzolis",
    "tzolis": "Christos Tzolis",
    "myles lewis-skelly": "Myles Lewis-Skelly",
    "myles lewis skelly": "Myles Lewis-Skelly",
    "lewis-skelly": "Myles Lewis-Skelly",
    "lewis skelly": "Myles Lewis-Skelly",
    "ethan nwaneri": "Ethan Nwaneri",
    "nwaneri": "Ethan Nwaneri",
    "illan meslier": "Illan Meslier",
    "meslier": "Illan Meslier",
    "cristhian mosquera": "Cristhian Mosquera",
    "cristhian mosquera ibarguen": "Cristhian Mosquera",
    "mosquera": "Cristhian Mosquera",
    "max dowman": "Max Dowman",
    "dowman": "Max Dowman",
    "gabriel martinelli": "Gabriel Martinelli",
    "gabriel martinelli silva": "Gabriel Martinelli",
    "martinelli": "Gabriel Martinelli",
    "gabriel jesus": "Gabriel Jesus",
    "gabriel fernando de jesus": "Gabriel Jesus",
    "g jesus": "Gabriel Jesus",
}


def normalize_player_name(raw_name: str) -> str:
    """Fold diacritics and special Latin letters (e.g. Ø -> o) into clean lowercase ASCII tokens."""
    if not raw_name:
        return ""
    text = (
        raw_name.replace("ø", "o")
        .replace("Ø", "O")
        .replace("ł", "l")
        .replace("Ł", "L")
        .replace("ß", "ss")
        .replace("đ", "d")
        .replace("Đ", "D")
        .replace("æ", "ae")
        .replace("Æ", "AE")
    )
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-zA-Z0-9\s-]", " ", ascii_only).lower()
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def resolve_canonical_name(
    raw_name: str,
    squad_lookup: dict[str, str],
    last_name_lookup: dict[str, str],
    web_name: str = "",
) -> str:
    for candidate in (raw_name, web_name):
        norm = normalize_player_name(candidate)
        if not norm:
            continue
        if norm in PLAYER_ALIASES:
            return PLAYER_ALIASES[norm]
        if norm in squad_lookup:
            return squad_lookup[norm]
        norm_no_hyphen = norm.replace("-", " ")
        if norm_no_hyphen in PLAYER_ALIASES:
            return PLAYER_ALIASES[norm_no_hyphen]
        if norm_no_hyphen in squad_lookup:
            return squad_lookup[norm_no_hyphen]

    # Safe fallback: only match unique surname when single-token or first-name initial matches
    norm_full = normalize_player_name(raw_name)
    parts = norm_full.split()
    if parts:
        first_initial = parts[0][0] if len(parts) >= 2 and parts[0] else ""
        candidates_to_check = [parts[-1]]
        if len(parts) >= 3:
            candidates_to_check.append(parts[-2])
        for tok in candidates_to_check:
            matched = last_name_lookup.get(tok)
            if not matched:
                continue
            if len(parts) == 1:
                return matched
            matched_first = normalize_player_name(matched).split()[0]
            if matched_first and first_initial == matched_first[0]:
                return matched
    return raw_name.strip()


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None or val == "":
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        if val is None or val == "":
            return default
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _parse_clock_minute(clock_str: str | None) -> int | None:
    if not clock_str:
        return None
    m = re.match(r"\s*(\d+)", str(clock_str))
    if not m:
        return None
    return max(1, min(120, int(m.group(1))))


def parse_espn_match_roster(summary_json: dict[str, Any], team_id: str = ESPN_ARSENAL_TEAM_ID) -> list[dict[str, Any]]:
    """Extract each Arsenal player's minutes, starter flag, goals, and assists from an ESPN summary payload."""
    rosters = summary_json.get("rosters", [])
    ars_block = next((r for r in rosters if str((r.get("team") or {}).get("id")) == str(team_id)), None)
    if not ars_block:
        return []

    # Build fallback substitution & red-card clock lookup from keyEvents (filtered by team_id, keyed by athlete id or name)
    sub_in_clock: dict[str, int] = {}
    sub_out_clock: dict[str, int] = {}
    red_card_clock: dict[str, int] = {}
    for ev in summary_json.get("keyEvents", []):
        ev_team_id = str((ev.get("team") or {}).get("id") or "")
        if ev_team_id and ev_team_id != str(team_id):
            continue
        ev_type = ((ev.get("type") or {}).get("text") or "").lower()
        clock = _parse_clock_minute((ev.get("clock") or {}).get("displayValue"))
        if clock is None:
            continue
        participants = ev.get("participants", [])
        if "sub" in ev_type and len(participants) >= 2:
            ath_in = participants[0].get("athlete") or {}
            ath_out = participants[1].get("athlete") or {}
            for key in (str(ath_in.get("id") or ""), normalize_player_name(ath_in.get("displayName", ""))):
                if key:
                    sub_in_clock[key] = clock
            for key in (str(ath_out.get("id") or ""), normalize_player_name(ath_out.get("displayName", ""))):
                if key:
                    sub_out_clock[key] = clock
        elif "red card" in ev_type and participants:
            ath_red = participants[0].get("athlete") or {}
            for key in (str(ath_red.get("id") or ""), normalize_player_name(ath_red.get("displayName", ""))):
                if key:
                    red_card_clock[key] = clock

    rows: list[dict[str, Any]] = []
    for entry in ars_block.get("roster", []):
        athlete = entry.get("athlete") or {}
        name = (athlete.get("displayName") or athlete.get("fullName") or "").strip()
        if not name:
            continue
        espn_id = str(athlete.get("id") or "")
        starter = bool(entry.get("starter"))
        subbed_in = bool(entry.get("subbedIn"))
        subbed_out = bool(entry.get("subbedOut"))
        stats_map = {s.get("name"): _safe_float(s.get("value"), 0.0) for s in entry.get("stats", [])}

        # Extract play-level substitution clocks in chronological order
        play_clocks: list[int] = []
        for p in entry.get("plays", []):
            if p.get("substitution"):
                c = _parse_clock_minute((p.get("clock") or {}).get("displayValue"))
                if c is not None:
                    play_clocks.append(c)
        play_clocks.sort()

        norm_name = normalize_player_name(name)
        in_clk = sub_in_clock.get(espn_id) or sub_in_clock.get(norm_name)
        out_clk = sub_out_clock.get(espn_id) or sub_out_clock.get(norm_name)
        red_clk = red_card_clock.get(espn_id) or red_card_clock.get(norm_name)

        minutes = 0
        if starter:
            if subbed_out:
                out_min = (play_clocks[0] if play_clocks else None) or out_clk or 72
                minutes = max(1, min(120, out_min))
            elif red_clk is not None:
                minutes = max(1, min(120, red_clk))
            else:
                minutes = 90
        elif subbed_in:
            in_min = (play_clocks[0] if play_clocks else None) or in_clk or 72
            if subbed_out:
                out_min = (play_clocks[1] if len(play_clocks) > 1 else None) or out_clk or 90
                minutes = max(1, out_min - in_min)
            elif red_clk is not None and red_clk >= in_min:
                minutes = max(1, red_clk - in_min)
            else:
                minutes = max(1, 90 - min(89, in_min))

        if minutes == 0 and stats_map.get("appearances", 0.0) > 0:
            minutes = 90 if starter else 15

        rows.append(
            {
                "name": name,
                "espn_id": espn_id,
                "starter": starter,
                "minutes": int(minutes),
                "goals": int(stats_map.get("totalGoals", 0.0)),
                "assists": int(stats_map.get("goalAssists", 0.0)),
            }
        )
    return rows


def compute_player_load_score(
    total_minutes: int,
    recent_30d_minutes: int,
    team_possible_minutes: int,
    recent_30d_possible_minutes: int,
    availability_status: str,
    chance_of_playing_pct: int | None,
    position: str,
) -> tuple[int, str]:
    """Deterministically compute 0-100 workload & injury risk score + high/medium/low band."""
    denom_season = max(900.0, float(team_possible_minutes))
    denom_recent = max(270.0, float(recent_30d_possible_minutes))

    season_share = min(1.0, float(total_minutes) / denom_season)
    recent_share = min(1.0, float(recent_30d_minutes) / denom_recent)

    raw_score = season_share * 58.0 + recent_share * 32.0

    # Active injury / recovery exposure raises immediate load-management risk
    is_injured_or_doubt = availability_status in ("i", "d") or (
        chance_of_playing_pct is not None and chance_of_playing_pct < 100 and availability_status != "u"
    )
    if is_injured_or_doubt:
        raw_score += 22.0

    # Goalkeepers accumulate high minutes with far lower soft-tissue fatigue than outfielders
    is_gk = position.upper() in ("GK", "GKP", "G", "GOALKEEPER")
    if is_gk and not is_injured_or_doubt:
        raw_score = min(raw_score, 48.0)

    score = max(0, min(100, int(round(raw_score))))
    if score >= 65 or (availability_status == "i" and total_minutes >= 200):
        band = "high"
    elif score >= 35:
        band = "medium"
    else:
        band = "low"
    return score, band


def _parse_tm_delta_pct(delta_obj: dict[str, Any] | None) -> float | None:
    if not delta_obj:
        return None
    raw = str(delta_obj.get("percentage") or "").replace("%", "").replace(",", ".").strip()
    if not raw:
        return None
    try:
        return round(float(raw), 2)
    except ValueError:
        return None


def _format_tm_renewal_date(renewal_obj: dict[str, Any] | None) -> str:
    if not isinstance(renewal_obj, dict):
        return ""
    y = _safe_int(renewal_obj.get("year"), 0)
    m = _safe_int(renewal_obj.get("month"), 0)
    d = _safe_int(renewal_obj.get("day"), 0)
    if y and m and d:
        return f"{y:04d}-{m:02d}-{d:02d}"
    return ""


def _parse_utc_iso(raw_dt: str) -> datetime | None:
    if not raw_dt:
        return None
    try:
        dt = datetime.fromisoformat(raw_dt.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def collect_player_metrics_bundle(
    squad: list[SquadPlayer],
    existing_metrics: dict[str, PlayerMetricsRecord] | None = None,
    cached_espn_matches: dict[str, dict[str, Any]] | None = None,
    last_tm_sync_at: str = "",
    force_tm_refresh: bool = False,
    now: datetime | None = None,
    client: httpx.Client | None = None,
) -> tuple[
    list[PlayerMetricsRecord],
    dict[str, dict[str, Any]],
    list[dict[str, str]],
    list[RawNewsItem],
    PlayerStatsSyncMeta,
]:
    """Fetch and merge 2026/27 Arsenal player metrics from FPL + ESPN (4 comps) + Transfermarkt JSON.

    Returns:
        (merged_records, newly_fetched_espn_matches, reconciliation_proposals, signals, sync_meta)
    """
    ref_now = now or datetime.now(timezone.utc)
    now_iso = ref_now.isoformat()
    existing_map = existing_metrics or {}
    espn_cache: dict[str, dict[str, Any]] = dict(cached_espn_matches or {})
    newly_cached_espn: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    proposals: list[dict[str, str]] = []
    signals: list[RawNewsItem] = []

    # Build canonical lookup tables from baseline squad
    squad_by_name = {p.name: p for p in squad}
    squad_lookup = {normalize_player_name(p.name): p.name for p in squad}
    last_counts: dict[str, list[str]] = {}
    for p in squad:
        parts = normalize_player_name(p.name).split()
        if parts:
            last_counts.setdefault(parts[-1], []).append(p.name)
    last_name_lookup = {k: v[0] for k, v in last_counts.items() if len(v) == 1}

    owns_client = client is None
    http = client or httpx.Client(timeout=20.0, follow_redirects=True, headers=BROWSER_HEADERS)

    fpl_ok = False
    espn_ok = False
    tm_ok = False
    new_tm_sync_at = last_tm_sync_at

    fpl_by_player: dict[str, dict[str, Any]] = {}
    tm_by_player: dict[str, dict[str, Any]] = {}

    try:
        # ------------------------------------------------------------------
        # 1. FPL Official API (Premier League minutes, xG/xA, defensive, injuries)
        # ------------------------------------------------------------------
        try:
            r_fpl = http.get(FPL_BOOTSTRAP_URL)
            r_fpl.raise_for_status()
            fpl_data = r_fpl.json()
            teams = fpl_data.get("teams", [])
            ars_team_id = next(
                (t.get("id") for t in teams if str(t.get("name", "")).lower() == "arsenal"),
                1,
            )
            pos_map = {et["id"]: et.get("singular_name_short", "") for et in fpl_data.get("element_types", [])}
            for elem in fpl_data.get("elements", []):
                if elem.get("team") != ars_team_id:
                    continue
                full_name = f"{elem.get('first_name', '')} {elem.get('second_name', '')}".strip()
                web_name = str(elem.get("web_name") or "").strip()
                canon = resolve_canonical_name(full_name, squad_lookup, last_name_lookup, web_name=web_name)
                entry = {
                    "fpl_id": _safe_int(elem.get("id")),
                    "raw_name": full_name,
                    "web_name": web_name,
                    "pos": pos_map.get(elem.get("element_type"), ""),
                    "minutes": _safe_int(elem.get("minutes")),
                    "starts": _safe_int(elem.get("starts")),
                    "goals": _safe_int(elem.get("goals_scored")),
                    "assists": _safe_int(elem.get("assists")),
                    "clean_sheets": _safe_int(elem.get("clean_sheets")),
                    "xg": round(_safe_float(elem.get("expected_goals")), 2),
                    "xa": round(_safe_float(elem.get("expected_assists")), 2),
                    "xgi": round(_safe_float(elem.get("expected_goal_involvements")), 2),
                    "xg_per_90": round(_safe_float(elem.get("expected_goals_per_90")), 2),
                    "xa_per_90": round(_safe_float(elem.get("expected_assists_per_90")), 2),
                    "xgi_per_90": round(_safe_float(elem.get("expected_goal_involvements_per_90")), 2),
                    "xgc_per_90": round(_safe_float(elem.get("expected_goals_conceded_per_90")), 2),
                    "def_contrib_per_90": round(_safe_float(elem.get("defensive_contribution_per_90")), 2),
                    "tackles": _safe_int(elem.get("tackles")),
                    "recoveries": _safe_int(elem.get("recoveries")),
                    "cbi": _safe_int(elem.get("clearances_blocks_interceptions")),
                    "form": round(_safe_float(elem.get("form")), 2),
                    "ict_index": round(_safe_float(elem.get("ict_index")), 1),
                    "status": str(elem.get("status") or "a"),
                    "chance": elem.get("chance_of_playing_next_round"),
                    "news": str(elem.get("news") or "").strip(),
                }
                if entry["status"] == "u":
                    # Only record unavailable entry for baseline players when no active entry already matched
                    if canon in squad_by_name and canon not in fpl_by_player:
                        fpl_by_player[canon] = entry
                else:
                    existing_fpl = fpl_by_player.get(canon)
                    if existing_fpl is None or existing_fpl["status"] == "u" or entry["minutes"] > existing_fpl["minutes"]:
                        fpl_by_player[canon] = entry
            fpl_ok = True
        except Exception as exc:
            warnings.append(f"[FPL] 英超球员数据拉取失败({format_http_error(exc)})，已保留上次本地快照。")

        # ------------------------------------------------------------------
        # 2. ESPN Public JSON API (All 4 competitions match-by-match minutes)
        # ------------------------------------------------------------------
        try:
            r_sched = http.get(f"{ESPN_BASE_URL}/all/teams/{ESPN_ARSENAL_TEAM_ID}/schedule")
            r_sched.raise_for_status()
            events = r_sched.json().get("events", [])
            for ev in events:
                ev_id = str(ev.get("id") or "")
                lg_slug = str((ev.get("league") or {}).get("slug") or "")
                if not ev_id or lg_slug not in OFFICIAL_ESPN_LEAGUES:
                    continue
                comp_list = ev.get("competitions", [])
                completed = bool(comp_list and comp_list[0].get("status", {}).get("type", {}).get("completed"))
                if not completed:
                    continue
                if ev_id in espn_cache:
                    continue
                # Fetch match summary once and cache in SQLite
                try:
                    r_sum = http.get(f"{ESPN_BASE_URL}/{lg_slug}/summary", params={"event": ev_id})
                    r_sum.raise_for_status()
                    roster_rows = parse_espn_match_roster(r_sum.json(), team_id=ESPN_ARSENAL_TEAM_ID)
                    match_record = {
                        "event_id": ev_id,
                        "league_slug": lg_slug,
                        "match_date": str(ev.get("date") or ""),
                        "match_name": str(ev.get("name") or ""),
                        "roster": roster_rows,
                        "fetched_at": now_iso,
                    }
                    espn_cache[ev_id] = match_record
                    newly_cached_espn[ev_id] = match_record
                except Exception as exc:
                    warnings.append(f"[ESPN] 单场 {lg_slug}/{ev_id} 阵容拉取失败: {format_http_error(exc)}")
            espn_ok = True
        except Exception as exc:
            warnings.append(f"[ESPN] 四线赛程拉取失败({format_http_error(exc)})，已使用缓存的杯赛出场记录。")

        # ------------------------------------------------------------------
        # 3. Transfermarkt JSON API (Weekly low-frequency squad & contract check)
        # ------------------------------------------------------------------
        should_refresh_tm = force_tm_refresh or not last_tm_sync_at
        if not should_refresh_tm:
            prev_dt = _parse_utc_iso(last_tm_sync_at)
            if prev_dt is None or (ref_now - prev_dt) >= timedelta(days=7):
                should_refresh_tm = True

        if should_refresh_tm:
            try:
                r_sq = http.get(f"{TM_API_BASE_URL}/club/{TM_ARSENAL_CLUB_ID}/squad")
                r_sq.raise_for_status()
                sq_data = r_sq.json().get("data", {})
                player_ids: list[str] = [str(pid) for pid in sq_data.get("playerIds", []) if pid]
                shirt_by_id = {
                    str(item.get("playerId")): item.get("shirtNumber")
                    for item in sq_data.get("squad", [])
                    if item.get("playerId")
                }
                if player_ids:
                    r_batch = http.get(
                        f"{TM_API_BASE_URL}/players",
                        params=[("ids[]", pid) for pid in player_ids],
                    )
                    r_batch.raise_for_status()
                    batch_players = r_batch.json().get("data", [])
                    for p in batch_players:
                        pid = str(p.get("id") or "")
                        raw_name = str(p.get("name") or p.get("shortName") or "").strip()
                        canon = resolve_canonical_name(raw_name, squad_lookup, last_name_lookup)
                        attrs = p.get("attributes") or {}
                        mv = p.get("marketValueDetails") or {}
                        cur_val = _safe_float((mv.get("current") or {}).get("value"), 0.0)
                        prev_val = _safe_float((mv.get("previous") or {}).get("value"), 0.0)
                        high_val = _safe_float((mv.get("highest") or {}).get("value"), 0.0)
                        height_m = _safe_float(attrs.get("height"), 0.0)
                        tm_rec = {
                            "tm_id": pid,
                            "raw_name": raw_name,
                            "shirt_number": _safe_int(shirt_by_id.get(pid), 0) or None,
                            "age": _safe_int((p.get("lifeDates") or {}).get("age"), 0) or None,
                            "height_cm": int(round(height_m * 100)) if height_m > 0 else None,
                            "preferred_foot": str((attrs.get("preferredFoot") or {}).get("name") or ""),
                            "position_primary": str((attrs.get("position") or {}).get("shortName") or ""),
                            "position_secondary": str((attrs.get("firstSidePosition") or {}).get("shortName") or ""),
                            "contract_expiry": str(attrs.get("contractUntil") or ""),
                            "last_renewal": _format_tm_renewal_date(attrs.get("lastContractRenewal")),
                            "mv_eur_m": round(cur_val / 1_000_000, 2) if cur_val > 0 else None,
                            "prev_mv_eur_m": round(prev_val / 1_000_000, 2) if prev_val > 0 else None,
                            "peak_mv_eur_m": round(high_val / 1_000_000, 2) if high_val > 0 else None,
                            "delta_pct": _parse_tm_delta_pct(mv.get("delta")),
                            "profile_url": f"https://www.transfermarkt.com{p.get('relativeUrl', '')}" if p.get("relativeUrl") else "",
                            "portrait_url": str(p.get("portraitUrl") or ""),
                        }
                        prev_tm = tm_by_player.get(canon)
                        if prev_tm is None or (tm_rec["mv_eur_m"] or 0.0) > (prev_tm.get("mv_eur_m") or 0.0):
                            tm_by_player[canon] = tm_rec
                    tm_ok = True
                    new_tm_sync_at = now_iso
            except Exception as exc:
                warnings.append(f"[Transfermarkt] 资产与合同底表拉取失败({format_http_error(exc)})，保留上次缓存数据。")
        else:
            # Using fresh cached Transfermarkt fields from existing_metrics
            tm_ok = any(m.tm_id for m in existing_map.values())
    finally:
        if owns_client:
            http.close()

    # ----------------------------------------------------------------------
    # Aggregate ESPN cached official matches (current European season only)
    # ----------------------------------------------------------------------
    espn_agg: dict[str, dict[str, Any]] = {}
    cutoff_30d = ref_now - timedelta(days=30)
    season_start_year = ref_now.year if ref_now.month >= 8 else (ref_now.year - 1)
    season_start = datetime(season_start_year, 8, 1, tzinfo=timezone.utc)
    official_matches_count = 0
    recent_30d_matches_count = 0

    for m_rec in espn_cache.values():
        lg = m_rec.get("league_slug", "")
        if lg not in OFFICIAL_ESPN_LEAGUES:
            continue
        m_dt = _parse_utc_iso(str(m_rec.get("match_date") or ""))
        if m_dt is not None and m_dt < season_start:
            continue
        official_matches_count += 1
        is_recent_30d = bool(m_dt and m_dt >= cutoff_30d)
        if is_recent_30d:
            recent_30d_matches_count += 1

        for row in m_rec.get("roster", []):
            canon = resolve_canonical_name(str(row.get("name", "")), squad_lookup, last_name_lookup)
            bucket = espn_agg.setdefault(
                canon,
                {
                    "espn_id": str(row.get("espn_id") or ""),
                    "pl_minutes": 0,
                    "pl_starts": 0,
                    "ucl_minutes": 0,
                    "ucl_starts": 0,
                    "cup_minutes": 0,
                    "cup_starts": 0,
                    "recent_30d_minutes": 0,
                    "all_goals": 0,
                    "all_assists": 0,
                },
            )
            mins = _safe_int(row.get("minutes"))
            st = 1 if row.get("starter") else 0
            if lg == "eng.1":
                bucket["pl_minutes"] += mins
                bucket["pl_starts"] += st
            elif lg == "uefa.champions":
                bucket["ucl_minutes"] += mins
                bucket["ucl_starts"] += st
            else:
                bucket["cup_minutes"] += mins
                bucket["cup_starts"] += st
            if is_recent_30d:
                bucket["recent_30d_minutes"] += mins
            bucket["all_goals"] += _safe_int(row.get("goals"))
            bucket["all_assists"] += _safe_int(row.get("assists"))

    # ----------------------------------------------------------------------
    # Merge all 3 sources onto canonical baseline_squad players
    # ----------------------------------------------------------------------
    team_possible_minutes = max(official_matches_count * 90, 1530)
    recent_30d_possible_minutes = max(recent_30d_matches_count * 90, 360)
    merged: list[PlayerMetricsRecord] = []

    for base_player in squad:
        name = base_player.name
        prev = existing_map.get(name)
        fpl = fpl_by_player.get(name)
        esp = espn_agg.get(name)
        tm = tm_by_player.get(name)

        sources: list[str] = []
        # Prefer FPL for PL stats; gracefully fall back to previous snapshot or ESPN
        if fpl:
            sources.append("fpl")
            pl_minutes = fpl["minutes"]
            pl_starts = fpl["starts"]
            pl_goals = fpl["goals"]
            pl_assists = fpl["assists"]
            xg = fpl["xg"]
            xa = fpl["xa"]
            xgi = fpl["xgi"]
            xg_p90 = fpl["xg_per_90"]
            xa_p90 = fpl["xa_per_90"]
            xgi_p90 = fpl["xgi_per_90"]
            xgc_p90 = fpl["xgc_per_90"]
            def_p90 = fpl["def_contrib_per_90"]
            tackles = fpl["tackles"]
            recoveries = fpl["recoveries"]
            cbi = fpl["cbi"]
            clean_sheets = fpl["clean_sheets"]
            fpl_form = fpl["form"]
            ict_index = fpl["ict_index"]
            avail = fpl["status"]
            chance = fpl["chance"]
            inj_news = fpl["news"]
            fpl_id = fpl["fpl_id"]
        elif prev:
            if "fpl" in prev.sources:
                sources.append("fpl")
            pl_minutes = prev.pl_minutes
            pl_starts = prev.pl_starts
            pl_goals = prev.pl_goals
            pl_assists = prev.pl_assists
            xg, xa, xgi = prev.xg, prev.xa, prev.xgi
            xg_p90, xa_p90, xgi_p90, xgc_p90 = prev.xg_per_90, prev.xa_per_90, prev.xgi_per_90, prev.xgc_per_90
            def_p90 = prev.defensive_contrib_per_90
            tackles, recoveries, cbi, clean_sheets = prev.tackles, prev.recoveries, prev.cbi, prev.clean_sheets
            fpl_form, ict_index = prev.fpl_form, prev.ict_index
            avail, chance, inj_news = prev.availability_status, prev.chance_of_playing_pct, prev.injury_news
            fpl_id = prev.fpl_id
        else:
            pl_minutes = esp["pl_minutes"] if esp else 0
            pl_starts = esp["pl_starts"] if esp else 0
            pl_goals, pl_assists = 0, 0
            xg = xa = xgi = xg_p90 = xa_p90 = xgi_p90 = xgc_p90 = def_p90 = fpl_form = ict_index = 0.0
            tackles = recoveries = cbi = clean_sheets = 0
            avail = "u" if base_player.role == "on_loan" else "a"
            chance = None
            inj_news = ""
            fpl_id = None

        if esp:
            sources.append("espn")
            espn_id = esp["espn_id"] or (prev.espn_id if prev else None)
            ucl_minutes = esp["ucl_minutes"]
            ucl_starts = esp["ucl_starts"]
            cup_minutes = esp["cup_minutes"]
            cup_starts = esp["cup_starts"]
            recent_30d_minutes = esp["recent_30d_minutes"]
            all_comp_goals = max(pl_goals, esp["all_goals"])
            all_comp_assists = max(pl_assists, esp["all_assists"])
        elif prev:
            if "espn" in prev.sources:
                sources.append("espn")
            espn_id = prev.espn_id
            ucl_minutes, ucl_starts = prev.ucl_minutes, prev.ucl_starts
            cup_minutes, cup_starts = prev.cup_minutes, prev.cup_starts
            recent_30d_minutes = prev.recent_30d_minutes
            all_comp_goals = max(pl_goals, prev.all_comp_goals)
            all_comp_assists = max(pl_assists, prev.all_comp_assists)
        else:
            espn_id = None
            ucl_minutes = ucl_starts = cup_minutes = cup_starts = recent_30d_minutes = 0
            all_comp_goals, all_comp_assists = pl_goals, pl_assists

        if tm:
            sources.append("transfermarkt")
            tm_id = tm["tm_id"]
            shirt_num = tm["shirt_number"]
            pos_pri = tm["position_primary"] or base_player.position
            pos_sec = tm["position_secondary"]
            foot = tm["preferred_foot"]
            height_cm = tm["height_cm"]
            age = tm["age"] or base_player.age
            tm_mv = tm["mv_eur_m"]
            tm_prev_mv = tm["prev_mv_eur_m"]
            tm_delta = tm["delta_pct"]
            tm_peak_mv = tm["peak_mv_eur_m"]
            tm_exp = tm["contract_expiry"]
            tm_ren = tm["last_renewal"]
            tm_url = tm["profile_url"]
            portrait = tm["portrait_url"]
        elif prev:
            if "transfermarkt" in prev.sources:
                sources.append("transfermarkt")
            tm_id = prev.tm_id
            shirt_num = prev.shirt_number
            pos_pri = prev.position_primary or base_player.position
            pos_sec = prev.position_secondary
            foot = prev.preferred_foot
            height_cm = prev.height_cm
            age = prev.age or base_player.age
            tm_mv = prev.tm_market_value_eur_m
            tm_prev_mv = prev.tm_prev_market_value_eur_m
            tm_delta = prev.tm_market_value_delta_pct
            tm_peak_mv = prev.tm_peak_market_value_eur_m
            tm_exp = prev.tm_contract_expiry
            tm_ren = prev.tm_last_renewal
            tm_url = prev.tm_profile_url
            portrait = prev.portrait_url
        else:
            tm_id = None
            shirt_num = None
            pos_pri = base_player.position
            pos_sec = ""
            foot = ""
            height_cm = None
            age = base_player.age
            tm_mv = tm_prev_mv = tm_delta = tm_peak_mv = None
            tm_exp = tm_ren = tm_url = portrait = ""

        total_minutes = pl_minutes + ucl_minutes + cup_minutes
        total_starts = pl_starts + ucl_starts + cup_starts
        load_score, load_risk = compute_player_load_score(
            total_minutes=total_minutes,
            recent_30d_minutes=recent_30d_minutes,
            team_possible_minutes=team_possible_minutes,
            recent_30d_possible_minutes=recent_30d_possible_minutes,
            availability_status=avail,
            chance_of_playing_pct=chance,
            position=pos_pri or base_player.position,
        )

        merged.append(
            PlayerMetricsRecord(
                name=name,
                fpl_id=fpl_id,
                tm_id=tm_id,
                espn_id=espn_id,
                shirt_number=shirt_num,
                position_primary=pos_pri,
                position_secondary=pos_sec,
                preferred_foot=foot,
                height_cm=height_cm,
                age=age,
                pl_minutes=pl_minutes,
                pl_starts=pl_starts,
                ucl_minutes=ucl_minutes,
                ucl_starts=ucl_starts,
                cup_minutes=cup_minutes,
                cup_starts=cup_starts,
                total_minutes=total_minutes,
                total_starts=total_starts,
                recent_30d_minutes=recent_30d_minutes,
                pl_goals=pl_goals,
                pl_assists=pl_assists,
                all_comp_goals=all_comp_goals,
                all_comp_assists=all_comp_assists,
                xg=xg,
                xa=xa,
                xgi=xgi,
                xg_per_90=xg_p90,
                xa_per_90=xa_p90,
                xgi_per_90=xgi_p90,
                xgc_per_90=xgc_p90,
                defensive_contrib_per_90=def_p90,
                tackles=tackles,
                recoveries=recoveries,
                cbi=cbi,
                clean_sheets=clean_sheets,
                fpl_form=fpl_form,
                ict_index=ict_index,
                availability_status=avail,
                chance_of_playing_pct=chance,
                injury_news=inj_news,
                tm_market_value_eur_m=tm_mv,
                tm_prev_market_value_eur_m=tm_prev_mv,
                tm_market_value_delta_pct=tm_delta,
                tm_peak_market_value_eur_m=tm_peak_mv,
                tm_contract_expiry=tm_exp,
                tm_last_renewal=tm_ren,
                tm_profile_url=tm_url,
                portrait_url=portrait,
                load_score=load_score,
                computed_load_risk=load_risk,  # type: ignore[arg-type]
                sources=sources,
                updated_at=now_iso,
            )
        )

        # ------------------------------------------------------------------
        # Automated Baseline Reconciliation -> Proposals (human-in-the-loop)
        # ------------------------------------------------------------------
        if tm and tm_exp and len(tm_exp) >= 7 and base_player.contract_expiry[:7] != tm_exp[:7]:
            proposals.append(
                {
                    "target_type": "squad",
                    "target_key": name,
                    "proposed_change": f"德转核验合同到期日为 {tm_exp}（当前账本为 {base_player.contract_expiry}），建议确认修正",
                    "evidence_url": tm_url or f"https://www.transfermarkt.com/arsenal-fc/kader/verein/{TM_ARSENAL_CLUB_ID}",
                    "evidence_title": f"Transfermarkt 官方合同数据对账：{name}",
                }
            )

        if fpl and fpl["status"] == "u" and base_player.role != "on_loan":
            news_lower = fpl["news"].lower()
            if any(k in news_lower for k in ("joined", "departed", "loan", "left")):
                proposals.append(
                    {
                        "target_type": "squad",
                        "target_key": name,
                        "proposed_change": f"FPL 官方状态已标为离队/外租（{fpl['news']}），建议同步更新阵容账本",
                        "evidence_url": FPL_BOOTSTRAP_URL,
                        "evidence_title": f"FPL 官方阵容变动监测：{name}",
                    }
                )

    # Check if Transfermarkt squad contains first-team players missing from baseline.yaml
    if tm_by_player:
        for tm_canon, tm_info in tm_by_player.items():
            if tm_canon not in squad_by_name:
                mv_part = f"德转身价 €{tm_info['mv_eur_m']:.1f}M" if tm_info.get("mv_eur_m") else "一线队注册球员"
                proposals.append(
                    {
                        "target_type": "squad",
                        "target_key": tm_canon,
                        "proposed_change": f"德转阿森纳一线队名单包含 {tm_canon}（{mv_part}，合同至 {tm_info.get('contract_expiry') or '待核'}），当前账本缺失，建议核实增补",
                        "evidence_url": tm_info.get("profile_url") or f"https://www.transfermarkt.com/arsenal-fc/kader/verein/{TM_ARSENAL_CLUB_ID}",
                        "evidence_title": f"Transfermarkt 一线队名单巡检：发现新注册球员 {tm_canon}",
                    }
                )

    # Emit concise structured performance signals for injured core players & heavy-load ironmen
    injured_now = [m for m in merged if m.availability_status in ("i", "d") and m.injury_news]
    if injured_now:
        summary_parts = [f"{m.name}（{m.injury_news}）" for m in injured_now[:5]]
        signals.append(
            RawNewsItem(
                club_id="arsenal",
                title=f"英超官方伤病追踪：{len(injured_now)} 名球员存在伤停或出战存疑",
                summary="；".join(summary_parts),
                url=f"https://fantasy.premierleague.com/statistics?team=arsenal&date={ref_now.strftime('%Y-%m-%d')}",
                source_name="FPL Official API",
                source_type="football_data",
                default_dimension="performance",
                dimension="performance",
                tier="Official",
                tone="cautious",
                entities=[m.name for m in injured_now[:6]],
                published_at=ref_now,
            )
        )

    high_load = sorted([m for m in merged if m.computed_load_risk == "high"], key=lambda x: -x.total_minutes)
    if high_load:
        top_str = "、".join(f"{m.name}({m.total_minutes}分钟)" for m in high_load[:5])
        signals.append(
            RawNewsItem(
                club_id="arsenal",
                title=f"四线真实出场负荷预警：{len(high_load)} 名主力处于高负荷区",
                summary=f"本季英超+欧冠+杯赛累计高负荷前列：{top_str}。",
                url=f"https://www.espn.com/soccer/team/stats/_/id/359/arsenal?date={ref_now.strftime('%Y-%m-%d')}",
                source_name="FPL + ESPN Four-Comp Workload",
                source_type="football_data",
                default_dimension="performance",
                dimension="performance",
                tier="Official",
                tone="cautious",
                entities=[m.name for m in high_load[:6]],
                published_at=ref_now,
            )
        )

    meta = PlayerStatsSyncMeta(
        last_sync_at=now_iso,
        last_tm_sync_at=new_tm_sync_at,
        fpl_ok=fpl_ok,
        espn_ok=espn_ok,
        tm_ok=tm_ok,
        matched_players=sum(1 for m in merged if m.sources),
        espn_cached_matches=len(espn_cache),
        reconciliation_proposals_created=len(proposals),
        warnings=warnings,
    )
    return merged, newly_cached_espn, proposals, signals, meta
