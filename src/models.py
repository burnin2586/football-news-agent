from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

TierLevel = Literal["Official", "Tier 1", "Tier 2", "Community"]
DimensionName = Literal["finance", "management", "performance", "media", "community"]

DIMENSION_LABELS_ZH: dict[DimensionName, str] = {
    "finance": "预算与财务",
    "management": "合同与高层",
    "performance": "赛程与伤病",
    "media": "媒体风向",
    "community": "球迷讨论",
}

DIMENSION_LABELS_EN: dict[DimensionName, str] = {
    "finance": "Budget & Finance",
    "management": "Contracts & Club",
    "performance": "Fixtures & Injuries",
    "media": "Media Radar",
    "community": "Fan Discussion",
}


class JournalistConfig(BaseModel):
    name: str
    x_handle: str
    outlet: str
    tier: TierLevel = "Tier 2"


class RSSFeedConfig(BaseModel):
    name: str
    url: str
    default_tier: TierLevel = "Tier 2"
    default_dimension: DimensionName = "media"
    require_keyword_match: bool = False
    strict_publisher_whitelist: bool = False


class RedditConfig(BaseModel):
    subreddit: str
    min_score: int = 20
    limit: int = 35
    preferred_flairs: list[str] = Field(default_factory=list)
    blocked_flairs: list[str] = Field(default_factory=list)


class ClubConfig(BaseModel):
    id: str
    name_zh: str
    name_en: str
    football_data_team_id: int = 57
    accent_color: str = "#EF0107"
    keywords: list[str] = Field(default_factory=list)
    rumor_guidance: str = ""
    journalists: list[JournalistConfig] = Field(default_factory=list)
    rss_feeds: list[RSSFeedConfig] = Field(default_factory=list)
    reddit: RedditConfig | None = None


class GlobalSettings(BaseModel):
    lookback_hours: int = 48
    max_items_per_club_for_llm: int = 60
    x_api_max_handles_per_run: int = 15
    x_api_max_tweets_per_handle: int = 10
    blocked_keywords: list[str] = Field(default_factory=list)
    blocked_domains: list[str] = Field(default_factory=list)
    blocked_publishers: list[str] = Field(default_factory=list)
    trusted_publishers: list[str] = Field(default_factory=list)


class AppConfig(BaseModel):
    settings: GlobalSettings
    clubs: list[ClubConfig]


# --- Baseline Ledger & Financial Simulator Models -----------------------------


class StructuralRule(BaseModel):
    id: str
    title: str
    detail: str


class FinancialBaseline(BaseModel):
    accounting_period: str
    psr_status: str
    psr_summary_zh: str
    est_annual_revenue_gbp_m: float
    est_annual_wage_bill_gbp_m: float
    est_annual_amortization_gbp_m: float
    uefa_scr_limit_pct: float = 70.0
    uefa_scr_est_pct: float = 68.0
    top_wage_ceiling_gbp_wk: int = 300000
    structural_rules: list[StructuralRule] = Field(default_factory=list)


class DecisionMaker(BaseModel):
    name: str
    role: str
    style: str


class ManagementBaseline(BaseModel):
    governance_note: str
    decision_makers: list[DecisionMaker] = Field(default_factory=list)


class SquadPlayer(BaseModel):
    name: str
    position: str
    age: int
    contract_expiry: str
    est_weekly_wage_gbp: int
    est_book_value_gbp_m: float = 0.0
    is_academy_pure_profit: bool = False
    role: str = "rotation_key"
    minute_load_risk: Literal["high", "medium", "low"] = "medium"
    notes: str = ""

    def months_remaining(self, ref_date: date | None = None) -> int:
        today = ref_date or date.today()
        expiry = date.fromisoformat(self.contract_expiry)
        months = (expiry.year - today.year) * 12 + (expiry.month - today.month)
        return max(0, months)

    def in_24m_decision_gate(self, ref_date: date | None = None) -> bool:
        return self.months_remaining(ref_date) <= 24


class BaselineConfig(BaseModel):
    financials: FinancialBaseline
    management: ManagementBaseline
    squad: list[SquadPlayer] = Field(default_factory=list)


