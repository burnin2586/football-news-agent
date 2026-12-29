from __future__ import annotations

from datetime import date
from typing import Literal

from src.models import (
    FinancialBaseline,
    HypothesisRecord,
    SCRSimulationRequest,
    SCRSimulationResult,
    SquadPlayer,
)


def simulate_scr_scenario(
    financials: FinancialBaseline,
    squad: list[SquadPlayer],
    req: SCRSimulationRequest,
    ref_date: date | None = None,
) -> SCRSimulationResult:
    """Deterministic UEFA 70% Squad Cost Ratio (SCR) & PSR impact simulator.

    Rules modeled:
    - Premier League & UEFA max amortization period is capped at 5 years.
    - Agent fees (~8% default) are amortized alongside transfer fee over the capped contract term.
    - Outgoing Hale End academy graduates have £0 book value (100% pure profit on sale).
    - Outgoing purchased players realize PSR/SCR profit = sale_fee - remaining_book_value.
    - Under UEFA SCR, positive net transfer profit expands relevant revenue denominator (capped conservatively
      here as 1-year recognition for clear scenario sensitivity).
    """
    amort_years = max(1, min(req.incoming_contract_years, 5))
    agent_fee_m = req.incoming_fee_gbp_m * (req.incoming_agent_fee_pct / 100.0)
    incoming_annual_amort_m = (req.incoming_fee_gbp_m + agent_fee_m) / amort_years
    incoming_annual_wage_m = (req.incoming_weekly_wage_gbp * 52.0) / 1_000_000.0
    renewal_annual_wage_m = (req.renewal_wage_raise_gbp_wk * 52.0) / 1_000_000.0

    outgoing_wage_saved_m = 0.0
    outgoing_amort_saved_m = 0.0
    outgoing_book_value_m = 0.0
    psr_profit_on_sale_m = 0.0

    selected_player: SquadPlayer | None = None
    if req.outgoing_player_name.strip():
        target = req.outgoing_player_name.strip().lower()
        selected_player = next((p for p in squad if p.name.lower() == target), None)

    if selected_player is not None:
        outgoing_wage_saved_m = (selected_player.est_weekly_wage_gbp * 52.0) / 1_000_000.0
        outgoing_book_value_m = 0.0 if selected_player.is_academy_pure_profit else selected_player.est_book_value_gbp_m
        years_left = max(1.0, selected_player.months_remaining(ref_date) / 12.0)
        outgoing_amort_saved_m = outgoing_book_value_m / years_left
        psr_profit_on_sale_m = req.outgoing_sale_fee_gbp_m - outgoing_book_value_m
    elif req.outgoing_sale_fee_gbp_m > 0:
        psr_profit_on_sale_m = req.outgoing_sale_fee_gbp_m

    # Anchor baseline squad cost directly to financials.uefa_scr_est_pct * revenue for consistency
    base_revenue_m = max(1.0, financials.est_annual_revenue_gbp_m)
    base_squad_cost_m = base_revenue_m * (financials.uefa_scr_est_pct / 100.0)

    net_squad_cost_delta_m = (
        incoming_annual_amort_m
        + incoming_annual_wage_m
        + renewal_annual_wage_m
        - outgoing_wage_saved_m
        - outgoing_amort_saved_m
    )

    projected_squad_cost_m = max(0.0, base_squad_cost_m + net_squad_cost_delta_m)
    # Positive player-trading profit boosts UEFA SCR denominator; loss reduces headroom
    projected_denominator_m = max(1.0, base_revenue_m + req.revenue_delta_gbp_m + psr_profit_on_sale_m)

    projected_scr_pct = round((projected_squad_cost_m / projected_denominator_m) * 100.0, 2)
    headroom_after_pct = round(financials.uefa_scr_limit_pct - projected_scr_pct, 2)

    verdict: Literal["feasible", "tight", "breach"]
    if projected_scr_pct <= financials.uefa_scr_limit_pct - 1.5:
        verdict = "feasible"
        exp_zh = (
            f"预算安全：模拟后花钱比例为 {projected_scr_pct}%（低于 {financials.uefa_scr_limit_pct}% 红线，"
            f"还留有 {headroom_after_pct}% 安全空间），每年阵容总成本净变化 {net_squad_cost_delta_m:+.1f}m 英镑。"
        )
        exp_en = (
            f"Safe margin: Projected spending is {projected_scr_pct}% (within {financials.uefa_scr_limit_pct}% cap, "
            f"{headroom_after_pct}% headroom left). Net annual squad cost change: £{net_squad_cost_delta_m:+.1f}m."
        )
    elif projected_scr_pct <= financials.uefa_scr_limit_pct:
        verdict = "tight"
        exp_zh = (
            f"贴近红线：模拟后升至 {projected_scr_pct}%，只剩 {headroom_after_pct}% 缓冲空间，"
            "落地最好配合卖人腾薪、分期付款或增加欧冠与商业收入。"
        )
        exp_en = (
            f"Near cap: Projected spending reaches {projected_scr_pct}% ({headroom_after_pct}% left). "
            "Requires outgoing sales or extra commercial/UCL income to stay comfortable."
        )
    else:
        verdict = "breach"
        exp_zh = (
            f"超出 70% 红线：模拟后达到 {projected_scr_pct}%，超过欧足联 {financials.uefa_scr_limit_pct}% 上限 "
            f"{abs(headroom_after_pct)}%；必须先卖掉高薪轮换或自家青训球员腾出预算。"
        )
        exp_en = (
            f"Over 70% cap: Projected spending hits {projected_scr_pct}% "
            f"({abs(headroom_after_pct)}% above the {financials.uefa_scr_limit_pct}% limit). "
            "Requires outgoing sales before completing this deal."
        )

    return SCRSimulationResult(
        current_scr_pct=round(financials.uefa_scr_est_pct, 2),
        projected_scr_pct=projected_scr_pct,
        scr_limit_pct=financials.uefa_scr_limit_pct,
        headroom_after_pct=headroom_after_pct,
        incoming_annual_amort_m=round(incoming_annual_amort_m, 2),
        incoming_annual_wage_m=round(incoming_annual_wage_m, 2),
        renewal_annual_wage_m=round(renewal_annual_wage_m, 2),
        outgoing_wage_saved_m=round(outgoing_wage_saved_m, 2),
        outgoing_amort_saved_m=round(outgoing_amort_saved_m, 2),
        outgoing_book_value_m=round(outgoing_book_value_m, 2),
        psr_profit_on_sale_m=round(psr_profit_on_sale_m, 2),
        net_squad_cost_delta_m=round(net_squad_cost_delta_m, 2),
        verdict=verdict,
        explanation_zh=exp_zh,
        explanation_en=exp_en,
    )


