from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from typing import Literal
from zoneinfo import ZoneInfo

import httpx

from src.collectors.rss import TIER_RANK
from src.delivery.renderer import render_report_html, render_report_markdown
from src.engine.briefing_detector import detect_coordinated_briefings, evaluate_baseline_alerts
from src.engine.financial_simulator import score_hypothesis_financial_feasibility
from src.models import (
    DIMENSION_LABELS_ZH,
    BriefingCluster,
    HypothesisRecord,
    SquadPlayer,
    StoredSignal,
    StrategicReportRecord,
)
from src.storage.db import IntelDatabase

DEFAULT_LLM_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
DEFAULT_LLM_MODEL = "gemini-2.5-flash"

TIER_EVIDENCE_WEIGHT = {
    "Official": 4,
    "Tier 1": 3,
    "Tier 2": 2,
    "Community": 1,
}

PROPOSAL_PATTERNS: list[tuple[tuple[str, ...], str]] = [
    (("signs new contract", "agreed new contract", "signed a new deal", "contract extension agreed"), "疑似达成续约节点，建议核实新合同到期年份与周薪变更"),
    (("ruled out for", "undergo surgery", "hamstring injury", "ACL", "weeks out"), "出现重要伤停信号，建议核实负荷风险与缺阵周期"),
    (("completed move", "here we go", "medical booked", "official: arsenal sign"), "出现实质转会交割信号，建议核实阵容账本增删"),
]


