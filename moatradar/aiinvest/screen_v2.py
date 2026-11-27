"""Experimental sector-specific score contracts. Never changes v1 or order gates.
Metric observations are supplied by a separate point-in-time collector. Missing
classification/metric/provenance remains unknown; no imputation or rescaling.
All thresholds are hypotheses, not calibrated investment rules."""
from datetime import datetime
from math import isfinite

VERSION = "screen-shadow-v2"
# metric: (zero score threshold, full score threshold), in explicit units
LIMITS = {
    "per_peer_ratio": (1.5, .7), "owner_fcf_yield_pct": (2, 10),
    "historical_discount_pct": (-20, 30), "ev_ebitda_peer_ratio": (1.5, .7),
    "roic_spread_pp": (0, 15), "margin_percentile": (10, 90),
    "net_debt_ebitda": (5, 0), "interest_cover": (1, 12),
    "revenue_cagr_pct": (-5, 15), "per_share_fcf_cagr_pct": (-10, 20),
    "fcf_positive_fraction": (0, 1), "net_buyback_yield_pct": (-5, 5),
    "recurring_revenue_cagr_pct": (-5, 20), "net_retention_pct": (85, 120),
    "inventory_turn_peer_ratio": (.5, 1.5), "same_store_sales_cagr_pct": (-5, 10),
    "volume_cagr_pct": (-5, 10), "unit_margin_percentile": (10, 90),
    "patent_expiry_revenue_pct": (50, 0), "rd_productivity_percentile": (10, 90),
    "production_cost_percentile": (90, 10), "reserve_replacement_pct": (50, 150),
    "backlog_cagr_pct": (-10, 20), "churn_pct": (5, .5),
    "arpu_cagr_pct": (-5, 10), "nav_discount_pct": (-20, 30),
    "capital_allocation_spread_pp": (0, 15), "parent_net_debt_nav_pct": (40, 0),
    "nav_per_share_cagr_pct": (-5, 15), "concentration_pct": (90, 20),
    "allowed_return_gap_pp": (-5, 0), "ffo_debt_pct": (5, 25),
    "rate_base_cagr_pct": (0, 10), "payout_pct": (100, 60),
    "active_user_cagr_pct": (-5, 20), "capacity_growth_pct": (-5, 15),
    "roe_adjusted_pb_ratio": (1.5, .7), "combined_ratio_pct": (110, 85),
    "roe_pct": (5, 20), "capital_buffer_pp": (0, 5),
    "reserve_adverse_development_pct": (10, 0), "financial_debt_equity_pct": (100, 0),
    "premium_cagr_pct": (-5, 15), "eps_cagr_pct": (-10, 20),
    "combined_ratio_std_pp": (15, 2), "earnings_positive_fraction": (0, 1),
    "medical_loss_peer_percentile": (90, 10), "membership_cagr_pct": (-5, 10),
    "medical_loss_std_pp": (10, 1), "new_business_margin_percentile": (10, 90),
    "investment_spread_pp": (0, 3), "duration_gap_years": (5, 0),
    "persistency_pct": (70, 95), "new_business_cagr_pct": (-5, 15),
    "rote_pct": (5, 20), "nim_percentile": (10, 90), "cost_income_pct": (80, 40),
    "npl_pct": (5, .5), "lcr_pct": (100, 150), "deposit_outflow_pct": (20, 0),
    "credit_cost_std_pp": (5, .2), "fee_revenue_cagr_pct": (-5, 15),
    "trading_risk_capital_pct": (100, 0), "net_flow_pct": (-10, 10),
    "aum_cagr_pct": (-5, 15), "payment_volume_cagr_pct": (-5, 20),
    "affo_yield_pct": (2, 9), "occupancy_pct": (75, 98),
    "debt_due_2y_pct": (70, 10), "affo_per_share_cagr_pct": (-5, 12),
    "same_property_noi_cagr_pct": (-5, 10), "tenant_concentration_pct": (60, 5),
    "underlying_earnings_yield_pct": (2, 8), "underlying_eps_cagr_pct": (-5, 15),
    "sharpe": (0, 1.5), "max_drawdown_pct": (60, 10),
    "top10_weight_pct": (90, 10), "expense_pct": (1, .03),
    "tracking_gap_pct": (2, .05), "spread_bps": (100, 2),
    "structure_risk_pct": (100, 0), "dividend_yield_pct": (0, 5),
    "dividend_cagr_pct": (-5, 12), "dividend_coverage": (.7, 2),
    "benchmark_total_return_gap_pp": (-10, 5), "nav_real_cagr_pct": (-10, 5),
    "downside_capture_pct": (120, 50), "upside_capture_pct": (30, 100),
    "distribution_coverage": (.5, 1.1), "derivative_counterparty_exposure_pct": (100, 0),
    "net_yield_spread_pp": (-1, 2), "real_yield_pct": (-2, 4),
    "duration_mismatch_years": (10, 0), "stress_loss_pct": (40, 0),
    "expected_credit_loss_pct": (10, 0), "issuer_concentration_pct": (80, 5),
    "real_price_percentile": (95, 5), "supply_balance_percentile": (10, 90),
    "portfolio_correlation": (1, 0), "physical_coverage_pct": (80, 100),
    "annual_roll_yield_pct": (-15, 5), "collateral_yield_pct": (0, 5),
    "factor_exposure_percentile": (10, 90), "factor_evidence_percentile": (10, 90),
    "volatility_drag_pct": (40, 0), "financing_cost_pct": (15, 0),
    "holding_horizon_mismatch_days": (30, 0),
}
# Default stock model: price 30, quality 20, debt 20, growth 15, stability 10, allocation 5.
BASE = {"per_peer_ratio":10,"owner_fcf_yield_pct":15,"historical_discount_pct":5,
        "roic_spread_pp":10,"margin_percentile":10,"net_debt_ebitda":12,"interest_cover":8,
        "revenue_cagr_pct":7,"per_share_fcf_cagr_pct":8,"fcf_positive_fraction":10,"net_buyback_yield_pct":5}

