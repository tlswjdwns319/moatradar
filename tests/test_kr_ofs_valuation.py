"""별도재무만 있는 한국 종목도 FCF 가격 평가를 받아야 한다. 연결재무가 '없음(013)'으로 확인된 경우에만."""
from moatradar.aiinvest import dart, evidence, screen


def _pack(**annual_extra):
    ticker, when, receipt = "TEST.KQ", "2026-11-28", "20260319001417"
    url = f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={receipt}"
    annual = {"rcept_nos": [receipt], "period_end": "2025-12-31", "reprt_code": "11011", "fs_div": "OFS",
              "years": {str(y): {"rev": 1000, "op": 150, "cfo": 300, "capex": 50, "equity": 800, "debt": 300, "cash": 200}
                        for y in (2023, 2024, 2025)}, **annual_extra}
    items = [
        {"kind": "financial", "data": annual, "url": url, "published_at": "2026-03-19"},
        {"kind": "financial", "url": url, "data": {"shares_outstanding": 100, "shares_as_of": "2025-12-31",
                                                    "rcept_nos": [receipt], "reprt_code": "11011"}},
        {"kind": "financial", "url": "https://opendart.fss.or.kr/guide/main.do", "data": {"induty_code": "213"}},
        {"kind": "market", "data": {"type": "EQUITY", "currency": "KRW", "last_date": "2026-11-27",
                                    "last_close": 65, "high52": 100, "low52": 50}},
    ]
    for item in items:
        item.update(ticker=ticker, fetched_at=when)
    return {"ticker": ticker, "built_at": when, "items": items}


def test_ofs_is_priced_only_when_consolidated_statements_do_not_exist():
    priced = screen.evaluate(_pack(cfs_status="013"))
    assert priced["model"] == "v1_fcf_valuation"
    assert priced["valuation"]["fcf_yield_pct"] == 3.85
    for extra in ({}, {"cfs_status": "020"}, {"cfs_status": "000"}):
        assert screen.evaluate(_pack(**extra))["valuation"] is None, extra


def test_collector_records_why_it_fell_back_to_separate_statements(monkeypatch):
    rows = [{"rcept_no": "20260319001417"}]
    monkeypatch.setattr(dart, "financials",
                        lambda code, year, div="CFS", reprt="11011": ("013", "", []) if div == "CFS" else ("000", "", rows))
    monkeypatch.setattr(dart, "shares", lambda code, year: ("000", []))
    got = dart.annual_facts("00000000", 2026)
    assert got["fs_div"] == "OFS" and got["cfs_status"] == "013"
    monkeypatch.setattr("moatradar.aiinvest.krfin.extract", lambda r, y: {y: {"rev": 1}})
    item = evidence.parse_dart_facts(got, "TEST.KQ", "2026-11-28T00:00:00+00:00")[0]
    assert item["data"]["cfs_status"] == "013"
