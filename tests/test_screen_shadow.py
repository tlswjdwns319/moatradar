import json
from moatradar.aiinvest import screen


def us_pack(**kw):
    d = {"revenue": 1000, "operating_income": 200, "cfo": 180, "capex": 20, "net_income": 150, "equity": 500, "liabilities": 500, "period_end": "2025-12-31"}
    d.update(kw)
    return {"ticker": "T", "items": [{"kind": "financial", "data": d}, {"kind": "market", "data": {"last_close": 70, "high52": 100, "low52": 50}}]}


def test_never_authorizes_and_scores():
    r = screen.evaluate(us_pack())
    assert r["authorizes_order"] is False and r["mode"] == "shadow"
    assert r["score"] is None and r["coverage"] == 0.85         # 미국 팩은 연도 하나라 fcf_consistency가 unknown, 채우지 않는다
    assert r["possible_range"][0] <= r["possible_range"][1] <= 100 and r["components"]["fcf_consistency"] == "unknown"


def test_missing_data_is_unknown_and_low_coverage_gives_none():
    r = screen.evaluate({"ticker": "T", "items": []})
    assert r["score"] is None and r["coverage"] == 0
    r = screen.evaluate(us_pack(revenue=None))
    assert r["components"]["op_margin"] == "unknown"


def test_mixed_periods_rejected():
    r = screen.evaluate(us_pack(mixed_periods=True))
    assert r["components"]["op_margin"] == "unknown"


def test_kr_three_year_consistency():
    ys = {str(y): {"rev": 1000, "op": 150, "cfo": c, "capex": 50, "equity": 800, "debt": 300, "cash": 200} for y, c in ((2023, -100), (2024, 300), (2025, 400))}
    pack = {"ticker": "K", "items": [{"kind": "financial", "data": {"years": ys}}, {"kind": "market", "data": {"last_close": 70, "high52": 100, "low52": 50}}]}
    r = screen.evaluate(pack)
    assert abs(r["components"]["fcf_consistency"] - 66.7) < 0.1 and r["score"] is not None


def test_combined_reference_only():
    assert screen.combined(None, "B0", "B0")["score"] is None
    c = screen.combined(70.0, "B0", "B0")
    assert c["score"] == 74.8 and c["authorizes_order"] is False and c["reference_only"] is True


def test_real_packs_run():
    import glob
    for f in glob.glob("data/ai/evidence/2026-11-27/*.json")[:40]:
        r = screen.evaluate(json.load(open(f)))
        assert r["authorizes_order"] is False


def test_unknown_never_renormalized_to_full_score():
    pack = {"ticker": "T", "items": [{"kind": "financial", "data": {"period_end": "2026-10-02", "revenue": 100, "operating_income": 25, "cfo": 120, "capex": 0, "net_income": 100}},
                                     {"kind": "market", "data": {"last_close": 65, "high52": 100, "low52": 50}}]}
    r = screen.evaluate(pack)
    assert r["score"] is None and r["coverage"] == 0.65
    assert screen.combined(r["score"], "B0", "B0")["score"] is None


def test_nan_inf_bool_are_unknown_not_full_marks():
    for bad in (float("nan"), float("inf"), True, "x", 0):
        r = screen.evaluate(us_pack(operating_income=bad, revenue=1000 if bad != 0 else 0))
        assert r["components"]["op_margin"] == "unknown", bad
        assert r["score"] is None


def test_v1_prices_cash_flow_separately_and_keeps_v1_for_missing_provenance():
    ticker, when = "TEST.KQ", "2026-11-28"
    receipt = "20260319001417"
    url = f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={receipt}"
    annual = {"rcept_nos": [receipt], "period_end": "2025-12-31", "fs_div": "CFS", "reprt_code": "11011",
              "years": {str(y): {"rev": 1000, "op": 150, "cfo": 300, "capex": 50, "equity": 800, "debt": 300, "cash": 200}
                        for y in (2023, 2024, 2025)}}
    report = {"kind": "financial", "data": annual, "url": url, "published_at": "2026-03-19"}
    shares = {"kind": "financial", "url": url, "data": {"shares_outstanding": 100, "shares_as_of": "2025-12-31",
              "rcept_nos": [receipt], "reprt_code": "11011"}}
    industry = {"kind": "financial", "url": "https://opendart.fss.or.kr/guide/main.do", "data": {"induty_code": "213"}}
    market = {"kind": "market", "data": {"type": "EQUITY", "currency": "KRW", "last_date": "2026-11-27",
                                       "last_close": 65, "high52": 100, "low52": 50}}
    pack = {"ticker": ticker, "built_at": when, "items": [report, shares, industry, market]}
    for item in pack["items"]:
        item.update(ticker=ticker, fetched_at=when)

    result = screen.evaluate(pack)
    assert result["valuation"]["fcf_yield_pct"] == 3.85
    assert result["components"]["price_position"] == 100
    assert result["components"]["fcf_valuation"] == 18.5
    assert result["weights"]["fcf_valuation"] == 30
    assert sum(result["weights"].values()) == 100
    market["data"]["last_close"] *= 1.2
    dearer = screen.evaluate(pack)
    assert dearer["components"]["fcf_valuation"] < result["components"]["fcf_valuation"]
    assert dearer["score"] < result["score"]
    market["data"]["last_close"] = 65
    assert result["authorizes_order"] is False

    report["published_at"] = "2026-11-28"
    fallback = screen.evaluate(pack)
    assert fallback["valuation"] is None
    assert fallback["components"]["price_position"] == 100
    assert fallback["coverage"] == result["coverage"] == 1
    assert all(v == fallback["components"][k] for k, v in result["components"].items() if k != "fcf_valuation")


    industry["data"]["induty_code"] = "641"
    bank = screen.evaluate(pack)
    assert bank["model"] == "industry_model_required"
    assert bank["score"] is None
    assert bank["components"]["leverage"] == "unknown"