def swap(base, **pairs):
    out = dict(base)
    for old, new in pairs.items():
        out[new] = out.pop(old)
    return out

PROFILES = {
    "software":swap(BASE,revenue_cagr_pct="recurring_revenue_cagr_pct",margin_percentile="net_retention_pct"),
    "semiconductor":swap(BASE,margin_percentile="inventory_turn_peer_ratio"),
    "retail":swap(BASE,revenue_cagr_pct="same_store_sales_cagr_pct",margin_percentile="inventory_turn_peer_ratio"),
    "consumer_staples":swap(BASE,revenue_cagr_pct="volume_cagr_pct"),
    "pharma":swap(BASE,margin_percentile="rd_productivity_percentile",fcf_positive_fraction="patent_expiry_revenue_pct"),
    "energy":swap(BASE,margin_percentile="production_cost_percentile",revenue_cagr_pct="reserve_replacement_pct"),
    "industrial":swap(BASE,revenue_cagr_pct="backlog_cagr_pct"),
    "telecom":swap(BASE,margin_percentile="churn_pct",revenue_cagr_pct="arpu_cagr_pct"),
    "holding":{"nav_discount_pct":25,"historical_discount_pct":5,"capital_allocation_spread_pp":20,"parent_net_debt_nav_pct":20,"nav_per_share_cagr_pct":15,"concentration_pct":10,"net_buyback_yield_pct":5},
    "utility":swap(BASE,margin_percentile="allowed_return_gap_pp",net_debt_ebitda="ffo_debt_pct",revenue_cagr_pct="rate_base_cagr_pct",net_buyback_yield_pct="payout_pct"),
    "auto":swap(BASE,revenue_cagr_pct="volume_cagr_pct"),
    "platform":swap(BASE,revenue_cagr_pct="active_user_cagr_pct"),
    "materials":swap(BASE,margin_percentile="production_cost_percentile",revenue_cagr_pct="capacity_growth_pct"),
    "transport":swap(BASE,margin_percentile="unit_margin_percentile",revenue_cagr_pct="volume_cagr_pct"),
    "property_casualty":{"per_peer_ratio":10,"roe_adjusted_pb_ratio":15,"historical_discount_pct":5,"combined_ratio_pct":20,"roe_pct":10,"capital_buffer_pp":10,"reserve_adverse_development_pct":5,"financial_debt_equity_pct":5,"premium_cagr_pct":5,"eps_cagr_pct":5,"combined_ratio_std_pp":5,"earnings_positive_fraction":5},
    "health_insurance":{"per_peer_ratio":10,"owner_fcf_yield_pct":15,"historical_discount_pct":5,"medical_loss_peer_percentile":15,"margin_percentile":10,"capital_buffer_pp":10,"reserve_adverse_development_pct":5,"financial_debt_equity_pct":5,"membership_cagr_pct":5,"premium_cagr_pct":5,"eps_cagr_pct":5,"medical_loss_std_pp":5,"earnings_positive_fraction":5},
    "life_insurance":{"per_peer_ratio":10,"roe_adjusted_pb_ratio":15,"historical_discount_pct":5,"new_business_margin_percentile":10,"roe_pct":10,"investment_spread_pp":5,"capital_buffer_pp":15,"duration_gap_years":10,"new_business_cagr_pct":5,"eps_cagr_pct":5,"persistency_pct":5,"earnings_positive_fraction":5},
    "bank":{"per_peer_ratio":10,"roe_adjusted_pb_ratio":15,"historical_discount_pct":5,"nim_percentile":10,"rote_pct":10,"cost_income_pct":5,"capital_buffer_pp":10,"npl_pct":10,"lcr_pct":5,"eps_cagr_pct":5,"revenue_cagr_pct":5,"credit_cost_std_pp":5,"deposit_outflow_pct":5},
    "broker":{"per_peer_ratio":10,"roe_adjusted_pb_ratio":15,"historical_discount_pct":5,"roe_pct":15,"cost_income_pct":10,"capital_buffer_pp":10,"lcr_pct":10,"trading_risk_capital_pct":5,"fee_revenue_cagr_pct":10,"earnings_positive_fraction":10},
    "asset_manager":swap(BASE,revenue_cagr_pct="aum_cagr_pct",margin_percentile="net_flow_pct"),
    "payment_network":swap(BASE,revenue_cagr_pct="payment_volume_cagr_pct"),
    "reit":{"affo_yield_pct":20,"nav_discount_pct":10,"historical_discount_pct":5,"occupancy_pct":15,"net_debt_ebitda":10,"interest_cover":10,"debt_due_2y_pct":5,"affo_per_share_cagr_pct":5,"same_property_noi_cagr_pct":5,"payout_pct":10,"tenant_concentration_pct":5},
}
EQ = {"underlying_earnings_yield_pct":20,"historical_discount_pct":10,"underlying_eps_cagr_pct":10,"sharpe":15,"max_drawdown_pct":5,"top10_weight_pct":15,"expense_pct":10,"tracking_gap_pct":5,"spread_bps":5,"structure_risk_pct":5}
BOND = {"net_yield_spread_pp":25,"real_yield_pct":10,"duration_mismatch_years":15,"stress_loss_pct":15,"expected_credit_loss_pct":15,"issuer_concentration_pct":5,"expense_pct":5,"tracking_gap_pct":5,"spread_bps":5}
PROFILES.update({
    "etf_broad":dict(EQ),
    "etf_growth":{**EQ,"underlying_eps_cagr_pct":20,"top10_weight_pct":10,"sharpe":10},
    "etf_dividend_growth":{"underlying_earnings_yield_pct":20,"dividend_yield_pct":10,"dividend_cagr_pct":15,"dividend_coverage":15,"benchmark_total_return_gap_pp":10,"max_drawdown_pct":5,"top10_weight_pct":10,"expense_pct":5,"tracking_gap_pct":5,"spread_bps":5},
    "etf_high_dividend":{"underlying_earnings_yield_pct":20,"dividend_yield_pct":15,"dividend_coverage":20,"dividend_cagr_pct":5,"benchmark_total_return_gap_pp":10,"max_drawdown_pct":5,"top10_weight_pct":10,"expense_pct":5,"tracking_gap_pct":5,"spread_bps":5},
    "etf_covered_call":{"underlying_earnings_yield_pct":10,"distribution_coverage":15,"benchmark_total_return_gap_pp":20,"nav_real_cagr_pct":15,"downside_capture_pct":10,"upside_capture_pct":10,"derivative_counterparty_exposure_pct":10,"expense_pct":5,"spread_bps":5},
    "etf_short_treasury":{**BOND,"net_yield_spread_pp":30,"duration_mismatch_years":20,"issuer_concentration_pct":0,"real_yield_pct":5},
    "etf_long_treasury":{**BOND,"duration_mismatch_years":20,"stress_loss_pct":20,"expected_credit_loss_pct":10,"issuer_concentration_pct":0},
    "etf_corporate_ig":dict(BOND),
    "etf_high_yield":{**BOND,"expected_credit_loss_pct":25,"duration_mismatch_years":10,"real_yield_pct":5},
    "etf_aggregate_bond":{**BOND,"issuer_concentration_pct":10,"net_yield_spread_pp":20},
    "etf_gold":{"real_price_percentile":20,"supply_balance_percentile":10,"portfolio_correlation":15,"max_drawdown_pct":15,"physical_coverage_pct":20,"expense_pct":10,"tracking_gap_pct":5,"spread_bps":5},
    "etf_commodity_futures":{"real_price_percentile":15,"supply_balance_percentile":15,"annual_roll_yield_pct":20,"collateral_yield_pct":10,"max_drawdown_pct":10,"structure_risk_pct":15,"expense_pct":5,"tracking_gap_pct":5,"spread_bps":5},
    "etf_sector_theme":{**EQ,"underlying_earnings_yield_pct":25,"underlying_eps_cagr_pct":15,"top10_weight_pct":15,"sharpe":10,"expense_pct":5},
    "etf_factor":{"underlying_earnings_yield_pct":20,"factor_exposure_percentile":20,"factor_evidence_percentile":15,"benchmark_total_return_gap_pp":15,"top10_weight_pct":10,"expense_pct":10,"max_drawdown_pct":5,"spread_bps":5},
    "etf_leveraged_inverse":{"holding_horizon_mismatch_days":15,"volatility_drag_pct":20,"stress_loss_pct":20,"structure_risk_pct":15,"financing_cost_pct":10,"tracking_gap_pct":10,"spread_bps":5,"expense_pct":5},
})
PROFILES = {k:{m:w for m,w in p.items() if w} for k,p in PROFILES.items()}
assert all(sum(p.values()) == 100 and set(p) <= LIMITS.keys() for p in PROFILES.values())

