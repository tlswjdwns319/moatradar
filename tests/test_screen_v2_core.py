from copy import deepcopy

from moatradar.aiinvest.screen_v2_core import evaluate


def equity(code=7372):
    ticker = "FUTURE"
    built = "2026-11-28T00:00:00Z"

    def item(kind, key, data, url=None, published_at=None):
        return dict(kind=kind, source_id=key, ticker=ticker, data=data, url=url,
                    published_at=published_at, fetched_at=built)

    url = "https://www.sec.gov/Archives/edgar/data/1234/000000123426000001/"
    rows = [item("financial", "sic", {"sec_sic": code}, "https://data.sec.gov/submissions/CIK0000001234.json"),
            item("market", "quote", dict(last_date="2026-11-27", last_close=50, currency="USD",
                                         type="EQUITY", partial_bar_dropped=False)),
            item("financial", "shares", dict(shares_as_of="2026-10-31", shares_outstanding=100,
                                             shares_provenance=dict(end="2026-10-31", form="10-Q",
                                                                    accn="1", filed="2026-11-10")), url)]
    for year, rev in [(2023, 1500), (2024, 1600), (2025, 2000)]:
        start, end = f"{year}-01-01", f"{year}-12-31"
        evidence = dict(start=start, end=end, filed="2026-02-03", form="10-K", accn="0000001234-26-000001")
        values = dict(revenue=rev, operating_income=300, cfo=350, capex=100)
        rows.append(item("financial", str(year), dict(**values, period_start=start, period_end=end,
                                                    provenance=dict.fromkeys(values, evidence)), url, "2026-02-03"))
    return dict(built_at=built, ticker=ticker, items=rows)


def test_complete_new_equities_use_sector_specific_thresholds():
    software, industrial = evaluate(equity()), evaluate(equity(7371))
    assert software["profile"] == "software"
    assert industrial["profile"] == "it_services"
    assert software["score"] != industrial["score"]
    assert software["coverage"] == industrial["coverage"] == 1
    assert software["authorizes_order"] is industrial["authorizes_order"] is False


def test_missing_shares_and_future_evidence_do_not_generate_final_scores():
    pack = equity()
    missing = deepcopy(pack)
    missing["items"].pop(2)
    result = evaluate(missing)
    assert result["score"] is None and result["coverage"] == 0.65
    pack["items"][-1]["published_at"] = "2026-11-28"
    assert evaluate(pack)["score"] is None


def test_banks_and_non_equity_do_not_inherit_operating_equity_scores():
    assert evaluate(equity(6021))["score"] is None
    pack = equity()
    pack["items"][1]["data"]["type"] = "ETF"
    assert evaluate(pack)["score"] is None
