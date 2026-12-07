"""장 마감 뒤 재수집한 팩에는 시세가 두 개 남는다. 정량 점수는 주문 기준가(observed_prices)와 같은 최신 수집분을 써야 한다."""
from moatradar.aiinvest import screen


def _quote(close, day, fetched):
    return {"kind": "market", "ticker": "AAA", "fetched_at": fetched,
            "data": {"last_close": close, "high52": 200.0, "low52": 100.0, "last_date": day}}


def test_uses_latest_fetched_quote_regardless_of_order():
    old = _quote(130.0, "2026-12-04", "2026-12-07T01:00:00+00:00")
    new = _quote(200.0, "2026-12-07", "2026-12-07T07:00:00+00:00")
    expected = screen.evaluate({"ticker": "AAA", "items": [new]})["components"]["price_position"]
    for items in ([old, new], [new, old]):
        got = screen.evaluate({"ticker": "AAA", "items": items})["components"]["price_position"]
        assert got == expected


def test_incomplete_latest_quote_is_unknown_not_older_value():
    old = _quote(130.0, "2026-12-04", "2026-12-07T01:00:00+00:00")
    new = _quote(None, "2026-12-07", "2026-12-07T07:00:00+00:00")
    got = screen.evaluate({"ticker": "AAA", "items": [old, new]})["components"]["price_position"]
    assert got == "unknown"