def stamp(x):
    try:
        t = datetime.fromisoformat(x.replace("Z","+00:00"))
        return t if t.utcoffset() is not None else None
    except (ValueError, TypeError, AttributeError):
        return None

def number(x):
    return type(x) in (int,float) and isfinite(x)

def evaluate(pack):
    """Only source-linked observations in the pack, no external model calls.
    Collector contract: pack.quant_v2 = {profile, classification_source_ids,
    metrics: {name: {value, source_ids, observed_at}}}. Observations and source
    fetch times cannot exceed pack.built_at. Thresholds use percentage points
    for _pct/_pp, fractions for _fraction, ratios otherwise. Collector must
    document derivation, normalization, peer universe and holding horizon.
    Source links alone do not prove correctness: output is experimental."""
    pack = pack or {}
    built = stamp(pack.get("built_at"))
    sources = {i.get("source_id"):stamp(i.get("fetched_at")) for i in pack.get("items", [])
               if isinstance(i,dict) and i.get("kind") in ("market","financial","filing","fund","classification") and isinstance(i.get("source_id"),str)}
    rec = pack.get("quant_v2")
    rec = rec if isinstance(rec,dict) else {}
    def valid(ids, at):
        return bool(built and at and at <= built and isinstance(ids,list) and ids and
                    all(isinstance(s,str) and sources.get(s) and sources[s] <= at for s in ids))
    profile = rec.get("profile")
    result = {"version":VERSION,"mode":"shadow","authorizes_order":False,"profile":None,
              "score":None,"coverage":0,"verified_points":0,"possible_range":[0,100],
              "components":{},"reason":"classification_missing_or_unverified"}
    if not isinstance(profile,str) or profile not in PROFILES or not valid(rec.get("classification_source_ids"),built):
        return result
    result["profile"] = profile
    metrics = rec.get("metrics")
    metrics = metrics if isinstance(metrics,dict) else {}
    earned = coverage = 0
    for name, weight in PROFILES[profile].items():
        obs = metrics.get(name)
        obs = obs if isinstance(obs,dict) else {}
        value = obs.get("value")
        lo, hi = LIMITS[name]
        pts = None
        if number(value) and valid(obs.get("source_ids"),stamp(obs.get("observed_at"))) and isinstance(obs.get("method"),str) and len(obs["method"].strip()) >= 10:
            # Invalid negative multiples, fractions or absolute risks are not rewarded.
            signed = name.endswith("_cagr_pct") or name in {"owner_fcf_yield_pct","historical_discount_pct","roic_spread_pp","net_debt_ebitda","net_buyback_yield_pct","nav_discount_pct","capital_allocation_spread_pp","allowed_return_gap_pp","investment_spread_pp","net_flow_pct","underlying_earnings_yield_pct","benchmark_total_return_gap_pp","nav_real_cagr_pct","net_yield_spread_pp","real_yield_pct","annual_roll_yield_pct","collateral_yield_pct","portfolio_correlation","roe_pct","rote_pct","ffo_debt_pct","interest_cover","capital_buffer_pp","reserve_adverse_development_pct","deposit_outflow_pct","same_store_sales_cagr_pct","same_property_noi_cagr_pct"}
            invalid = (value < 0 and not signed) or (name.endswith("_fraction") and value>1) or (name.endswith("_percentile") and value>100) or (name in {"per_peer_ratio","ev_ebitda_peer_ratio","roe_adjusted_pb_ratio"} and value<=0)
            if not invalid:
                pts = weight * max(0,min(1,(value-lo)/(hi-lo)))
                earned += pts
                coverage += weight
        result["components"][name] = {"weight":weight,"value":value if pts is not None else None,"points":round(pts,3) if pts is not None else None,"zero_at":lo,"full_at":hi}
    result.update(coverage=coverage/100,verified_points=round(earned,3),possible_range=[round(earned,3),round(earned+100-coverage,3)],
                  score=round(earned,1) if coverage==100 else None,reason=None if coverage==100 else "metrics_missing_or_unverified")
    return result
