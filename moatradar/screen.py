"""��ũ�Ž� ��ũ����: 13F�� ���� ���� �ʰ� '���� ȸ�縦 �ΰ�' ������ ���� ���� ������ �̴´�.
��Ģ�� �Ʒ� RULES�� �̸� �����ϰ� ����� ���� �ٲ��� �ʴ´�. �õ� Ƚ��(TRIALS)�� ���� �����Ѵ�.

�Ѱ�(���������� �״�� ���´�)
- ���Ϲ����� ��Ű�� ���� ���� �����̶� ���� ���� ���� ���θ� �𸥴�. ���������� �־� ����� �������� ���� ���´�.
- �繫�� ��� ����(�ַ� ����)�� ������ �� �Űܼ� ������. ���� ���� ����.
- �б⸶�� ���� ��ü�Ѵٰ� ���� �պ� ��� 0.2%�� ����.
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
FIRST = "2011-01-01"  # SEC �繫�� ��ǻ� �� ���� �������� ����
HOLDOUT_END = "2014-01-01"  # ��Ģ�� ������ ���� ���� �ʾҴ� ����(2011~2013)
WIKI = {
    "sp500": ["https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"],
    "sp1000": ["https://en.wikipedia.org/wiki/List_of_S%26P_400_companies",
               "https://en.wikipedia.org/wiki/List_of_S%26P_600_companies"],
}
MIN_UNIVERSE = {"sp500": 400, "sp1000": 500}

# ������ ���� ������ ���� �繫 + ���� ���� ���Ѹ� ����.
RULES = {
    "S1 ǰ��(ROIC 12%+, FCF ����, ��ä���� 1�� ����) �� FCF ���ͷ� ���� 20": {
        "filter": lambda m: m["roic"] is not None and m["fcf"] is not None and m["de"] is not None
        and m["roic"] >= 0.12 and m["fcf"] > 0 and m["de"] <= 1.0 and m["fcfy"] is not None,
        "rank": lambda m: m["fcfy"], "n": 20},
    "S2 ǰ��(ROIC 12%+, FCF ����) �� ROIC ���� 20": {
        "filter": lambda m: m["roic"] is not None and m["fcf"] is not None and m["roic"] >= 0.12 and m["fcf"] > 0,
        "rank": lambda m: m["roic"], "n": 20},
    "S3 ǰ��(ROIC 12%+, FCF ����, ��ä���� 1�� ����) �� FCF ���ͷ� 5% �̻� ����": {
        "filter": lambda m: m["roic"] is not None and m["fcf"] is not None and m["de"] is not None
        and m["roic"] >= 0.12 and m["fcf"] > 0 and m["de"] <= 1.0 and m["fcfy"] is not None and m["fcfy"] >= 0.05,
        "rank": lambda m: m["fcfy"], "n": 10**6},
}


def _scorecard_ok(m):
    """���� ����ǥ: 5�� ���� ǰ��, �� ����, ���� �ƴ�. �ϳ��� ���� ������ Ż��(���� �� ��)."""
    need = ("roic5min", "fcf5min", "de", "revcagr3", "opm_chg3", "roic", "fcfy")
    if any(m.get(k) is None for k in need):
        return False
    return (m["roic"] >= 0.12 and m["roic5min"] >= 0.10 and m["fcf5min"] > 0 and m["de"] <= 1.0
            and m["revcagr3"] >= 0 and m["opm_chg3"] >= -0.03)


RULES["S4 ���� ����ǥ ��� �� FCF ���ͷ� ���� 20"] = {"filter": _scorecard_ok, "rank": lambda m: m["fcfy"], "n": 20}
RULES["S5 ���� ����ǥ ��� + ��ũ�� ���� ����"] = {"filter": lambda m: _scorecard_ok(m) and m.get("held") is True,
                                          "rank": lambda m: m["fcfy"], "n": 10**6}
SLOTS = 8
BUFFETT = "S6 ���ͽ� ���� 8����, ����ǥ ��� + FCF ���ͷ� 6% �̻�, Ż�� ���� �ŵ�, ��ĭ�� SPY"
MIN_FCFY = 0.06
RULES["S6 ���ͽ� ���� 8����, ����ǥ ��� + FCF ���ͷ� 6% �̻�, Ż�� ���� �ŵ�, ��ĭ�� SPY"] = {"special": True}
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
    """��Ű ���� ���� ǥ���� ƼĿ�� �̴´�. ù ĭ ������ Symbol/Ticker�� ù ǥ�� ����."""
    p = _Table()
    p.feed(page)
    for t in p.tables:
        if t and t[0] and any(k in t[0][0] for k in ("Symbol", "Ticker")):
            return sorted({r[0].strip().upper().replace(".", "-") for r in t[1:] if r and r[0].strip()})
    raise RuntimeError("��Ű���� ���� ���� ǥ�� �� ã��")


def load_universe(name, opener=urllib.request.urlopen):
    out = set()
    for url in WIKI[name]:
        with opener(urllib.request.Request(url, headers=UA), timeout=30) as r:
            out |= set(parse_constituents(r.read().decode("utf-8")))
    if len(out) < MIN_UNIVERSE[name]:
        raise RuntimeError(f"���Ϲ����� �ʹ� ����({len(out)}��). ��Ű ǥ ������ �ٲ� ��")
    return sorted(out)


def parse_prices(payload):
    """Yahoo �Ϻ�. ��ȯ: (rows[(date, adj, close_splitadj)], splits[(date, ratio)])."""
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
    """�� �б� ù��(1, 4, 7, 10�� 1��). first~last ����."""
    out = []
    for y in range(int(first[:4]), int(last[:4]) + 1):
        for m in (1, 4, 7, 10):
            d = f"{y}-{m:02d}-01"
            if first <= d <= last:
                out.append(d)
    return out


def price_before(rows, d):
    """d ����(������) ������ ��. ������ None."""
    last = None
    for r in rows:
        if r[0] >= d:
            break
        last = r
    return last


def entry(rows, d):
    """d ���� �Ǵ� ���� ù �ŷ��� ��. 5�ŷ��� �Ѱ� ��� None."""
    for i, r in enumerate(rows):
        if r[0] >= d:
            return r if r[0] <= _plus(d, 7) else None
    return None


def _plus(d, days):
    return (datetime.strptime(d, "%Y-%m-%d") + timedelta(days=days)).date().isoformat()


def _shift(d, years):
    return f"{int(d[:4]) - years}{d[4:]}"


def history(annual, d):
    """d ������ �� �� �ִ� 5��ġ ǰ�� ��ǥ. �� �������� �׶� ���õ� ���� ����."""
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
    """d ������ �� �� �ִ� ������ ǰ��, ��ġ ��ǥ�� �����. �� ���ϸ� None(���� �� ��)."""
    f = fundamentals.features(annual, d)
    sh = fundamentals.pick(annual.get("shares"), d)
    pb = price_before(rows, d)
    fcfy = None
    if sh and sh > 0 and pb and f["fcf"] is not None:
        factor = 1.0
        for sd, ratio in splits:
            if sd >= d:  # d ���� ������ ���� ��� �ֽļ��� ���� ���� �������� �����
                factor *= ratio
        # pb[2]�� ���� ���� ���� �ݿ� ����. ���� �ֽļ��� ��� �����̶� factor�� ���Ѵ�.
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
    """S6 �� �б�. ����ǥ�� ��� ����ϴ� ���� ������ ��� ����, �� �ڸ��� �� �췮�ַ� ä���. �� ä��� SPY."""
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


def select(rule, scored):
    ok = [(t, m) for t, m in scored.items() if rule["filter"](m)]
    ok.sort(key=lambda x: -rule["rank"](x[1]))
    return [t for t, _ in ok[:rule["n"]]]


def run(universe, annuals, prices, bench, berk=()):
    """annuals: {ƼĿ: ���� �繫}, prices: {ƼĿ: (rows, splits)}, bench: SPY rows."""
    dates = rebalance_dates(FIRST, bench[-1][0])
    periods, hold = [], {}
    for d0, d1 in zip(dates, dates[1:]):
        br = hold_return(bench, d0, d1)
        if br is None:
            continue
        scored, allr, missing_returns = {}, [], 0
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
    """n�б⾿ ��ġ�� �ʰ� ���� ���� �ʰ������� ����. �߰��� ��� �бⰡ ������ �� ������ ������."""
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
        for label, key in (("SPY ���", "bench"), ("���Ϲ��� ��� ���", "universe")):
            for hz, n in (("�б�", 1), ("1��", 4), ("3��", 12)):
                bl = blocks(periods, name, key, n)
                a, b = stats([x for d, x in bl if d < SPLIT]), stats([x for d, x in bl if d >= SPLIT])
                ok = b["mean"] is not None and b["t"] is not None and b["mean"] > 0 and b["t"] >= 2
                incomplete = any(p["date"] >= SPLIT and p["rules"].get(name, {}).get("status") == "MISSING_PRICE"
                                 for p in periods)
                out.append({"rule": name, "vs": label, "horizon": hz, "train": a, "test": b,
                            "verdict": "INCOMPLETE" if incomplete else ("PASS" if ok else ("�����Ұ�" if b["mean"] is None else "FAIL"))})
    for name in RULES:
        for label, key in (("SPY ���", "bench"), ("���Ϲ��� ��� ���", "universe")):
            xs = [p["rules"][name]["ret"] - p[key] for p in periods
                  if p["date"] < HOLDOUT_END and p["rules"].get(name, {}).get("ret") is not None and p[key] is not None]
            st = stats(xs)
            ok = st["mean"] is not None and st["t"] is not None and st["mean"] > 0 and st["t"] >= 2
            incomplete = any(p["date"] < HOLDOUT_END and p["rules"].get(name, {}).get("status") == "MISSING_PRICE"
                             for p in periods)
            out.append({"rule": name, "vs": label, "horizon": "Ȧ��ƿ�2011-13", "train": {"periods": 0, "mean": None, "t": None, "hit": None},
                        "test": st, "verdict": "INCOMPLETE" if incomplete else ("PASS" if ok else ("�����Ұ�" if st["mean"] is None else "FAIL"))})
    return out


def cagr(periods, name, key=None):
    """��ü �Ⱓ ������. key�� ������ ��Ģ ��ü, ������ �� ����(bench, universe)."""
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


def main(data_dir, universe_name="sp500"):
    uni = load_universe(universe_name)
    ciks = fundamentals.load_cik_map()
    annuals, prices, miss_f, miss_p = {}, {}, [], []
    for t in uni + ["SPY"]:
        try:
            prices[t] = fetch(t)
        except Exception as ex:
            miss_p.append(t)
            continue
        time.sleep(0.15)
    if "SPY" not in prices:
        raise RuntimeError("SPY ������ �� ����")
    for t in uni:
        cik = ciks.get(t)
        if cik is None:
            miss_f.append(t)
            continue
        try:
            raw = edgar.http_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json")
            annuals[t] = fundamentals.extract_annual(json.loads(raw.decode("utf-8")))
        except Exception:
            miss_f.append(t)
    periods = run(uni, annuals, prices, prices["SPY"][0], load_berkshire(data_dir))
    res = evaluate(periods)
    lines = [f"���Ϲ��� {universe_name} {len(uni)}��, ���� �� ���� {len(miss_p)}��, �繫 �� ���� {len(miss_f)}��",
             f"�õ��� ��Ģ {TRIALS}��, ���� {SPLIT} ������ Ž��, ���Ĵ� ����, �б� ��ü, �պ���� {COST * 100:.1f}%. "
             "���Ϲ����� ���� ���� �����̶� ���������� �־� ����� ��Ǯ������.",
             "S6�� ���� ������ �̾�� ���� �ֽ� �ż�/�ŵ��� ���� ����� �����Ѵ�. SPY �ŷ����� ������ �̹ݿ�."]
    for r in res:
        a, b = r["train"], r["test"]
        lines.append(f"{r['verdict']:6} {r['rule']} | {r['vs']} | {r['horizon']} | Ž�� {fmt(a['mean'])}(ǥ�� {a['periods']}) | ���� {fmt(b['mean'])} t={fmt(b['t'], False)}(ǥ�� {b['periods']})")
    lines.append(f"��ü�Ⱓ ������: SPY {fmt(cagr(periods, '', 'bench'))}, ���Ϲ��� ��� {fmt(cagr(periods, '', 'universe'))}")
    for name in RULES:
        lines.append(f"��ü�Ⱓ ������: {name[:30]} {fmt(cagr(periods, name))}")
    out = Path(data_dir) / "out"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"screen_{universe_name}.json").write_text(json.dumps(
        {"schema_version": 2, "accounting": "drifting_weights_stock_side_costs", "summary": res,
         "periods": periods, "miss_price": miss_p, "miss_fund": miss_f}, ensure_ascii=False, indent=1), encoding="utf-8")
    return lines

