from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from src.models import (
    BaselineConfig,
    BaselineProposal,
    DimensionName,
    EvidenceLink,
    FinancialBaseline,
    FixtureLoadSnapshot,
    HypothesesSeedConfig,
    HypothesisHistoryPoint,
    HypothesisRecord,
    HypothesisSeed,
    ManagementBaseline,
    PlayerMetricsRecord,
    PlayerStatsSyncMeta,
    RawNewsItem,
    SquadPlayer,
    StoredSignal,
    StrategicReportRecord,
    TrackRecordSummary,
)
from src.processor.filter import canonicalize_url

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "arsenal_intel.db"


def resolve_db_path(db_path: Path | str | None = None) -> Path:
    if db_path is not None:
        return Path(db_path)
    env_val = os.getenv("ARSENAL_INTEL_DB", "").strip()
    if env_val:
        p = Path(env_val)
        return p if p.is_absolute() else (PROJECT_ROOT / p)
    return DEFAULT_DB_PATH


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url_canon TEXT NOT NULL UNIQUE,
    club_id TEXT NOT NULL,
    dimension TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL,
    source_name TEXT NOT NULL,
    source_type TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    tier TEXT NOT NULL,
    tone TEXT NOT NULL DEFAULT 'neutral',
    entities_json TEXT NOT NULL DEFAULT '[]',
    score INTEGER NOT NULL DEFAULT 0,
    published_at TEXT NOT NULL,
    ingested_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_signals_published ON signals(published_at DESC);
CREATE INDEX IF NOT EXISTS idx_signals_dimension ON signals(dimension, published_at DESC);

