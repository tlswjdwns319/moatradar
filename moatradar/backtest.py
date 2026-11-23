"""공시일 기준 백테스트. 접수 시각 이후에만 진입하고(미래 정보 차단) 없는 데이터는 추정하지 않고 빼서 센다.

규칙
- 진입: 접수일(미국 동부 기준 날짜) 다음 첫 거래일의 수정종가. 같은 날 진입은 안 한다.
- 청산: 진입일에서 N거래일 뒤 수정종가. 아직 안 지난 구간은 NOT_YET으로 빼고 센다.
- 벤치마크: 같은 날짜의 SPY. 초과수익 = 종목 - SPY.
- 티커는 OpenFIGI, 주가는 Yahoo 일봉. 못 찾으면 NO_TICKER, NO_PRICE로 빼고 건수를 보고한다.
"""
import csv
import json
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HORIZONS = (21, 63, 126)  # 거래일. 약 1개월, 3개월, 6개월
BENCH = "SPY"
ACTIONS = ("NEW", "INCREASED", "DECREASED", "EXITED")
UA = {"User-Agent": "Mozilla/5.0 moatradar-backtest"}


class BacktestError(RuntimeError):
    pass


def et_date(acceptance_iso):
    """접수 시각(UTC)을 미국 동부 날짜로. 서머타임이면 UTC-4, 아니면 UTC-5인데 항상 UTC-4로 계산한다.
    그러면 날짜가 같거나 하루 늦게만 나와서 진입이 앞당겨지는 일(미래 정보 사용)은 없다."""
    t = datetime.strptime(acceptance_iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (t - timedelta(hours=4)).date()


def entry_index(dates, acceptance_iso):
    """dates(오름차순 거래일 문자열) 중 접수일 '다음' 첫 거래일 위치. 없으면 None."""
    d = et_date(acceptance_iso).isoformat()
    for i, x in enumerate(dates):
        if x > d:
            return i
    return None


def forward_return(series, acceptance_iso, horizon):
    """series: [(date, adj_close)] 오름차순. 반환 (상태, 수익률 또는 None, 진입일)."""
    dates = [d for d, _ in series]
    i = entry_index(dates, acceptance_iso)
    if i is None:
        return "NOT_YET", None, None
    j = i + horizon
    if j >= len(series):
        return "NOT_YET", None, dates[i]
    p0, p1 = series[i][1], series[j][1]
    if not p0 or not p1 or p0 <= 0:
        return "NO_PRICE", None, dates[i]
    return "OK", p1 / p0 - 1, dates[i]


def drawdown_252(series, acceptance_iso):
    """진입일 직전 252거래일 최고가 대비 낙폭(0 이하). 진입일 이후 가격은 쓰지 않는다. 데이터가 부족하면 빈 값."""
    dates = [d for d, _ in series]
    i = entry_index(dates, acceptance_iso)
    if i is None or i < 60:
        return ""
    window = [p for _, p in series[max(0, i - 252):i]]  # 진입일 전날까지만
    top = max(window)
    return series[i - 1][1] / top - 1


def parse_yahoo(payload):
    res = payload["chart"]["result"][0]
    off = res["meta"].get("gmtoffset", 0)
    ts = res["timestamp"]
    adj = res["indicators"]["adjclose"][0]["adjclose"]
    out = []
    for t, a in zip(ts, adj):
        if a is None:
            continue
        d = datetime.fromtimestamp(t + off, tz=timezone.utc).date().isoformat()
        out.append((d, float(a)))
    out.sort()
    return out


def fetch_prices(ticker, opener=urllib.request.urlopen, start="2018-01-01"):
    p1 = int(datetime.strptime(start, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
    p2 = int(time.time()) + 86400
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?period1={p1}&period2={p2}&interval=1d&events=div%7Csplit"
    with opener(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return parse_yahoo(json.loads(r.read().decode("utf-8")))


def map_cusips(cusips, opener=urllib.request.urlopen):
    """OpenFIGI. 보통주 미국 거래소 대표 티커만 인정하고, 후보가 갈리면 매핑 안 한 걸로 둔다."""
    out = {}
    cusips = sorted(set(cusips))
    for i in range(0, len(cusips), 10):
        chunk = cusips[i:i + 10]
        body = json.dumps([{"idType": "ID_CUSIP", "idValue": c, "exchCode": "US"} for c in chunk]).encode()
        req = urllib.request.Request("https://api.openfigi.com/v3/mapping", data=body,
                                     headers={"Content-Type": "application/json", **UA})
        with opener(req, timeout=30) as r:
            res = json.loads(r.read().decode("utf-8"))
        for c, item in zip(chunk, res):
            tick = {d["ticker"] for d in item.get("data", []) if d.get("securityType") == "Common Stock" and d.get("ticker")}
            out[c] = tick.pop() if len(tick) == 1 else None
        time.sleep(3)  # 키 없이 분당 25회 제한 안쪽
    return out


def run_backtest(events, tickers, prices):
    """events: events.csv 행(dict). 깨끗한 이벤트만 쓰고 제외 건수는 따로 센다."""
    rows, skipped = [], {"FLAGGED": 0, "NO_TICKER": 0, "NO_PRICE": 0, "NOT_YET": 0}
    bench = prices.get(BENCH)
    if not bench:
        raise BacktestError("SPY 가격이 없어서 초과수익을 못 구함. 백테스트 불가")
    for e in events:
        if e["action"] not in ACTIONS or e.get("put_call"):
            continue  # 옵션 줄은 주가로 못 잰다
        if e.get("flags"):
            skipped["FLAGGED"] += 1
            continue
        tk = tickers.get(e["cusip"])
        if not tk:
            skipped["NO_TICKER"] += 1
            continue
        s = prices.get(tk)
        if not s:
            skipped["NO_PRICE"] += 1
            continue
        for h in HORIZONS:
            st, r, entry = forward_return(s, e["observable_at"], h)
            if st != "OK":
                skipped[st] += 1
                continue
            sb, rb, _ = forward_return(bench, e["observable_at"], h)
            if sb != "OK":
                skipped["NOT_YET"] += 1
                continue
            rows.append({"observable_at": e["observable_at"], "entry_date": entry, "ticker": tk, "name": e["name"],
                         "cusip": e["cusip"], "period": e.get("period", ""), "pct_change": e.get("pct_change", ""),
                         "value_usd_after": e.get("value_usd_after", ""), "dd252": drawdown_252(s, e["observable_at"]),
                         "action": e["action"], "horizon": h, "ret": r, "bench": rb, "excess": r - rb})
    return rows, skipped


def summarize(rows):
    out = []
    for act in ACTIONS:
        for h in HORIZONS:
            xs = [r["excess"] for r in rows if r["action"] == act and r["horizon"] == h]
            if not xs:
                continue
            xs_sorted = sorted(xs)
            out.append({"action": act, "horizon": h, "n": len(xs), "mean_excess": sum(xs) / len(xs),
                        "median_excess": xs_sorted[len(xs) // 2], "hit_rate": sum(1 for x in xs if x > 0) / len(xs)})
    return out


def load_events(path):
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["flags"] = r.get("flags", "")
    return rows


def main(data_dir, opener=urllib.request.urlopen):
    data = Path(data_dir)
    events = load_events(data / "out" / "events.csv")
    use = [e for e in events if e["action"] in ACTIONS and not e["flags"] and not e.get("put_call")]
    cache = data / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    fig_path = cache / "figi.json"
    figi = json.loads(fig_path.read_text()) if fig_path.exists() else {}
    need = [e["cusip"] for e in use if e["cusip"] not in figi]
    if need:
        figi.update(map_cusips(need, opener))
        fig_path.write_text(json.dumps(figi, indent=1, sort_keys=True))
    prices = {}
    for tk in sorted({figi[e["cusip"]] for e in use if figi.get(e["cusip"])} | {BENCH}):
        try:
            prices[tk] = fetch_prices(tk, opener)
        except Exception as ex:  # 못 받으면 추정 안 하고 NO_PRICE로 센다
            print(f"[backtest] {tk} 가격 실패 {type(ex).__name__}")
        time.sleep(0.5)
    rows, skipped = run_backtest(events, figi, prices)
    out = data / "out"
    with open(out / "backtest.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["observable_at", "entry_date", "ticker", "name", "cusip", "period", "pct_change", "value_usd_after", "dd252", "action", "horizon", "ret", "bench", "excess"])
        w.writeheader()
        w.writerows(rows)
    summ = summarize(rows)
    (out / "backtest_summary.json").write_text(json.dumps({"summary": summ, "skipped": skipped}, ensure_ascii=False, indent=1))
    return summ, skipped
