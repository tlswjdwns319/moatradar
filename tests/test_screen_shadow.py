import json
from moatradar.aiinvest import screen


def us_pack(**kw):
    d = {"revenue": 1000, "operating_income": 200, "cfo": 180, "capex": 20, "net_income": 150, "equity": 500, "liabilities": 500, "period_end": "2025-12-31"}
    d.update(kw)
    return {"ticker": "T", "items": [{"kind": "financial", "data": d}, {"kind": "market", "data": {"last_close": 70, "high52": 100, "low52": 50}}]}


def test_never_authorizes_and_scores():
    r = screen.evaluate(us_pack())
    assert r["authorizes_order"] is False and r["mode"] == "shadow"
    assert r["score"] is not None and 0 <= r["score"] <= 100
    assert r["components"]["fcf_consistency"] == "unknown"      # 미국 팩은 연도 하나라 결측을 채우지 않는다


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
    assert abs(r["components"]["fcf_consistency"] - 66.7) < 0.1


def test_combined_reference_only():
    assert screen.combined(None, "B0", "B0")["score"] is None
    c = screen.combined(70.0, "B0", "B0")
    assert c["score"] == 74.8 and c["authorizes_order"] is False and c["reference_only"] is True


def test_real_packs_run():
    import glob
    for f in glob.glob("data/ai/evidence/2026-11-27/*.json")[:40]:
        r = screen.evaluate(json.load(open(f)))
        assert r["authorizes_order"] is False
