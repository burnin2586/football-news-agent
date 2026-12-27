from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from src.models import (
    DIMENSION_LABELS_ZH,
    BriefingCluster,
    FinancialBaseline,
    FixtureLoadSnapshot,
    HypothesisRecord,
    ManagementBaseline,
    StoredSignal,
)

TEMPLATES_DIR = Path(__file__).resolve().parent.parent.parent / "templates"


def render_report_html(
    title: str,
    generated_at_str: str,
    mode: str,
    executive_summary: str,
    llm_commentary: str,
    financials: FinancialBaseline | None,
    fixture_snapshot: FixtureLoadSnapshot | None,
    alerts: dict,
    briefings: list[BriefingCluster],
    hypotheses: list[HypothesisRecord],
    signals: list[StoredSignal],
    dim_counts: dict[str, int],
) -> str:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    template = env.get_template("digest.html.j2")
    return template.render(
        title=title,
        generated_at_str=generated_at_str,
        mode=mode,
        executive_summary=executive_summary,
        llm_commentary=llm_commentary,
        financials=financials,
        fixture_snapshot=fixture_snapshot,
        alerts=alerts,
        briefings=briefings,
        hypotheses=hypotheses,
        signals=signals,
        dim_counts=dim_counts,
        dim_labels=DIMENSION_LABELS_ZH,
    )


def render_report_markdown(
    title: str,
    generated_at_str: str,
    mode: str,
    executive_summary: str,
    llm_commentary: str,
    financials: FinancialBaseline | None,
    management: ManagementBaseline | None,
    fixture_snapshot: FixtureLoadSnapshot | None,
    alerts: dict,
    briefings: list[BriefingCluster],
    hypotheses: list[HypothesisRecord],
    signals: list[StoredSignal],
    dim_counts: dict[str, int],
) -> str:
    lines: list[str] = [
        f"# {title}",
        "",
        f"> 生成时间：{generated_at_str} | 推演引擎：{'LLM 五维交叉推演' if mode == 'llm' else '规则与证据链引擎'}",
        "",
        "## 核心研判总览",
        "",
        executive_summary,
        "",
    ]
    if llm_commentary:
        lines.extend([llm_commentary, ""])

    lines.append("## 一、五维基准约束与态势快照")
    lines.append("")
    if financials:
        lines.append(
            f"- **金融与 SCR 红线**：欧足联阵容成本率估算 `{financials.uefa_scr_est_pct}%` / 上限 `{financials.uefa_scr_limit_pct}%`（余量 `{alerts.get('scr_headroom_pct')}%`）；"
            f"估算营收 `£{financials.est_annual_revenue_gbp_m}m`，年度薪资 `£{financials.est_annual_wage_bill_gbp_m}m`，年度摊销 `£{financials.est_annual_amortization_gbp_m}m`。"
        )
    core_names = ", ".join(p["name"] for p in alerts.get("urgent_core_renewals", [])) or "无"
    exit_names = ", ".join(p["name"] for p in alerts.get("monetization_candidates", [])) or "无"
    lines.append(f"- **24 个月合同决策门**：核心待锁长约 `{core_names}`；潜在变现/腾薪评估 `{exit_names}`。")
    if management:
        lines.append(f"- **管理层治理逻辑**：{management.governance_note}")
    if fixture_snapshot:
        lines.append(f"- **战绩与赛程负荷**：{fixture_snapshot.summary_zh}")
    lines.append(
        f"- **近 7 日五维有效信号**：金融 `{dim_counts.get('finance', 0)}` | 管理合同 `{dim_counts.get('management', 0)}` | "
        f"战绩负荷 `{dim_counts.get('performance', 0)}` | 舆论放风 `{dim_counts.get('media', 0)}` | 社区情绪 `{dim_counts.get('community', 0)}`"
    )
    lines.append("")

    if briefings:
        lines.append("## 二、多记者协同放风监测（Briefing Radar）")
        lines.append("")
        for b in briefings:
            lines.append(
                f"- **{b.topic}**（最高 `{b.highest_tier}`，独立信源：{', '.join(b.distinct_sources)}）：{b.interpretation}"
            )
        lines.append("")

    lines.append("## 三、阿森纳未来动作推演看板")
    lines.append("")
    for h in hypotheses:
        trend_zh = "升温 ↑" if h.trend == "rising" else ("降温 ↓" if h.trend == "falling" else "平稳 →")
        lines.append(f"### [{h.confidence}% | {trend_zh}] {h.title}")
        lines.append(f"- **类别与窗口**：{h.category} · {h.action_window}")
        lines.append(f"- **推演依据**：{h.rationale or h.management_prior}")
        lines.append(f"- **财务约束**：{h.financial_constraint}")
        lines.append(f"- **证伪条件**：{h.falsification_criteria}")
        if h.evidence:
            lines.append("- **近期关键证据**：")
            for ev in h.evidence[:4]:
                dir_zh = "支持" if ev.direction == "supports" else "削弱"
                lines.append(f"  - [{dir_zh} · {ev.signal_tier}] [{ev.signal_title}]({ev.signal_url}) ({ev.signal_source})")
        lines.append("")

    lines.append("## 四、近 7 日高权重情报摘录")
    lines.append("")
    for s in signals[:15]:
        lines.append(f"- **[{DIMENSION_LABELS_ZH[s.dimension]} · {s.tier}]** [{s.title}]({s.url}) ({s.source_name})")
    lines.append("")

    return "\n".join(lines)
