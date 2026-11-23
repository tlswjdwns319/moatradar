"""버크셔식 스크리너: 13F를 따라 사지 않고 '좋은 회사를 싸게' 기준을 직접 돌려 종목을 뽑는다.
규칙은 아래 RULES에 미리 고정하고 결과를 보고 바꾸지 않는다. 시도 횟수(TRIALS)를 같이 보고한다.

한계(보고서에도 그대로 적는다)
- 유니버스는 위키의 현재 구성 종목이라 과거 시점 편입 여부를 모른다. 생존편향이 있어 결과가 실제보다 좋게 나온다.
- 재무가 비는 종목(주로 금융)은 점수를 못 매겨서 빠진다. 빠진 수를 센다.
- 분기마다 전량 교체한다고 보고 왕복 비용 0.2%를 뺀다.
"""
import html.parser
import json
import math
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import edgar, fundamentals
from .backtest import UA

SPLIT = "2023-01-01"
MIN_PERIODS = 6
COST = 0.002
START = "2008-06-01"
FIRST = "2011-01-01"  # SEC 재무가 사실상 전 종목에 갖춰지는 시점
HOLDOUT_END = "2014-01-01"  # 규칙을 고르기 전에 보지 않았던 구간(2011~2013)
WIKI = {
    "sp500": ["https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"],
    "sp1000": ["https://en.wikipedia.org/wiki/List_of_S%26P_400_companies",
               "https://en.wikipedia.org/wiki/List_of_S%26P_600_companies"],
}
MIN_UNIVERSE = {"sp500": 400, "sp1000": 500}

# 점수는 전부 공시일 이전 재무 + 직전 종가 시총만 쓴다.
RULES = {
    "S1 품질(ROIC 12%+, FCF 흑자, 부채비율 1배 이하) 중 FCF 수익률 상위 20": {
        "filter": lambda m: m["roic"] is not None and m["fcf"] is not None and m["de"] is not None
        and m["roic"] >= 0.12 and m["fcf"] > 0 and m["de"] <= 1.0 and m["fcfy"] is not None,
        "rank": lambda m: m["fcfy"], "n": 20},
    "S2 품질(ROIC 12%+, FCF 흑자) 중 ROIC 상위 20": {
        "filter": lambda m: m["roic"] is not None and m["fcf"] is not None and m["roic"] >= 0.12 and m["fcf"] > 0,
        "rank": lambda m: m["roic"], "n": 20},
    "S3 품질(ROIC 12%+, FCF 흑자, 부채비율 1배 이하) 중 FCF 수익률 5% 이상 전부": {
        "filter": lambda m: m["roic"] is not None and m["fcf"] is not None and m["de"] is not None
        and m["roic"] >= 0.12 and m["fcf"] > 0 and m["de"] <= 1.0 and m["fcfy"] is not None and m["fcfy"] >= 0.05,
        "rank": lambda m: m["fcfy"], "n": 10**6},
}


def _scorecard_ok(m):
    """버핏 점수표: 5년 연속 품질, 빚 적음, 도태 아님. 하나라도 값이 없으면 탈락(추정 안 함)."""
    need = ("roic5min", "fcf5min", "de", "revcagr3", "opm_chg3", "roic", "fcfy")
    if any(m.get(k) is None for k in need):
        return False
    return (m["roic"] >= 0.12 and m["roic5min"] >= 0.10 and m["fcf5min"] > 0 and m["de"] <= 1.0
            and m["revcagr3"] >= 0 and m["opm_chg3"] >= -0.03)


RULES["S4 버핏 점수표 통과 중 FCF 수익률 상위 20"] = {"filter": _scorecard_ok, "rank": lambda m: m["fcfy"], "n": 20}
RULES["S5 버핏 점수표 통과 + 버크셔 보유 종목"] = {"filter": lambda m: _scorecard_ok(m) and m.get("held") is True,
                                          "rank": lambda m: m["fcfy"], "n": 10**6}