CREATE TABLE IF NOT EXISTS hypotheses (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    action_window TEXT NOT NULL,
    confidence INTEGER NOT NULL,
    baseline_confidence INTEGER NOT NULL,
    trend TEXT NOT NULL DEFAULT 'stable',
    status TEXT NOT NULL DEFAULT 'active',
    financial_feasibility TEXT NOT NULL DEFAULT 'neutral',
    financial_constraint TEXT NOT NULL,
    management_prior TEXT NOT NULL,
    trigger_indicators_json TEXT NOT NULL DEFAULT '[]',
    weakening_indicators_json TEXT NOT NULL DEFAULT '[]',
    falsification_criteria TEXT NOT NULL,
    rationale TEXT NOT NULL DEFAULT '',
    resolution_note TEXT NOT NULL DEFAULT '',
    resolved_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hypothesis_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hypothesis_id TEXT NOT NULL,
    confidence INTEGER NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    recorded_at TEXT NOT NULL,
    FOREIGN KEY(hypothesis_id) REFERENCES hypotheses(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_hyp_history ON hypothesis_history(hypothesis_id, recorded_at ASC);

CREATE TABLE IF NOT EXISTS hypothesis_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hypothesis_id TEXT NOT NULL,
    signal_id INTEGER NOT NULL,
    direction TEXT NOT NULL,
    weight INTEGER NOT NULL DEFAULT 1,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(hypothesis_id, signal_id),
    FOREIGN KEY(hypothesis_id) REFERENCES hypotheses(id) ON DELETE CASCADE,
    FOREIGN KEY(signal_id) REFERENCES signals(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS baseline_squad (
    name TEXT PRIMARY KEY,
    position TEXT NOT NULL,
    age INTEGER NOT NULL,
    contract_expiry TEXT NOT NULL,
    est_weekly_wage_gbp INTEGER NOT NULL,
    est_book_value_gbp_m REAL NOT NULL DEFAULT 0.0,
    is_academy_pure_profit INTEGER NOT NULL DEFAULT 0,
    role TEXT NOT NULL,
    minute_load_risk TEXT NOT NULL DEFAULT 'medium',
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS baseline_meta (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS baseline_proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target_type TEXT NOT NULL,
    target_key TEXT NOT NULL,
    proposed_change TEXT NOT NULL,
    evidence_url TEXT NOT NULL,
    evidence_title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    decided_at TEXT,
    UNIQUE(target_key, proposed_change)
);

CREATE TABLE IF NOT EXISTS strategic_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    period_label TEXT NOT NULL,
    mode TEXT NOT NULL,
    executive_summary TEXT NOT NULL,
    markdown_body TEXT NOT NULL,
    html_body TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS player_metrics (
    name TEXT PRIMARY KEY,
    metrics_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS espn_match_cache (
    event_id TEXT PRIMARY KEY,
    league_slug TEXT NOT NULL,
    match_date TEXT NOT NULL,
    match_name TEXT NOT NULL,
    roster_json TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);
"""


class IntelDatabase:
    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = resolve_db_path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            # Safe idempotent migration for pre-v2.1 databases
            existing_cols = {
                row["name"] for row in conn.execute("PRAGMA table_info(hypotheses)").fetchall()
            }
            for col_name, col_def in (
                ("financial_feasibility", "TEXT NOT NULL DEFAULT 'neutral'"),
                ("resolution_note", "TEXT NOT NULL DEFAULT ''"),
                ("resolved_at", "TEXT"),
            ):
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE hypotheses ADD COLUMN {col_name} {col_def}")

    # --- Baseline & Hypothesis Seeding ----------------------------------------

    def sync_baseline_and_hypotheses(
        self,
        baseline: BaselineConfig,
        hyp_seed: HypothesesSeedConfig,
        overwrite: bool = False,
    ) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self.connect() as conn:
            # 1. Financials & Management metadata
            for meta_key, model_obj in (
                ("financials", baseline.financials),
                ("management", baseline.management),
            ):
                if overwrite:
                    conn.execute(
                        "INSERT OR REPLACE INTO baseline_meta (key, value_json, updated_at) VALUES (?, ?, ?)",
                        (meta_key, model_obj.model_dump_json(), now_iso),
                    )
                else:
                    conn.execute(
                        "INSERT OR IGNORE INTO baseline_meta (key, value_json, updated_at) VALUES (?, ?, ?)",
                        (meta_key, model_obj.model_dump_json(), now_iso),
                    )

            # 2. Squad contract & amortization table
            if overwrite:
                current_names = [p.name for p in baseline.squad]
                if current_names:
                    placeholders = ",".join("?" for _ in current_names)
                    conn.execute(
                        f"DELETE FROM baseline_squad WHERE name NOT IN ({placeholders})",
                        current_names,
                    )
                else:
                    conn.execute("DELETE FROM baseline_squad")
            sql_squad = (
                "INSERT OR REPLACE INTO baseline_squad "
                if overwrite
                else "INSERT OR IGNORE INTO baseline_squad "
            ) + (
                "(name, position, age, contract_expiry, est_weekly_wage_gbp, est_book_value_gbp_m, "
                "is_academy_pure_profit, role, minute_load_risk, notes, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            )
            for p in baseline.squad:
                conn.execute(
                    sql_squad,
                    (
                        p.name,
                        p.position,
                        p.age,
                        p.contract_expiry,
                        p.est_weekly_wage_gbp,
                        p.est_book_value_gbp_m,
                        1 if p.is_academy_pure_profit else 0,
                        p.role,
                        p.minute_load_risk,
                        p.notes,
                        now_iso,
                    ),
                )

            # 3. Hypotheses seed
            sql_hyp = (
                "INSERT OR REPLACE INTO hypotheses "
                if overwrite
                else "INSERT OR IGNORE INTO hypotheses "
            ) + (
                "(id, title, category, action_window, confidence, baseline_confidence, trend, status, "
                "financial_constraint, management_prior, trigger_indicators_json, weakening_indicators_json, "
                "falsification_criteria, rationale, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'stable', 'active', ?, ?, ?, ?, ?, '', ?)"
            )
            for h in hyp_seed.hypotheses:
                cur = conn.execute(
                    sql_hyp,
                    (
                        h.id,
                        h.title,
                        h.category,
                        h.action_window,
                        h.initial_confidence,
                        h.initial_confidence,
                        h.financial_constraint,
                        h.management_prior,
                        json.dumps(h.trigger_indicators, ensure_ascii=False),
                        json.dumps(h.weakening_indicators, ensure_ascii=False),
                        h.falsification_criteria,
                        now_iso,
                    ),
                )
                if cur.rowcount > 0:
                    existing_hist = conn.execute(
                        "SELECT COUNT(*) AS cnt FROM hypothesis_history WHERE hypothesis_id = ?",
                        (h.id,),
                    ).fetchone()
                    if existing_hist and int(existing_hist["cnt"]) == 0:
                        conn.execute(
                            "INSERT INTO hypothesis_history (hypothesis_id, confidence, note, recorded_at) VALUES (?, ?, ?, ?)",
                            (h.id, h.initial_confidence, "初始基准锚点", now_iso),
                        )

    # --- Signals CRUD ---------------------------------------------------------

    def upsert_signals(self, items: list[RawNewsItem]) -> tuple[int, list[StoredSignal]]:
        """Insert or update signals by canonical URL. Returns (newly_inserted_count, all_stored_records)."""
        now_iso = datetime.now(timezone.utc).isoformat()
        inserted = 0
        stored: list[StoredSignal] = []

        with self.connect() as conn:
            for it in items:
                canon = canonicalize_url(it.url)
                dim: DimensionName = it.dimension or it.default_dimension
                pub_utc = (
                    it.published_at.astimezone(timezone.utc)
                    if it.published_at.tzinfo
                    else it.published_at.replace(tzinfo=timezone.utc)
                )
                existing = conn.execute(
                    "SELECT id FROM signals WHERE url_canon = ?", (canon,)
                ).fetchone()
                if existing is None:
                    cur = conn.execute(
                        """
                        INSERT INTO signals
                        (url_canon, club_id, dimension, title, summary, url, source_name, source_type,
                         author, tier, tone, entities_json, score, published_at, ingested_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            canon,
                            it.club_id,
                            dim,
                            it.title,
                            it.summary,
                            it.url,
                            it.source_name,
                            it.source_type,
                            it.author,
                            it.tier,
                            it.tone,
                            json.dumps(it.entities, ensure_ascii=False),
                            it.score,
                            pub_utc.isoformat(),
                            now_iso,
                        ),
                    )
                    sig_id = int(cur.lastrowid)
                    inserted += 1
                else:
                    sig_id = int(existing["id"])
                    conn.execute(
                        """
                        UPDATE signals
                        SET score = MAX(score, ?), entities_json = ?, tone = ?
                        WHERE id = ?
                        """,
                        (it.score, json.dumps(it.entities, ensure_ascii=False), it.tone, sig_id),
                    )

                row = conn.execute("SELECT * FROM signals WHERE id = ?", (sig_id,)).fetchone()
                if row is not None:
                    stored.append(self._row_to_signal(row))

        return inserted, stored

    def list_signals(
        self,
        days: int = 14,
        dimension: str | None = None,
        tier: str | None = None,
        limit: int = 100,
    ) -> list[StoredSignal]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        clauses = ["published_at >= ?"]
        params: list[object] = [cutoff]
        if dimension and dimension != "all":
            clauses.append("dimension = ?")
            params.append(dimension)
        if tier and tier != "all":
            clauses.append("tier = ?")
            params.append(tier)
        params.append(limit)

        sql = f"SELECT * FROM signals WHERE {' AND '.join(clauses)} ORDER BY published_at DESC LIMIT ?"
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_signal(r) for r in rows]

    def count_signals_by_dimension(self, days: int = 7) -> dict[str, int]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        counts = {"finance": 0, "management": 0, "performance": 0, "media": 0, "community": 0}
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT dimension, COUNT(*) AS cnt FROM signals WHERE published_at >= ? GROUP BY dimension",
                (cutoff,),
            ).fetchall()
        for r in rows:
            if r["dimension"] in counts:
                counts[r["dimension"]] = int(r["cnt"])
        return counts

    @staticmethod
    def _row_to_signal(row: sqlite3.Row) -> StoredSignal:
        return StoredSignal(
            id=int(row["id"]),
            url_canon=row["url_canon"],
            club_id=row["club_id"],
            dimension=row["dimension"],
            title=row["title"],
            summary=row["summary"],
            url=row["url"],
            source_name=row["source_name"],
            source_type=row["source_type"],
            author=row["author"],
            tier=row["tier"],
            tone=row["tone"],
            entities=json.loads(row["entities_json"] or "[]"),
            score=int(row["score"]),
            published_at=datetime.fromisoformat(row["published_at"]),
        )

    # --- Baseline Readers & Proposals -----------------------------------------

    def get_financial_baseline(self) -> FinancialBaseline | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value_json FROM baseline_meta WHERE key = 'financials'").fetchone()
        return FinancialBaseline.model_validate_json(row["value_json"]) if row else None

    def get_management_baseline(self) -> ManagementBaseline | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value_json FROM baseline_meta WHERE key = 'management'").fetchone()
        return ManagementBaseline.model_validate_json(row["value_json"]) if row else None

    def save_fixture_snapshot(self, snapshot: FixtureLoadSnapshot) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO baseline_meta (key, value_json, updated_at) VALUES ('fixture_snapshot', ?, ?)",
                (snapshot.model_dump_json(), now_iso),
            )

    def get_fixture_snapshot(self) -> FixtureLoadSnapshot | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value_json FROM baseline_meta WHERE key = 'fixture_snapshot'").fetchone()
        return FixtureLoadSnapshot.model_validate_json(row["value_json"]) if row else None

    def save_player_stats_meta(self, meta: PlayerStatsSyncMeta) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO baseline_meta (key, value_json, updated_at) VALUES ('player_stats_meta', ?, ?)",
                (meta.model_dump_json(), now_iso),
            )

    def get_player_stats_meta(self) -> PlayerStatsSyncMeta | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value_json FROM baseline_meta WHERE key = 'player_stats_meta'").fetchone()
        return PlayerStatsSyncMeta.model_validate_json(row["value_json"]) if row else None

    def upsert_player_metrics(self, records: list[PlayerMetricsRecord]) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self.connect() as conn:
            for rec in records:
                conn.execute(
                    "INSERT OR REPLACE INTO player_metrics (name, metrics_json, updated_at) VALUES (?, ?, ?)",
                    (rec.name, rec.model_dump_json(), rec.updated_at or now_iso),
                )

    def list_player_metrics(self) -> list[PlayerMetricsRecord]:
        with self.connect() as conn:
            rows = conn.execute("SELECT metrics_json FROM player_metrics").fetchall()
        records = [PlayerMetricsRecord.model_validate_json(r["metrics_json"]) for r in rows]
        records.sort(key=lambda m: (-m.total_minutes, m.name))
        return records

    def get_player_metrics_map(self) -> dict[str, PlayerMetricsRecord]:
        return {m.name: m for m in self.list_player_metrics()}

    def save_espn_match_cache(self, matches: dict[str, dict]) -> None:
        if not matches:
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        with self.connect() as conn:
            for ev_id, rec in matches.items():
                conn.execute(
                    """
                    INSERT OR REPLACE INTO espn_match_cache
                    (event_id, league_slug, match_date, match_name, roster_json, fetched_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(ev_id),
                        str(rec.get("league_slug") or ""),
                        str(rec.get("match_date") or ""),
                        str(rec.get("match_name") or ""),
                        json.dumps(rec.get("roster") or [], ensure_ascii=False),
                        str(rec.get("fetched_at") or now_iso),
                    ),
                )

    def load_espn_match_cache(self) -> dict[str, dict]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM espn_match_cache").fetchall()
        out: dict[str, dict] = {}
        for r in rows:
            out[str(r["event_id"])] = {
                "event_id": str(r["event_id"]),
                "league_slug": r["league_slug"],
                "match_date": r["match_date"],
                "match_name": r["match_name"],
                "roster": json.loads(r["roster_json"] or "[]"),
                "fetched_at": r["fetched_at"],
            }
        return out

    def list_squad(self) -> list[SquadPlayer]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM baseline_squad ORDER BY est_weekly_wage_gbp DESC, name ASC"
            ).fetchall()
        return [
            SquadPlayer(
                name=r["name"],
                position=r["position"],
                age=int(r["age"]),
                contract_expiry=r["contract_expiry"],
                est_weekly_wage_gbp=int(r["est_weekly_wage_gbp"]),
                est_book_value_gbp_m=float(r["est_book_value_gbp_m"]),
                is_academy_pure_profit=bool(r["is_academy_pure_profit"]),
                role=r["role"],
                minute_load_risk=r["minute_load_risk"],
                notes=r["notes"],
            )
            for r in rows
        ]

    def add_baseline_proposal(
        self,
        target_type: str,
        target_key: str,
        proposed_change: str,
        evidence_url: str,
        evidence_title: str,
    ) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO baseline_proposals
                (target_type, target_key, proposed_change, evidence_url, evidence_title, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'pending', ?)
                """,
                (target_type, target_key, proposed_change, evidence_url, evidence_title, now_iso),
            )
            return cur.rowcount > 0

    def list_baseline_proposals(self, status: str | None = "pending") -> list[BaselineProposal]:
        with self.connect() as conn:
            if status and status != "all":
                rows = conn.execute(
                    "SELECT * FROM baseline_proposals WHERE status = ? ORDER BY id DESC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM baseline_proposals ORDER BY id DESC").fetchall()
        return [
            BaselineProposal(
                id=int(r["id"]),
                target_type=r["target_type"],
                target_key=r["target_key"],
                proposed_change=r["proposed_change"],
                evidence_url=r["evidence_url"],
                evidence_title=r["evidence_title"],
                status=r["status"],
                created_at=r["created_at"],
                decided_at=r["decided_at"],
            )
            for r in rows
        ]

    def decide_baseline_proposal(self, proposal_id: int, decision: str) -> BaselineProposal:
        if decision not in ("approved", "rejected"):
            raise ValueError("decision must be 'approved' or 'rejected'")
        now_iso = datetime.now(timezone.utc).isoformat()
        date_short = now_iso[:10]
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM baseline_proposals WHERE id = ?", (proposal_id,)).fetchone()
            if row is None:
                raise KeyError(f"未找到提案 #{proposal_id}")
            conn.execute(
                "UPDATE baseline_proposals SET status = ?, decided_at = ? WHERE id = ?",
                (decision, now_iso, proposal_id),
            )
            if decision == "approved" and row["target_type"] == "squad":
                player = conn.execute(
                    "SELECT notes FROM baseline_squad WHERE LOWER(name) = LOWER(?)",
                    (row["target_key"],),
                ).fetchone()
                if player is not None:
                    appended = f"{player['notes']} [{date_short} 已确认更新: {row['proposed_change']}]".strip()
                    conn.execute(
                        "UPDATE baseline_squad SET notes = ?, updated_at = ? WHERE LOWER(name) = LOWER(?)",
                        (appended, now_iso, row["target_key"]),
                    )
            updated = conn.execute("SELECT * FROM baseline_proposals WHERE id = ?", (proposal_id,)).fetchone()
        assert updated is not None
        return BaselineProposal(
            id=int(updated["id"]),
            target_type=updated["target_type"],
            target_key=updated["target_key"],
            proposed_change=updated["proposed_change"],
            evidence_url=updated["evidence_url"],
            evidence_title=updated["evidence_title"],
            status=updated["status"],
            created_at=updated["created_at"],
            decided_at=updated["decided_at"],
        )

    # --- Hypotheses & Evidence CRUD -------------------------------------------

    def list_hypotheses(self, include_evidence: bool = True) -> list[HypothesisRecord]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM hypotheses WHERE status != 'archived' ORDER BY confidence DESC, id ASC"
            ).fetchall()
            records: list[HypothesisRecord] = []
            for r in rows:
                ev_list: list[EvidenceLink] = []
                if include_evidence:
                    ev_rows = conn.execute(
                        """
                        SELECT e.*, s.title AS signal_title, s.url AS signal_url,
                               s.source_name AS signal_source, s.tier AS signal_tier,
                               s.dimension AS signal_dimension, s.published_at AS published_at
                        FROM hypothesis_evidence e
                        JOIN signals s ON s.id = e.signal_id
                        WHERE e.hypothesis_id = ?
                        ORDER BY e.weight DESC, s.published_at DESC
                        LIMIT 15
                        """,
                        (r["id"],),
                    ).fetchall()
                    ev_list = [
                        EvidenceLink(
                            id=int(ev["id"]),
                            hypothesis_id=ev["hypothesis_id"],
                            signal_id=int(ev["signal_id"]),
                            direction=ev["direction"],
                            weight=int(ev["weight"]),
                            reason=ev["reason"],
                            signal_title=ev["signal_title"],
                            signal_url=ev["signal_url"],
                            signal_source=ev["signal_source"],
                            signal_tier=ev["signal_tier"],
                            signal_dimension=ev["signal_dimension"],
                            published_at=ev["published_at"],
                        )
                        for ev in ev_rows
                    ]

                hist_rows = conn.execute(
                    "SELECT recorded_at, confidence, note FROM hypothesis_history WHERE hypothesis_id = ? ORDER BY id ASC LIMIT 30",
                    (r["id"],),
                ).fetchall()
                history_pts = [
                    HypothesisHistoryPoint(
                        recorded_at=hr["recorded_at"],
                        confidence=int(hr["confidence"]),
                        note=hr["note"],
                    )
                    for hr in hist_rows
                ]

                records.append(
                    HypothesisRecord(
                        id=r["id"],
                        title=r["title"],
                        category=r["category"],
                        action_window=r["action_window"],
                        confidence=int(r["confidence"]),
                        baseline_confidence=int(r["baseline_confidence"]),
                        trend=r["trend"],
                        status=r["status"],
                        financial_feasibility=r["financial_feasibility"] or "neutral",
                        financial_constraint=r["financial_constraint"],
                        management_prior=r["management_prior"],
                        trigger_indicators=json.loads(r["trigger_indicators_json"] or "[]"),
                        weakening_indicators=json.loads(r["weakening_indicators_json"] or "[]"),
                        falsification_criteria=r["falsification_criteria"],
                        rationale=r["rationale"],
                        resolution_note=r["resolution_note"] or "",
                        resolved_at=r["resolved_at"],
                        updated_at=r["updated_at"],
                        evidence=ev_list,
                        history=history_pts,
                    )
                )
        return records

    def create_hypothesis(self, seed: HypothesisSeed) -> HypothesisRecord:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO hypotheses
                (id, title, category, action_window, confidence, baseline_confidence, trend, status,
                 financial_constraint, management_prior, trigger_indicators_json, weakening_indicators_json,
                 falsification_criteria, rationale, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'stable', 'active', ?, ?, ?, ?, ?, '', ?)
                """,
                (
                    seed.id,
                    seed.title,
                    seed.category,
                    seed.action_window,
                    seed.initial_confidence,
                    seed.initial_confidence,
                    seed.financial_constraint,
                    seed.management_prior,
                    json.dumps(seed.trigger_indicators, ensure_ascii=False),
                    json.dumps(seed.weakening_indicators, ensure_ascii=False),
                    seed.falsification_criteria,
                    now_iso,
                ),
            )
            conn.execute(
                "INSERT INTO hypothesis_history (hypothesis_id, confidence, note, recorded_at) VALUES (?, ?, ?, ?)",
                (seed.id, seed.initial_confidence, "新建自定义命题", now_iso),
            )
        return next(h for h in self.list_hypotheses() if h.id == seed.id)

    def link_evidence(
        self,
        hypothesis_id: str,
        signal_id: int,
        direction: str,
        weight: int,
        reason: str,
    ) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO hypothesis_evidence
                (hypothesis_id, signal_id, direction, weight, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (hypothesis_id, signal_id, direction, weight, reason, now_iso),
            )

    def update_hypothesis_assessment(
        self,
        hypothesis_id: str,
        confidence: int,
        trend: str,
        rationale: str,
        financial_feasibility: str | None = None,
        history_note: str = "推演刷新",
    ) -> None:
        clamped = max(5, min(95, int(confidence)))
        now_iso = datetime.now(timezone.utc).isoformat()
        with self.connect() as conn:
            # Do not overwrite already-resolved hypotheses
            row = conn.execute("SELECT status, confidence FROM hypotheses WHERE id = ?", (hypothesis_id,)).fetchone()
            if row is None or row["status"] != "active":
                return
            if financial_feasibility:
                conn.execute(
                    "UPDATE hypotheses SET confidence = ?, trend = ?, rationale = ?, financial_feasibility = ?, updated_at = ? WHERE id = ?",
                    (clamped, trend, rationale, financial_feasibility, now_iso, hypothesis_id),
                )
            else:
                conn.execute(
                    "UPDATE hypotheses SET confidence = ?, trend = ?, rationale = ?, updated_at = ? WHERE id = ?",
                    (clamped, trend, rationale, now_iso, hypothesis_id),
                )
            last_hist = conn.execute(
                "SELECT confidence, recorded_at FROM hypothesis_history WHERE hypothesis_id = ? ORDER BY id DESC LIMIT 1",
                (hypothesis_id,),
            ).fetchone()
            # Record snapshot if first entry, confidence changed, or different day
            if (
                last_hist is None
                or int(last_hist["confidence"]) != clamped
                or str(last_hist["recorded_at"])[:10] != now_iso[:10]
            ):
                conn.execute(
                    "INSERT INTO hypothesis_history (hypothesis_id, confidence, note, recorded_at) VALUES (?, ?, ?, ?)",
                    (hypothesis_id, clamped, history_note, now_iso),
                )

    def resolve_hypothesis(
        self,
        hypothesis_id: str,
        status: str,
        resolution_note: str,
    ) -> HypothesisRecord:
        if status not in ("active", "confirmed", "partial", "falsified"):
            raise ValueError("status must be active, confirmed, partial, or falsified")
        now_iso = datetime.now(timezone.utc).isoformat()
        resolved_ts = None if status == "active" else now_iso
        with self.connect() as conn:
            row = conn.execute("SELECT id, confidence FROM hypotheses WHERE id = ?", (hypothesis_id,)).fetchone()
            if row is None:
                raise KeyError(f"未找到命题 {hypothesis_id}")
            conn.execute(
                "UPDATE hypotheses SET status = ?, resolution_note = ?, resolved_at = ?, updated_at = ? WHERE id = ?",
                (status, resolution_note.strip(), resolved_ts, now_iso, hypothesis_id),
            )
            conn.execute(
                "INSERT INTO hypothesis_history (hypothesis_id, confidence, note, recorded_at) VALUES (?, ?, ?, ?)",
                (hypothesis_id, int(row["confidence"]), f"状态结算: {status}", now_iso),
            )
        return next(h for h in self.list_hypotheses() if h.id == hypothesis_id)

    def get_track_record_summary(self) -> TrackRecordSummary:
        with self.connect() as conn:
            rows = conn.execute("SELECT status FROM hypotheses WHERE status != 'archived'").fetchall()
        active = sum(1 for r in rows if r["status"] == "active")
        confirmed = sum(1 for r in rows if r["status"] == "confirmed")
        partial = sum(1 for r in rows if r["status"] == "partial")
        falsified = sum(1 for r in rows if r["status"] == "falsified")
        resolved = confirmed + partial + falsified
        hit_rate = round(((confirmed + 0.5 * partial) / resolved) * 100.0, 1) if resolved > 0 else None
        return TrackRecordSummary(
            total_active=active,
            total_resolved=resolved,
            confirmed=confirmed,
            partial=partial,
            falsified=falsified,
            weighted_hit_rate_pct=hit_rate,
        )

    # --- Strategic Reports CRUD -----------------------------------------------

    def save_report(self, report: StrategicReportRecord) -> StrategicReportRecord:
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO strategic_reports
                (title, period_label, mode, executive_summary, markdown_body, html_body, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report.title,
                    report.period_label,
                    report.mode,
                    report.executive_summary,
                    report.markdown_body,
                    report.html_body,
                    report.created_at,
                ),
            )
            rep_id = int(cur.lastrowid)
        return report.model_copy(update={"id": rep_id})

    def list_reports(self, limit: int = 10) -> list[StrategicReportRecord]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM strategic_reports ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [
            StrategicReportRecord(
                id=int(r["id"]),
                title=r["title"],
                period_label=r["period_label"],
                mode=r["mode"],
                executive_summary=r["executive_summary"],
                markdown_body=r["markdown_body"],
                html_body=r["html_body"],
                created_at=r["created_at"],
            )
            for r in rows
        ]