def _strip_code_fence(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _extract_rule_proposals(
    signals: list[StoredSignal],
    squad: list[SquadPlayer],
    db: IntelDatabase,
) -> int:
    squad_names = [p.name for p in squad]
    created = 0
    for sig in signals:
        if sig.tier not in ("Official", "Tier 1"):
            continue
        lowered = f"{sig.title} {sig.summary}".lower()
        matched_players = [
            name for name in squad_names if name.split()[-1].lower() in lowered or name.lower() in lowered
        ]
        if not matched_players:
            continue
        for phrases, note_template in PROPOSAL_PATTERNS:
            if any(p.lower() in lowered for p in phrases):
                for player_name in matched_players[:2]:
                    added = db.add_baseline_proposal(
                        target_type="squad",
                        target_key=player_name,
                        proposed_change=f"{note_template}（来源：{sig.source_name}）",
                        evidence_url=sig.url,
                        evidence_title=sig.title,
                    )
                    if added:
                        created += 1
    return created


def _run_rule_inference(
    db: IntelDatabase,
    signals_14d: list[StoredSignal],
    briefings: list[BriefingCluster],
    alerts: dict,
    financials,
    squad: list[SquadPlayer],
) -> list[HypothesisRecord]:
    hypotheses = db.list_hypotheses(include_evidence=False)
    briefing_topics_lower = {b.topic.lower() for b in briefings}

    for hyp in hypotheses:
        if hyp.status != "active":
            continue
        support_score = 0
        weaken_score = 0
        support_count = 0
        weaken_count = 0

        for sig in signals_14d:
            combined = f"{sig.title} {sig.summary}".lower()
            pos_hits = [kw for kw in hyp.trigger_indicators if kw.lower() in combined]
            neg_hits = [kw for kw in hyp.weakening_indicators if kw.lower() in combined]
            if not pos_hits and not neg_hits:
                continue

            weight = TIER_EVIDENCE_WEIGHT.get(sig.tier, 1)
            if len(pos_hits) >= len(neg_hits) and pos_hits:
                support_score += weight
                support_count += 1
                db.link_evidence(
                    hypothesis_id=hyp.id,
                    signal_id=sig.id,
                    direction="supports",
                    weight=weight,
                    reason=f"{sig.tier} {DIMENSION_LABELS_ZH[sig.dimension]}信号命中触发词 [{', '.join(pos_hits[:3])}]",
                )
            elif neg_hits:
                weaken_score += weight
                weaken_count += 1
                db.link_evidence(
                    hypothesis_id=hyp.id,
                    signal_id=sig.id,
                    direction="weakens",
                    weight=weight,
                    reason=f"{sig.tier} {DIMENSION_LABELS_ZH[sig.dimension]}信号命中削弱词 [{', '.join(neg_hits[:3])}]",
                )

        # Structural bonus from coordinated multi-reporter briefings
        briefing_bonus = 0
        for kw in hyp.trigger_indicators:
            if any(kw.lower() in topic for topic in briefing_topics_lower):
                briefing_bonus = 4
                break

        # Deterministic financial feasibility score from UEFA 70% SCR simulator
        fin_tag, fin_adj = score_hypothesis_financial_feasibility(hyp, financials, squad)

        raw_delta = int((support_score - weaken_score) * 1.5) + briefing_bonus + fin_adj
        clamped_delta = max(-22, min(20, raw_delta))
        new_conf = max(10, min(92, hyp.baseline_confidence + clamped_delta))

        if new_conf >= hyp.baseline_confidence + 3:
            trend = "rising"
        elif new_conf <= hyp.baseline_confidence - 3:
            trend = "falling"
        else:
            trend = "stable"

        fin_label_zh = {
            "feasible": "预算较宽裕",
            "tight": "预算偏紧",
            "breach": "超出预算红线",
            "neutral": "预算影响中性",
        }.get(fin_tag, "预算影响中性")
        scr_note = (
            f"当前离欧足联 70% 花钱上限还剩 {alerts['scr_headroom_pct']}%（{fin_label_zh}）；"
            if alerts.get("scr_headroom_pct") is not None
            else ""
        )
        rationale = (
            f"{scr_note}近 14 天找到 {support_count} 条支持新闻、{weaken_count} 条反向新闻"
            + ("，且多家靠谱媒体同周聚焦了相关名字。" if briefing_bonus else "。")
            + (
                "综合来看，这件事发生的可能性正在上升。"
                if trend == "rising"
                else ("目前阻力较大，短期落地的可能性有所下降。" if trend == "falling" else "目前保持原有判断，等待新消息推动。")
            )
        )
        db.update_hypothesis_assessment(
            hyp.id,
            new_conf,
            trend,
            rationale,
            financial_feasibility=fin_tag,
            history_note=f"规则更新 (+{support_count}/-{weaken_count} 条新闻)",
        )

    return db.list_hypotheses(include_evidence=True)


def run_hypothesis_inference(
    db: IntelDatabase,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    client: httpx.Client | None = None,
) -> tuple[list[HypothesisRecord], list[BriefingCluster], Literal["llm", "rule_engine"], list[str]]:
    """Run 5-dimension evidence linking + optional LLM ACH strategic refinement."""
    warnings: list[str] = []
    signals_14d = db.list_signals(days=14, limit=120)
    signals_7d = db.list_signals(days=7, limit=80)
    squad = db.list_squad()
    financials = db.get_financial_baseline()
    fixture_snap = db.get_fixture_snapshot()
    player_metrics = db.get_player_metrics_map()

    briefings = detect_coordinated_briefings(signals_7d)
    alerts = evaluate_baseline_alerts(squad, financials, fixture_snap, player_metrics=player_metrics)
    _extract_rule_proposals(signals_7d, squad, db)

    # Always run deterministic evidence linker first so evidence table is populated & reproducible
    updated_hyps = _run_rule_inference(db, signals_14d, briefings, alerts, financials, squad)

    resolved_key = (api_key if api_key is not None else os.getenv("LLM_API_KEY", "")).strip()
    if not resolved_key or not signals_7d:
        return updated_hyps, briefings, "rule_engine", warnings

    resolved_base = (
        base_url if base_url is not None else os.getenv("LLM_BASE_URL", DEFAULT_LLM_BASE_URL)
    ).rstrip("/")
    resolved_model = (model if model is not None else os.getenv("LLM_MODEL", DEFAULT_LLM_MODEL)).strip()
    allowed_urls = {s.url: s for s in signals_14d}

    system_prompt = (
        "你是阿森纳足球俱乐部的首席战略情报分析师，精通英超 PSR / 欧足联 70% SCR 财务核算、"
        "体育总监转会结构博弈、阵容合同周期管理与媒体放风识别。\n"
        "请根据提供的【基准账本约束】【多记者协同放风簇】与【近7日五维情报】，用竞争性假设法（ACH）更新每条推演命题：\n"
        "1. 严禁脱离输入证据编造事实或链接；短期社区情绪波动对 KSE/Arteta 决策权重较低，除非叠加伤病危机、战绩滑坡或财务窗口。\n"
        "2. 输出合法 JSON，格式为：\n"
        '{"assessments": [{"id": "H-...", "confidence": 0-95, "trend": "rising|falling|stable", "rationale": "2-3句穿透五维因果的中文推演"}], '
        '"proposals": [{"target_type": "squad|financials|management", "target_key": "球员或指标名", "proposed_change": "建议变更内容", "evidence_url": "必须原样取自输入信号URL"}]}'
    )

    user_payload = {
        "financial_baseline": financials.model_dump() if financials else {},
        "baseline_alerts": alerts,
        "coordinated_briefings": [b.model_dump() for b in briefings],
        "hypotheses": [
            {
                "id": h.id,
                "title": h.title,
                "category": h.category,
                "action_window": h.action_window,
                "rule_confidence": h.confidence,
                "financial_constraint": h.financial_constraint,
                "management_prior": h.management_prior,
            }
            for h in updated_hyps
        ],
        "recent_signals": [
            {
                "dimension": s.dimension,
                "tier": s.tier,
                "title": s.title,
                "summary": s.summary[:220],
                "source": s.source_name,
                "author": s.author,
                "entities": s.entities,
                "url": s.url,
            }
            for s in signals_7d[:45]
        ],
    }

    owns_client = client is None
    http = client or httpx.Client(timeout=50.0)
    try:
        resp = http.post(
            f"{resolved_base}/chat/completions",
            headers={"Authorization": f"Bearer {resolved_key}", "Content-Type": "application/json"},
            json={
                "model": resolved_model,
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
                ],
            },
        )
        resp.raise_for_status()
        parsed = json.loads(_strip_code_fence(resp.json()["choices"][0]["message"]["content"]))

        valid_ids = {h.id for h in updated_hyps}
        for item in parsed.get("assessments", []):
            hid = item.get("id")
            if hid not in valid_ids:
                continue
            conf = int(item.get("confidence", 50))
            trend = item.get("trend") if item.get("trend") in ("rising", "falling", "stable") else "stable"
            rat = (item.get("rationale") or "").strip()
            if rat:
                db.update_hypothesis_assessment(hid, conf, trend, rat)

        for prop in parsed.get("proposals", []):
            ev_url = (prop.get("evidence_url") or "").strip()
            if ev_url not in allowed_urls:
                continue
            src_sig = allowed_urls[ev_url]
            t_type = prop.get("target_type") if prop.get("target_type") in ("squad", "financials", "management") else "squad"
            t_key = (prop.get("target_key") or "").strip()
            change = (prop.get("proposed_change") or "").strip()
            if t_key and change:
                db.add_baseline_proposal(
                    target_type=t_type,
                    target_key=t_key,
                    proposed_change=change,
                    evidence_url=ev_url,
                    evidence_title=src_sig.title,
                )

        return db.list_hypotheses(include_evidence=True), briefings, "llm", warnings
    except Exception as exc:
        warnings.append(f"[LLM Inference] 五维推演调用失败({exc})，已保留规则证据链推演结果。")
        return updated_hyps, briefings, "rule_engine", warnings
    finally:
        if owns_client:
            http.close()


