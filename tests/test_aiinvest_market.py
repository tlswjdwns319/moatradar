import json
import urllib.error
from datetime import date

from moatradar.aiinvest import market as M


def payload(n=200, vol=1000, last_ts=1795000000, cur="USD"):
    ts = [last_ts - 86400 * (n - 1 - i) for i in range(n)]
    c = [100.0 + i for i in range(n)]
    return {"chart": {"result": [{"meta": {"currency": cur, "instrumentType": "EQUITY"}, "timestamp": ts,
            "indicators": {"quote": [{"open": c, "high": c, "low": c, "close": c, "volume": [vol] * n}], "adjclose": [{"adjclose": c}]}}]}}


class Resp:
    def __init__(self, b):
        self.b = b

    def read(self):
        return self.b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_parse_summary_fields():
    s = M.parse_summary(payload())
    assert s["bars"] == 200 and s["currency"] == "USD" and s["high52"] == 299.0 and s["low52"] == 100.0
    assert s["avg_dollar_vol20"] > 0 and s["zero_vol20"] == 0 and s["ret_12m"] > 0


def test_parse_summary_failures():
    for bad, why in (({"chart": {"result": None, "error": {"code": "Not Found"}}}, "no_result"), (payload(n=0), "empty")):
        try:
            M.parse_summary(bad)
            assert False
        except ValueError as e:
            assert str(e).startswith(why)


def test_collect_retries_network_but_not_404_and_reports_quality():
    calls = {"GOOD": 0, "FLAKY": 0, "GONE": 0}

    def opener(req, timeout=0):
        sym = req.full_url.split("/chart/")[1].split("?")[0]
        calls[sym] += 1
        if sym == "GONE":
            raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)
        if sym == "FLAKY" and calls[sym] < 3:
            raise TimeoutError()
        return Resp(json.dumps(payload(last_ts=1795000000 if sym != "OLD" else 1700000000)).encode())

    out, fail, lat = M.collect(["GOOD", "FLAKY", "GONE"], opener=opener, workers=2, retries=2, sleep=lambda s: None)
    assert set(out) == {"GOOD", "FLAKY"} and fail == {"GONE": "http_404"}
    assert calls["GONE"] == 1 and calls["FLAKY"] == 3                  # 404는 재시도 안 함, 네트워크 오류는 재시도
    rep = "\n".join(M.quality_report(["GOOD", "FLAKY", "GONE"], out, fail, lat, date(2026, 11, 25)))
    assert "성공 2개" in rep and "http_404" in rep


def test_universe_mapping():
    assert M.us_universe({"0": {"ticker": "BRK-B"}, "1": {"ticker": "brk.b"}, "2": {"ticker": "NVDA"}}) == ["BRK-B", "NVDA"]
    assert M.kr_universe([("5930", "KOSPI"), ("247540", "KOSDAQ"), ("69500", "ETF")]) == ["005930.KS", "247540.KQ", "069500.KS"]
