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
        f"> 生成时间：{generated_at_str} | 生成方式：{'AI 交叉分析' if mode == 'llm' else '规则引擎生成'}",
        "",
        "## 一句话结论",
        "",
        executive_summary,
        "",
    ]
    if llm_commentary:
        lines.extend([llm_commentary, ""])

    lines.append("## 一、核心数字速览")
    lines.append("")
    if financials:
        lines.append(
            f"- **欧足联 70% 花钱上限**：当前估算已用 `{financials.uefa_scr_est_pct}%` / 上限 `{financials.uefa_scr_limit_pct}%`（还剩 `{alerts.get('scr_headroom_pct')}%` 空间）；"
            f"估算年收入 `£{financials.est_annual_revenue_gbp_m}m`，年薪 `£{financials.est_annual_wage_bill_gbp_m}m`，转会年摊销 `£{financials.est_annual_amortization_gbp_m}m`。"
        )
    core_names = ", ".join(p["name"] for p in alerts.get("urgent_core_renewals", [])) or "无"
    exit_names = ", ".join(p["name"] for p in alerts.get("monetization_candidates", [])) or "无"
    lines.append(f"- **两年内到期合同**：核心待续约 `{core_names}`；待评估去留 `{exit_names}`。")
    if management:
        lines.append(f"- **高层分工**：{management.governance_note}")
    if fixture_snapshot:
        lines.append(f"- **赛程与伤病**：{fixture_snapshot.summary_zh}")
    lines.append(
        f"- **近 7 天靠谱消息分布**：预算财务 `{dim_counts.get('finance', 0)}` | 合同高层 `{dim_counts.get('management', 0)}` | "
        f"赛程伤病 `{dim_counts.get('performance', 0)}` | 媒体风向 `{dim_counts.get('media', 0)}` | 球迷讨论 `{dim_counts.get('community', 0)}`"
    )
    lines.append("")

    if briefings:
        lines.append("## 二、多家媒体同步聚焦")
        lines.append("")
        for b in briefings:
            lines.append(
                f"- **{b.topic}**（最高 `{b.highest_tier}`，来源：{', '.join(b.distinct_sources)}）：{b.interpretation}"
            )
        lines.append("")

    lines.append("## 三、近期动向预测")
    lines.append("")
    for h in hypotheses:
        trend_zh = "升温 ↑" if h.trend == "rising" else ("降温 ↓" if h.trend == "falling" else "平稳 →")
        lines.append(f"### [{h.confidence}% | {trend_zh}] {h.title}")
        lines.append(f"- **分类与时间**：{h.category} · {h.action_window}")
        lines.append(f"- **判断理由**：{h.rationale or h.management_prior}")
        lines.append(f"- **预算与阵容影响**：{h.financial_constraint}")
        lines.append(f"- **什么情况算猜错**：{h.falsification_criteria}")
        if h.evidence:
            lines.append("- **相关新闻依据**：")
            for ev in h.evidence[:4]:
                dir_zh = "支持" if ev.direction == "supports" else "反对"
                lines.append(f"  - [{dir_zh} · {ev.signal_tier}] [{ev.signal_title}]({ev.signal_url}) ({ev.signal_source})")
        lines.append("")

    lines.append("## 四、近 7 天重点原文出处")
    lines.append("")
    for s in signals[:15]:
        lines.append(f"- **[{DIMENSION_LABELS_ZH[s.dimension]} · {s.tier}]** [{s.title}]({s.url}) ({s.source_name})")
    lines.append("")

    return "\n".join(lines)