def generate_strategic_report(
    db: IntelDatabase,
    period_label: str | None = None,
    tz_name: str = "Asia/Shanghai",
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    client: httpx.Client | None = None,
) -> StrategicReportRecord:
    """Generate a five-dimension cross-analysis strategic report & persist it in SQLite."""
    now_utc = datetime.now(timezone.utc)
    try:
        local_dt = now_utc.astimezone(ZoneInfo(tz_name))
    except Exception:
        local_dt = now_utc
    date_str = local_dt.strftime("%Y-%m-%d")
    label = period_label or f"{date_str} 阿森纳周期观察简报"

    financials = db.get_financial_baseline()
    management = db.get_management_baseline()
    fixture_snap = db.get_fixture_snapshot()
    squad = db.list_squad()
    player_metrics = db.get_player_metrics_map()
    hypotheses = db.list_hypotheses(include_evidence=True)
    signals_7d = db.list_signals(days=7, limit=60)
    dim_counts = db.count_signals_by_dimension(days=7)
    briefings = detect_coordinated_briefings(signals_7d)
    alerts = evaluate_baseline_alerts(squad, financials, fixture_snap, player_metrics=player_metrics)

    top_hyps = hypotheses[:3]
    default_exec_summary = (
        f"近 7 天共筛选出 {sum(dim_counts.values())} 条靠谱消息（媒体风向 {dim_counts['media']} / "
        f"赛程伤病 {dim_counts['performance']} / 合同高层 {dim_counts['management']} / "
        f"预算财务 {dim_counts['finance']} / 球迷讨论 {dim_counts['community']}），"
        f"有 {len(briefings)} 个名字被多家权威媒体同时提及。"
        + (
            f"目前可能性最高的一条判断是「{top_hyps[0].title}」（{top_hyps[0].confidence}%）。"
            if top_hyps
            else ""
        )
    )

    mode_used: Literal["llm", "rule_engine"] = "rule_engine"
    llm_commentary = ""
    resolved_key = (api_key if api_key is not None else os.getenv("LLM_API_KEY", "")).strip()
    if resolved_key and signals_7d:
        resolved_base = (
            base_url if base_url is not None else os.getenv("LLM_BASE_URL", DEFAULT_LLM_BASE_URL)
        ).rstrip("/")
        resolved_model = (model if model is not None else os.getenv("LLM_MODEL", DEFAULT_LLM_MODEL)).strip()
        owns_client = client is None
        http = client or httpx.Client(timeout=50.0)
        try:
            resp = http.post(
                f"{resolved_base}/chat/completions",
                headers={"Authorization": f"Bearer {resolved_key}", "Content-Type": "application/json"},
                json={
                    "model": resolved_model,
                    "temperature": 0.25,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "你是阿森纳战略情报主笔。基于输入的五维数据与账本约束，输出克制、务实、无废话的中文战略推演结论。"
                                "禁止使用破折号，禁止编造未提供的事实。返回 JSON："
                                '{"executive_summary": "3-4句核心研判总览", "cross_dimension_synthesis": "2-3段五维交叉推演正文"}'
                            ),
                        },
                        {
                            "role": "user",
                            "content": json.dumps(
                                {
                                    "alerts": alerts,
                                    "briefings": [b.model_dump() for b in briefings],
                                    "hypotheses": [
                                        {
                                            "id": h.id,
                                            "title": h.title,
                                            "confidence": h.confidence,
                                            "trend": h.trend,
                                            "rationale": h.rationale,
                                        }
                                        for h in hypotheses
                                    ],
                                    "top_signals": [
                                        {"dim": s.dimension, "tier": s.tier, "title": s.title, "source": s.source_name}
                                        for s in signals_7d[:25]
                                    ],
                                },
                                ensure_ascii=False,
                            ),
                        },
                    ],
                },
            )
            resp.raise_for_status()
            parsed = json.loads(_strip_code_fence(resp.json()["choices"][0]["message"]["content"]))
            default_exec_summary = (parsed.get("executive_summary") or default_exec_summary).strip()
            llm_commentary = (parsed.get("cross_dimension_synthesis") or "").strip()
            mode_used = "llm"
        except Exception:
            mode_used = "rule_engine"
        finally:
            if owns_client:
                http.close()

    ranked_signals = sorted(
        signals_7d,
        key=lambda s: (TIER_RANK[s.tier], -s.published_at.timestamp()),
    )

    title = f"阿森纳周期观察简报 · {date_str}"
    md_body = render_report_markdown(
        title=title,
        generated_at_str=local_dt.strftime("%Y-%m-%d %H:%M %Z"),
        mode=mode_used,
        executive_summary=default_exec_summary,
        llm_commentary=llm_commentary,
        financials=financials,
        management=management,
        fixture_snapshot=fixture_snap,
        alerts=alerts,
        briefings=briefings,
        hypotheses=hypotheses,
        signals=ranked_signals,
        dim_counts=dim_counts,
    )
    html_body = render_report_html(
        title=title,
        generated_at_str=local_dt.strftime("%Y-%m-%d %H:%M %Z"),
        mode=mode_used,
        executive_summary=default_exec_summary,
        llm_commentary=llm_commentary,
        financials=financials,
        fixture_snapshot=fixture_snap,
        alerts=alerts,
        briefings=briefings,
        hypotheses=hypotheses,
        signals=ranked_signals,
        dim_counts=dim_counts,
    )

    record = StrategicReportRecord(
        title=title,
        period_label=label,
        mode=mode_used,
        executive_summary=default_exec_summary,
        markdown_body=md_body,
        html_body=html_body,
        created_at=now_utc.isoformat(),
    )
    return db.save_report(record)