SLOTS = 8
BUFFETT = "S6 버핏식 집중 8종목, 점수표 통과 + FCF 수익률 6% 이상, 탈락 때만 매도, 빈칸은 SPY"
MIN_FCFY = 0.06
RULES["S6 버핏식 집중 8종목, 점수표 통과 + FCF 수익률 6% 이상, 탈락 때만 매도, 빈칸은 SPY"] = {"special": True}
VARIANTS = [(n, k) for k in (1, 4) for n in (10, 20, 30, 50)]
LOOKBACK = 12  # 워크포워드가 성적을 보는 직전 분기 수(3년)
WF = "W1 워크포워드(변형 8개 중 직전 3년 최고를 매년 선택)"
for _n, _k in VARIANTS:
    RULES[f"V ROIC 상위 {_n}, {_k}분기마다 교체"] = {"special": True}
RULES[WF] = {"special": True}
TRIALS = len(RULES)


class _Table(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables, self._t, self._row, self._cell, self._in = [], None, None, None, False

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._t = []
        elif tag == "tr" and self._t is not None:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell, self._in = [], True

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._in:
            self._row.append("".join(self._cell).strip())
            self._in = False
        elif tag == "tr" and self._row is not None and self._t is not None:
            self._t.append(self._row)
            self._row = None
        elif tag == "table" and self._t is not None:
            self.tables.append(self._t)
            self._t = None

    def handle_data(self, data):
        if self._in:
            self._cell.append(data)


def parse_constituents(page):
    """위키 구성 종목 표에서 티커만 뽑는다. 첫 칸 제목이 Symbol/Ticker인 첫 표를 쓴다."""
    p = _Table()
    p.feed(page)
    for t in p.tables:
        if t and t[0] and any(k in t[0][0] for k in ("Symbol", "Ticker")):
            return sorted({r[0].strip().upper().replace(".", "-") for r in t[1:] if r and r[0].strip()})
    raise RuntimeError("위키에서 구성 종목 표를 못 찾음")


def load_universe(name, opener=urllib.request.urlopen):
    out = set()
    for url in WIKI[name]:
        with opener(urllib.request.Request(url, headers=UA), timeout=30) as r:
            out |= set(parse_constituents(r.read().decode("utf-8")))
    if len(out) < MIN_UNIVERSE[name]:
        raise RuntimeError(f"유니버스가 너무 작음({len(out)}개). 위키 표 구조가 바뀐 듯")
    return sorted(out)


def parse_prices(payload):
    """Yahoo 일봉. 반환: (rows[(date, adj, close_splitadj)], splits[(date, ratio)])."""
    res = payload["chart"]["result"][0]
    off = res["meta"].get("gmtoffset", 0)
    ind = res["indicators"]
    adj, cl = ind["adjclose"][0]["adjclose"], ind["quote"][0]["close"]
    rows = []
    for t, a, c in zip(res["timestamp"], adj, cl):
        if a is None or c is None:
            continue
        rows.append((datetime.fromtimestamp(t + off, tz=timezone.utc).date().isoformat(), float(a), float(c)))
    rows.sort()
    splits = []
    for s in (res.get("events", {}).get("splits", {}) or {}).values():
        d = datetime.fromtimestamp(s["date"] + off, tz=timezone.utc).date().isoformat()
        splits.append((d, s["numerator"] / s["denominator"]))
    return rows, sorted(splits)


def fetch(ticker, opener=urllib.request.urlopen):
    p1 = int(datetime.strptime(START, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?period1={p1}"
           f"&period2={int(time.time()) + 86400}&interval=1d&events=div%7Csplit")
    with opener(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return parse_prices(json.loads(r.read().decode("utf-8")))


def rebalance_dates(first, last):
    """매 분기 첫날(1, 4, 7, 10월 1일). first~last 사이."""
    out = []
    for y in range(int(first[:4]), int(last[:4]) + 1):
        for m in (1, 4, 7, 10):
            d = f"{y}-{m:02d}-01"
            if first <= d <= last:
                out.append(d)
    return out


def price_before(rows, d):
    """d 이전(엄격히) 마지막 행. 없으면 None."""
    last = None
    for r in rows:
        if r[0] >= d:
            break
        last = r
    return last


def entry(rows, d):
    """d 당일 또는 이후 첫 거래일 행. 5거래일 넘게 비면 None."""
    for i, r in enumerate(rows):
        if r[0] >= d:
            return r if r[0] <= _plus(d, 7) else None
    return None


def _plus(d, days):
    return (datetime.strptime(d, "%Y-%m-%d") + timedelta(days=days)).date().isoformat()


def _shift(d, years):
    return f"{int(d[:4]) - years}{d[4:]}"


def history(annual, d):
    """d 시점에 알 수 있던 5년치 품질 지표. 각 시점마다 그때 공시된 값만 쓴다."""
    fs = [fundamentals.features(annual, _shift(d, k)) for k in range(5)]
    roics = [f["roic"] for f in fs]
    fcfs = [f["fcf"] for f in fs]
    out = {"roic5min": min(roics) if all(r is not None for r in roics) else None,
           "fcf5min": min(fcfs) if all(x is not None for x in fcfs) else None,
           "revcagr3": None, "opm_chg3": None}
    r0, r3 = fundamentals.pick(annual.get("rev"), d), fundamentals.pick(annual.get("rev"), _shift(d, 3))
    if r0 and r3 and r0 > 0 and r3 > 0:
        out["revcagr3"] = (r0 / r3) ** (1 / 3) - 1
    o0, o3 = fundamentals.pick(annual.get("op"), d), fundamentals.pick(annual.get("op"), _shift(d, 3))
    if r0 and r3 and o0 is not None and o3 is not None and r0 > 0 and r3 > 0:
        out["opm_chg3"] = o0 / r0 - o3 / r3
    return out


def metrics(annual, rows, splits, d):
    """d 시점에 알 수 있는 값으로 품질, 가치 지표를 만든다. 못 구하면 None(추정 안 함)."""
    f = fundamentals.features(annual, d)
    sh = fundamentals.pick(annual.get("shares"), d)
    pb = price_before(rows, d)
    fcfy = None
    if sh and sh > 0 and pb and f["fcf"] is not None:
        factor = 1.0
        for sd, ratio in splits:
            if sd >= d:  # d 이후 분할은 공시 당시 주식수에 곱해 지금 기준으로 맞춘다
                factor *= ratio
        # pb[2]는 오늘 기준 분할 반영 종가. 공시 주식수는 당시 기준이라 factor를 곱한다.
        mcap = pb[2] * sh * factor
        if mcap > 0:
            fcfy = f["fcf"] / mcap
    return {**f, "fcfy": fcfy, **history(annual, d)}


def load_berkshire(data_dir):
    """Replay raw filings into complete snapshots of the latest known quarter.
    Old-quarter amendments must not replace newer-quarter holdings.
    """
    from .collect import load_filings
    from .holdings import group_by_period, visible_holdings
    base = Path(data_dir)
    figi_path = base / "cache" / "figi.json"
    if not figi_path.exists():
        return []
    figi = json.loads(figi_path.read_text())
    filings = load_filings(base)
    groups = group_by_period(filings)
    snapshots = []
    for t in sorted({f["acceptance"] for f in filings}):
        known = [period for period, fs in groups.items()
                 if any(f["form"] == "13F-HR" and f["acceptance"] <= t for f in fs)]
        if not known:
            continue
        positions = visible_holdings(groups[max(known)], t)
        tickers = {figi[p["cusip"]].replace("/", "-").replace(".", "-").upper()
                   for p in positions.values() if not p["put_call"] and figi.get(p["cusip"])}
        snapshots.append((t[:10], tickers))
    return snapshots


def held_at(berk, d):
    last = None
    for pub, tks in berk:
        if pub < d:
            last = tks
    return last


def hold_return(rows, d0, d1):
    a, b = entry(rows, d0), entry(rows, d1)
    if not a or not b or a[0] == b[0] or a[1] <= 0:
        return None
    return b[1] / a[1] - 1


def buffett_step(hold, scored, br):
    """S6 한 분기. 점수표를 계속 통과하는 보유 종목은 들고 가고, 빈 자리만 싼 우량주로 채운다. 못 채우면 SPY."""
    # Weights drift with returns. None marks an unvalueable portfolio and must
    # propagate rather than silently resetting it to cash in the next quarter.
    if hold is None:
        return None, None
    weights = dict(hold)
    reserve = weights.pop("__SPY__", 1.0 if not weights else 0.0)
    if any(t not in scored for t in weights):
        return None, None
    keep = {t: w for t, w in weights.items() if _scorecard_ok(scored[t])}
    sold = sum(w for t, w in weights.items() if t not in keep)
    reserve += sold * (1 - COST / 2)
    cands = sorted((t for t, m in scored.items() if t not in keep and _scorecard_ok(m) and m["fcfy"] >= MIN_FCFY),
                   key=lambda t: (-scored[t]["fcfy"], t))
    for t in cands[:max(0, SLOTS - len(keep))]:
        purchase = min(1 / SLOTS, reserve / (1 + COST / 2))
        if purchase <= 0:
            break
        keep[t] = purchase
        reserve -= purchase * (1 + COST / 2)
    if any(scored[t].get("ret") is None for t in keep):
        return None, None
    end = {t: w * (1 + scored[t]["ret"]) for t, w in keep.items()}
    end["__SPY__"] = max(0.0, reserve) * (1 + br)
    nav = sum(end.values())
    if not math.isfinite(nav) or nav <= 0:
        return None, None
    return {t: v / nav for t, v in end.items()}, nav - 1


def variant_series(snaps, n, k):
    """Carry weights between rebalances; missing held prices invalidate the path."""
    weights, out, invalid = {}, [], False
    for i, (_, scored, rets) in enumerate(snaps):
        if invalid:
            out.append(None)
            continue
        target = dict(weights)
        if i % k == 0:
            ok = sorted(((t, m["roic"]) for t, m in scored.items()
                         if m["roic"] is not None and m["fcf"] is not None
                         and m["roic"] >= 0.12 and m["fcf"] > 0),
                        key=lambda x: (-x[1], x[0]))
            picks = [t for t, _ in ok[:n]]
            target = {t: 1 / len(picks) for t in picks}
        if not target:
            out.append(None)
            continue
        if any(rets.get(t) is None for t in target):
            invalid = True
            out.append(None)
            continue
        turnover = sum(abs(target.get(t, 0.) - weights.get(t, 0.))
                       for t in set(target) | set(weights))
        gross = {t: w * (1 + rets[t]) for t, w in target.items()}
        nav = sum(gross.values())
        fee = COST / 2 * turnover
        if not math.isfinite(nav) or nav <= 0 or fee >= 1:
            invalid = True
            out.append(None)
            continue
        out.append(nav * (1 - fee) - 1)
        weights = {t: v / nav for t, v in gross.items()}
    return out


def walk_forward(series, bench):
    """매년(4분기마다) 직전 LOOKBACK분기 복리 초과수익이 가장 큰 변형을 골라 그 해에 쓴다. 미래 값은 안 본다."""
    out, chosen = [], None
    for i in range(len(bench)):
        if i < LOOKBACK:
            out.append((None, None))
            continue
        if (i - LOOKBACK) % 4 == 0:
            best, bv = None, None
            for name, ser in series.items():
                win = ser[i - LOOKBACK:i]
                bw = bench[i - LOOKBACK:i]
                if any(x is None for x in win) or any(b is None for b in bw):
                    continue
                a = b = 1.0
                for x, y in zip(win, bw):
                    a *= 1 + x
                    b *= 1 + y
                if bv is None or a - b > bv:
                    best, bv = name, a - b
            chosen = best
        out.append((series[chosen][i], chosen) if chosen else (None, None))
    return out


def select(rule, scored):
    ok = [(t, m) for t, m in scored.items() if rule["filter"](m)]
    ok.sort(key=lambda x: -rule["rank"](x[1]))
    return [t for t, _ in ok[:rule["n"]]]


def run(universe, annuals, prices, bench, berk=()):
    """annuals: {티커: 연간 재무}, prices: {티커: (rows, splits)}, bench: SPY rows."""
    dates = rebalance_dates(FIRST, bench[-1][0])
    periods, hold, snaps = [], {}, []
    for d0, d1 in zip(dates, dates[1:]):
        br = hold_return(bench, d0, d1)
        if br is None:
            continue
        scored, allr, missing_returns, price_returns = {}, [], 0, {}
        benchmark_entry = entry(bench, d0)
        held = held_at(berk, d0)
        for t in universe:
            if t not in prices:
                continue
            rows, spl = prices[t]
            opening = entry(rows, d0)
            if not opening or not benchmark_entry or opening[0] != benchmark_entry[0]:
                continue
            r = hold_return(rows, d0, d1)
            price_returns[t] = r
            if r is not None:
                allr.append(r)
            else:
                missing_returns += 1
            if t in annuals:
                scored[t] = {**metrics(annuals[t], rows, spl, d0), "ret": r, "held": (t in held) if held is not None else None}
        row = {"date": d0, "bench": br, "universe": sum(allr) / len(allr) if allr and not missing_returns else None,
               "missing_returns": missing_returns,
               "scored": len(scored), "rules": {}}
        hold, bret = buffett_step(hold, scored, br)
        stock_hold = [t for t in (hold or {}) if t != "__SPY__"]
        row["rules"][BUFFETT] = {"n": len(stock_hold), "ret": bret, "picks": stock_hold,
                                  "status": "OK" if bret is not None else "MISSING_PRICE"}
        for name, rule in RULES.items():
            if rule.get("special"):
                continue
            picks = select(rule, scored)
            if picks:
                rets = [scored[t]["ret"] for t in picks]
                complete = all(r is not None for r in rets)
                row["rules"][name] = {"n": len(picks), "ret": sum(rets) / len(rets) - COST if complete else None,
                                      "picks": picks[:30], "status": "OK" if complete else "MISSING_PRICE"}
        periods.append(row)
        snaps.append((d0, scored, price_returns))
    series = {f"V ROIC 상위 {n}, {k}분기마다 교체": variant_series(snaps, n, k) for n, k in VARIANTS}
    for name, ser in series.items():
        for p, x in zip(periods, ser):
            if x is not None:
                p["rules"][name] = {"n": 0, "ret": x, "picks": [], "status": "EXPERIMENTAL"}
    for p, (x, who) in zip(periods, walk_forward(series, [p["bench"] for p in periods])):
        if x is not None:
            p["rules"][WF] = {"n": 0, "ret": x, "picks": [who], "status": "EXPERIMENTAL"}
    return periods


def stats(xs):
    n = len(xs)
    if n < MIN_PERIODS:
        return {"periods": n, "mean": None, "t": None, "hit": None}
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return {"periods": n, "mean": m, "t": (m / (sd / math.sqrt(n))) if sd > 0 else None,
            "hit": sum(1 for x in xs if x > 0) / n}


def blocks(periods, name, key, n):
    """n분기씩 겹치지 않게 묶어 복리 초과수익을 낸다. 중간에 비는 분기가 있으면 그 묶음은 버린다."""
    out = []
    for i in range(0, len(periods) - n + 1, n):
        grp = periods[i:i + n]
        if any(p["rules"].get(name, {}).get("ret") is None or p[key] is None for p in grp):
            continue
        a = b = 1.0
        for p in grp:
            a *= 1 + p["rules"][name]["ret"]
            b *= 1 + p[key]
        out.append((grp[0]["date"], a - b))
    return out


def evaluate(periods):
    out = []
    for name in RULES:
        for label, key in (("SPY 대비", "bench"), ("유니버스 평균 대비", "universe")):
            for hz, n in (("분기", 1), ("1년", 4), ("3년", 12)):
                bl = blocks(periods, name, key, n)
                a, b = stats([x for d, x in bl if d < SPLIT]), stats([x for d, x in bl if d >= SPLIT])
                ok = b["mean"] is not None and b["t"] is not None and b["mean"] > 0 and b["t"] >= 2
                incomplete = any(p["date"] >= SPLIT and p["rules"].get(name, {}).get("status") == "MISSING_PRICE"
                                 for p in periods)
                out.append({"rule": name, "vs": label, "horizon": hz, "train": a, "test": b,
                            "verdict": "EXPERIMENTAL" if name.startswith("V ") or name == WF else "INCOMPLETE" if incomplete else ("PASS" if ok else ("판정불가" if b["mean"] is None else "FAIL"))})
    for name in RULES:
        for label, key in (("SPY 대비", "bench"), ("유니버스 평균 대비", "universe")):
            xs = [p["rules"][name]["ret"] - p[key] for p in periods
                  if p["date"] < HOLDOUT_END and p["rules"].get(name, {}).get("ret") is not None and p[key] is not None]
            st = stats(xs)
            ok = st["mean"] is not None and st["t"] is not None and st["mean"] > 0 and st["t"] >= 2
            incomplete = any(p["date"] < HOLDOUT_END and p["rules"].get(name, {}).get("status") == "MISSING_PRICE"
                             for p in periods)
            out.append({"rule": name, "vs": label, "horizon": "홀드아웃2011-13", "train": {"periods": 0, "mean": None, "t": None, "hit": None},
                        "test": st, "verdict": "INCOMPLETE" if incomplete else ("PASS" if ok else ("판정불가" if st["mean"] is None else "FAIL"))})
    return out


def cagr(periods, name, key=None):
    """전체 기간 연복리. key가 없으면 규칙 자체, 있으면 그 기준(bench, universe)."""
    v, n = 1.0, 0
    for p in periods:
        r = p["rules"].get(name, {}).get("ret") if key is None else p[key]
        if r is None:
            return None
        v *= 1 + r
        n += 1
    return (v ** (4 / n) - 1) if n else None


def fmt(x, pct=True):
    return "-" if x is None else (f"{x * 100:+.1f}%" if pct else f"{x:.2f}")


def _cache_path(kind, t):
    import os
    base = os.environ.get("MOATRADAR_CACHE")
    if not base:
        return None
    Path(base).mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    return Path(base) / f"v2_{kind}_{t}_{stamp}.json.gz"


def _cached(kind, t, fn):
    """Use same-day, schema-versioned data; refresh missing or corrupt entries."""
    import gzip
    p = _cache_path(kind, t)
    if p and p.exists():
        try:
            return json.loads(gzip.decompress(p.read_bytes()).decode("utf-8"))
        except Exception:
            pass
    v = fn()
    if p:
        p.write_bytes(gzip.compress(json.dumps(v).encode("utf-8")))
    return v


def main(data_dir, universe_name="sp500"):
    uni = load_universe(universe_name)
    ciks = fundamentals.load_cik_map()
    annuals, prices, miss_f, miss_p = {}, {}, [], []
    for t in uni + ["SPY"]:
        try:
            prices[t] = _cached("p", t, lambda t=t: fetch(t))
        except Exception as ex:
            miss_p.append(t)
            continue
        time.sleep(0.15)
    if "SPY" not in prices:
        raise RuntimeError("SPY 가격을 못 받음")
    for t in uni:
        cik = ciks.get(t)
        if cik is None:
            miss_f.append(t)
            continue
        try:
            annuals[t] = _cached("f", t, lambda cik=cik: fundamentals.extract_annual(json.loads(
                edgar.http_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json").decode("utf-8"))))
        except Exception:
            miss_f.append(t)
    periods = run(uni, annuals, prices, prices["SPY"][0], load_berkshire(data_dir))
    res = evaluate(periods)
    lines = [f"유니버스 {universe_name} {len(uni)}개, 가격 못 받음 {len(miss_p)}개, 재무 못 받음 {len(miss_f)}개",
             f"시도한 규칙 {TRIALS}개, 접수 {SPLIT} 이전은 탐색, 이후는 검증, 분기 교체, 왕복비용 {COST * 100:.1f}%. "
             "유니버스는 현재 구성 종목이라 생존편향이 있어 결과가 부풀려진다.",
             "S6는 보유 비중을 이어가고 실제 주식 매수/매도에 편도 비용을 적용한다. SPY 거래비용과 세금은 미반영."]
    for r in res:
        a, b = r["train"], r["test"]
        lines.append(f"{r['verdict']:6} {r['rule']} | {r['vs']} | {r['horizon']} | 탐색 {fmt(a['mean'])}(표본 {a['periods']}) | 검증 {fmt(b['mean'])} t={fmt(b['t'], False)}(표본 {b['periods']})")
    lines.append(f"전체기간 연복리: SPY {fmt(cagr(periods, '', 'bench'))}, 유니버스 평균 {fmt(cagr(periods, '', 'universe'))}")
    for name in RULES:
        lines.append(f"전체기간 연복리: {name[:30]} {fmt(cagr(periods, name))}")
    out = Path(data_dir) / "out"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"screen_{universe_name}.json").write_text(json.dumps(
        {"schema_version": 2, "accounting": "drifting_weights_stock_side_costs", "summary": res,
         "periods": periods, "miss_price": miss_p, "miss_fund": miss_f}, ensure_ascii=False, indent=1), encoding="utf-8")
    return lines