def score_hypothesis_financial_feasibility(
    hyp: HypothesisRecord,
    financials: FinancialBaseline | None,
    squad: list[SquadPlayer],
) -> tuple[Literal["feasible", "tight", "breach", "neutral"], int]:
    """Deterministically evaluate financial feasibility for a hypothesis and return (tag, confidence_adj)."""
    if financials is None:
        return "neutral", 0

    cat = hyp.category
    if "财务" in cat or "清洗" in cat or "卖人" in cat:
        # Pick an expiring rotation/exit candidate from current squad instead of hardcoding departed players
        candidate = next(
            (p.name for p in squad if p.role == "exit_candidate"),
            next((p.name for p in squad if p.months_remaining() <= 24), ""),
        )
        sim = simulate_scr_scenario(
            financials,
            squad,
            SCRSimulationRequest(outgoing_player_name=candidate, outgoing_sale_fee_gbp_m=22.0),
        )
        return sim.verdict, (3 if sim.verdict == "feasible" else 0)

    if "引援" in cat:
        # Opportunistic loan / £35m installment winger vs £70m marquee buy
        if "租借" in hyp.title or "机会型" in hyp.title or "分期" in hyp.title:
            sim = simulate_scr_scenario(
                financials,
                squad,
                SCRSimulationRequest(
                    incoming_fee_gbp_m=25.0,
                    incoming_contract_years=5,
                    incoming_weekly_wage_gbp=110000,
                ),
            )
            return sim.verdict, (2 if sim.verdict in ("feasible", "tight") else -4)
        sim = simulate_scr_scenario(
            financials,
            squad,
            SCRSimulationRequest(
                incoming_fee_gbp_m=65.0,
                incoming_contract_years=5,
                incoming_weekly_wage_gbp=200000,
            ),
        )
        return sim.verdict, (-5 if sim.verdict == "breach" else 0)

    if "续约" in cat:
        # Renewing two pillars (+£150k/wk combined raise)
        sim = simulate_scr_scenario(
            financials,
            squad,
            SCRSimulationRequest(renewal_wage_raise_gbp_wk=150000),
        )
        return sim.verdict, (1 if sim.verdict in ("feasible", "tight") else -3)

    if "战术" in cat or "负荷" in cat or "体能" in cat or "轮换" in cat:
        # Internal rotation / recall has £0 incremental transfer amortization -> maximally feasible
        return "feasible", 2

    return "neutral", 0