class SCRSimulationRequest(BaseModel):
    incoming_fee_gbp_m: float = Field(default=0.0, ge=0.0, le=300.0)
    incoming_contract_years: int = Field(default=5, ge=1, le=8)
    incoming_weekly_wage_gbp: int = Field(default=0, ge=0, le=600000)
    incoming_agent_fee_pct: float = Field(default=8.0, ge=0.0, le=20.0)
    renewal_wage_raise_gbp_wk: int = Field(default=0, ge=0, le=400000)
    outgoing_player_name: str = ""
    outgoing_sale_fee_gbp_m: float = Field(default=0.0, ge=0.0, le=250.0)
    revenue_delta_gbp_m: float = Field(default=0.0, ge=-150.0, le=200.0)


class SCRSimulationResult(BaseModel):
    current_scr_pct: float
    projected_scr_pct: float
    scr_limit_pct: float
    headroom_after_pct: float
    incoming_annual_amort_m: float
    incoming_annual_wage_m: float
    renewal_annual_wage_m: float
    outgoing_wage_saved_m: float
    outgoing_amort_saved_m: float
    outgoing_book_value_m: float
    psr_profit_on_sale_m: float
    net_squad_cost_delta_m: float
    verdict: Literal["feasible", "tight", "breach"]
    explanation_zh: str
    explanation_en: str


# --- Signal & Sporting Snapshot Models ----------------------------------------


class RawNewsItem(BaseModel):
    club_id: str = "arsenal"
    title: str
    summary: str = ""
    url: str
    source_name: str
    source_type: Literal["rss", "reddit", "x_api", "football_data", "manual"]
    default_dimension: DimensionName = "media"
    dimension: DimensionName | None = None
    author: str = ""
    tier: TierLevel = "Tier 2"
    tone: str = "neutral"
    entities: list[str] = Field(default_factory=list)
    published_at: datetime
    score: int = 0
    flair: str = ""


class StoredSignal(BaseModel):
    id: int
    url_canon: str
    club_id: str
    dimension: DimensionName
    title: str
    summary: str
    url: str
    source_name: str
    source_type: str
    author: str
    tier: TierLevel
    tone: str
    entities: list[str] = Field(default_factory=list)
    score: int = 0
    published_at: datetime


class FixtureItem(BaseModel):
    utc_date: str
    competition: str
    opponent: str
    is_home: bool
    status: str
    result_str: str = ""
    rest_days_before: int | None = None


class FixtureLoadSnapshot(BaseModel):
    source: Literal["football_data_api", "unconfigured"] = "unconfigured"
    fetched_at: str
    league_position: int | None = None
    league_points: int | None = None
    played_games: int | None = None
    recent_form: str = ""
    upcoming_14d_matches: int = 0
    congestion_level: Literal["high", "moderate", "low", "unknown"] = "unknown"
    summary_zh: str = "未配置 FOOTBALL_DATA_API_KEY，当前通过发布会与赛报 RSS 追踪战绩与伤病信号。"
    recent_results: list[FixtureItem] = Field(default_factory=list)
    upcoming_fixtures: list[FixtureItem] = Field(default_factory=list)


class PlayerMetricsRecord(BaseModel):
    name: str
    fpl_id: int | None = None
    tm_id: str | None = None
    espn_id: str | None = None
    shirt_number: int | None = None
    position_primary: str = ""
    position_secondary: str = ""
    preferred_foot: str = ""
    height_cm: int | None = None
    age: int | None = None

    # Four-competition workload (EPL + UCL + FA Cup + Carabao Cup)
    pl_minutes: int = 0
    pl_starts: int = 0
    ucl_minutes: int = 0
    ucl_starts: int = 0
    cup_minutes: int = 0
    cup_starts: int = 0
    total_minutes: int = 0
    total_starts: int = 0
    recent_30d_minutes: int = 0

    # Performance & advanced per-90 stats (FPL official + ESPN all-comp)
    pl_goals: int = 0
    pl_assists: int = 0
    all_comp_goals: int = 0
    all_comp_assists: int = 0
    xg: float = 0.0
    xa: float = 0.0
    xgi: float = 0.0
    xg_per_90: float = 0.0
    xa_per_90: float = 0.0
    xgi_per_90: float = 0.0
    xgc_per_90: float = 0.0
    defensive_contrib_per_90: float = 0.0
    tackles: int = 0
    recoveries: int = 0
    cbi: int = 0
    clean_sheets: int = 0
    fpl_form: float = 0.0
    ict_index: float = 0.0

    # Availability & official injury feed (FPL)
    availability_status: str = "a"
    chance_of_playing_pct: int | None = None
    injury_news: str = ""

    # Transfermarkt asset & contract verification
    tm_market_value_eur_m: float | None = None
    tm_prev_market_value_eur_m: float | None = None
    tm_market_value_delta_pct: float | None = None
    tm_peak_market_value_eur_m: float | None = None
    tm_contract_expiry: str = ""
    tm_last_renewal: str = ""
    tm_profile_url: str = ""
    portrait_url: str = ""

    # Quantitative workload score
    load_score: int = 0
    computed_load_risk: Literal["high", "medium", "low"] = "low"
    sources: list[str] = Field(default_factory=list)
    updated_at: str = ""


