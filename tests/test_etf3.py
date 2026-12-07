import importlib.util
from datetime import datetime
from pathlib import Path

spec = importlib.util.spec_from_file_location("etf3_collect", Path(__file__).resolve().parent.parent / "scripts" / "etf3_collect.py")
E = importlib.util.module_from_spec(spec)
spec.loader.exec_module(E)


def chart(days):
    ts = [int(datetime(2026, 12, d, 9, tzinfo=E.KST).timestamp()) for d, _ in days]
    return {"chart": {"result": [{"timestamp": ts, "indicators": {"quote": [{"close": [c for _, c in days]}]}}]}}


def test_closes_drops_unfinished_today_and_missing_values():
    days = [(1, 10000.0), (2, None), (3, 10100.0)]
    assert E.closes(chart(days), datetime(2026, 12, 3, 11, tzinfo=E.KST)) == [["2026-12-01", 10000]]
    assert E.closes(chart(days), datetime(2026, 12, 3, 16, tzinfo=E.KST))[-1] == ["2026-12-03", 10100]


def test_log_added_only_when_as_of_changes_and_prices_are_kept():
    now = datetime(2026, 12, 8, tzinfo=E.KST)
    funds = {t: ({"AAPL": 100.0}, {"AAPL": "Apple"}, 0.0, "2026-12-04") for t in E.MIX}
    first = E.build({}, funds, [["2026-12-01", 10000]], now)
    assert first["log"] == [] and first["holdings"][0][2] == 100
    again = E.build(first, funds, [], now)
    assert again["log"] == [] and again["prices"] == [["2026-12-01", 10000], ["2026-12-02", 10090]]
    newer = {t: ({"MSFT": 100.0}, {"MSFT": "Microsoft"}, 0.0, "2026-12-07") for t in E.MIX}
    third = E.build(again, newer, [], now)
    assert third["log"][0]["added"] == ["MSFT"] and third["log"][0]["removed"] == ["AAPL"]


def test_listing_day_close_is_seeded():
    funds = {t: ({"AAPL": 100.0}, {}, 0.0, "2026-12-04") for t in E.MIX}
    funds["SPY"] = ({"AAPL": 100.0}, {"AAPL": "Apple"}, 0.0, "2026-12-04")
    assert E.build({}, funds, [], datetime(2026, 12, 8, tzinfo=E.KST))["prices"] == [["2026-12-01", 10025], ["2026-12-02", 10090]]
