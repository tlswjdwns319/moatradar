"""새 10-K 직후에는 주식수(10-K)와 최근 누계(옛 10-Q)의 접수번호가 다르다. 그래도 주식수 출처 링크는 남아야 한다."""
from moatradar.aiinvest import evidence


def _facts(shares_accn):
    q = {"val": 10, "start": "2025-10-01", "end": "2026-06-30", "form": "10-Q", "fp": "Q3", "fy": 2026,
         "filed": "2026-08-01", "accn": "0000000001-26-000002"}
    return {"cik": 1, "facts": {
        "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
            {"val": 1000, "end": "2026-11-02", "form": "10-K", "filed": "2026-11-04", "accn": shares_accn}]}}},
        "us-gaap": {"NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": [q]}}}}}


def test_shares_filing_url_survives_when_ytd_comes_from_older_10q():
    item, = evidence.parse_sec_extra(_facts("0000000001-26-000003"), "TEST", "2026-12-08T00:00:00+00:00")
    assert item["url"] == "https://www.sec.gov/Archives/edgar/data/1/000000000126000003/"
    assert item["data"]["ytd"]["cfo"]["val"] == 10
    assert item["data"]["provenance"]["cfo"]["accn"] == "0000000001-26-000002"