class PlayerStatsSyncMeta(BaseModel):
    last_sync_at: str = ""
    last_tm_sync_at: str = ""
    fpl_ok: bool = False
    espn_ok: bool = False
    tm_ok: bool = False
    matched_players: int = 0
    espn_cached_matches: int = 0
    reconciliation_proposals_created: int = 0
    warnings: list[str] = Field(default_factory=list)


# --- Hypothesis, History, Resolution & Report Models --------------------------


class HypothesisSeed(BaseModel):
    id: str
    title: str
    category: str
    action_window: str
    initial_confidence: int = Field(ge=0, le=100)
    financial_constraint: str
    management_prior: str
    trigger_indicators: list[str] = Field(default_factory=list)
    weakening_indicators: list[str] = Field(default_factory=list)
    falsification_criteria: str


class HypothesesSeedConfig(BaseModel):
    hypotheses: list[HypothesisSeed]


class EvidenceLink(BaseModel):
    id: int = 0
    hypothesis_id: str
    signal_id: int
    direction: Literal["supports", "weakens"]
    weight: int = 1
    reason: str
    signal_title: str = ""
    signal_url: str = ""
    signal_source: str = ""
    signal_tier: str = ""
    signal_dimension: str = ""
    published_at: str = ""


class HypothesisHistoryPoint(BaseModel):
    recorded_at: str
    confidence: int
    note: str = ""


class HypothesisRecord(BaseModel):
    id: str
    title: str
    category: str
    action_window: str
    confidence: int
    baseline_confidence: int
    trend: Literal["rising", "falling", "stable"] = "stable"
    status: Literal["active", "confirmed", "partial", "falsified", "archived"] = "active"
    financial_feasibility: Literal["feasible", "tight", "breach", "neutral"] = "neutral"
    financial_constraint: str
    management_prior: str
    trigger_indicators: list[str] = Field(default_factory=list)
    weakening_indicators: list[str] = Field(default_factory=list)
    falsification_criteria: str
    rationale: str = ""
    resolution_note: str = ""
    resolved_at: str | None = None
    updated_at: str
    evidence: list[EvidenceLink] = Field(default_factory=list)
    history: list[HypothesisHistoryPoint] = Field(default_factory=list)


class TrackRecordSummary(BaseModel):
    total_active: int = 0
    total_resolved: int = 0
    confirmed: int = 0
    partial: int = 0
    falsified: int = 0
    weighted_hit_rate_pct: float | None = None


class BriefingCluster(BaseModel):
    topic: str
    signal_count: int
    distinct_sources: list[str]
    highest_tier: TierLevel
    interpretation: str
    sample_urls: list[str] = Field(default_factory=list)


class BaselineProposal(BaseModel):
    id: int
    target_type: Literal["squad", "financials", "management"]
    target_key: str
    proposed_change: str
    evidence_url: str
    evidence_title: str
    status: Literal["pending", "approved", "rejected"] = "pending"
    created_at: str
    decided_at: str | None = None


class StrategicReportRecord(BaseModel):
    id: int = 0
    title: str
    period_label: str
    mode: Literal["llm", "rule_engine"]
    executive_summary: str
    markdown_body: str
    html_body: str
    created_at: str
