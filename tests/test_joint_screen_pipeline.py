from datetime import date
from moatradar.aiinvest import screen, community


def annual(year, cfo=100, capex=20):
    start, end = f"{year}-01-01", f"{year}-12-31"
    p = {"form": "10-K", "start": start, "end": end,
         "filed": f"{year+1}-02-15", "accn": str(year)}
    return {"kind": "financial", "fetched_at": "2026-11-27T00:00:00Z",
            "data": {"period_start": start, "period_end": end,
                     "cfo": cfo, "capex": capex, "revenue": 1000,
                     "operating_income": 250, "net_income": 100,
                     "equity": 100, "liabilities": 100,
                     "provenance": {"cfo": dict(p), "capex": dict(p)}}}


def pack(*items):
    return {"ticker": "TEST", "built_at": "2026-11-27T00:00:00Z", "items": list(items) + [
        {"kind": "market", "data": {"last_close": 40, "high52": 100, "low52": 10}}]}


def test_us_three_year_fcf():
    p = pack(annual(2025), annual(2024), annual(2023, -10))
    q = screen.evaluate(p)
    assert q["coverage"] == 1 and q["score"] is not None
    assert q["components"]["fcf_consistency"] == 66.7
    assert q["authorizes_order"] is False


def test_us_missing_duplicate_or_gap():
    for p in (pack(annual(2025), annual(2024)),
              pack(annual(2025), annual(2024), annual(2022)),
              pack(annual(2025), annual(2024), annual(2023), annual(2023, -1))):
        assert screen.evaluate(p)["score"] is None


def test_us_bad_provenance():
    a = annual(2023)
    a["data"]["provenance"]["capex"]["start"] = "2023-04-01"
    assert screen.evaluate(pack(annual(2025), annual(2024), a))["score"] is None
    a = annual(2023)
    a["data"]["provenance"]["cfo"]["filed"] = "2027-01-01"
    assert screen.evaluate(pack(annual(2025), annual(2024), a))["score"] is None


def test_pending_work_queue(tmp_path):
    rows = community.joint_screen(str(tmp_path), [{"account_id": "joint", "satellite": [{"ticker": "TEST"}]}])
    item = rows["items"][0]
    assert item["screening"]["status"] == "pending"
    assert set(item["screening"]["missing"]) == {"evidence", "quant", "gpt_score", "claude_score", "gpt_decision_quality", "claude_decision_quality"}
    assert item["screening"]["authorizes_order"] is False
