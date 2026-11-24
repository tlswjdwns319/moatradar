"""금을 원화 기준(KRX 금현물)으로 사도 되는지, 언제 사야 했는지 과거 시세로 시험한다. 규칙은 결과를 보기 전에 여기 고정한다.

KRX 금현물을 직접 받을 수 없어서 금 시세(GLD) x 원달러 환율(KRW=X)을 대용 가격으로 쓴다(둘 다 야후, 2005년부터).
KRX 금시장은 매매차익 비과세, 부가세 면제이고 증권사 수수료만 든다. 수수료는 한쪽 0.3%로 가정한다(증권사마다 다름, 미검증).
비교 대상: 주식만 들고 있기(SPY x 환율, 배당 포함 수정종가). 주식 쪽 비용은 paper.COST.

사전등록 규칙(전부 같은 비중 상한 CAP=15%, 신호는 원화 금 가격 또는 원화 주식 가격의 종가만 보고 다음 날부터 적용):
- G0 금 15% 상시 보유
- G1 추세: 원화 금값이 paper.hedge_ok(200일선 위, 50일선 대비 +15% 이내, 5일 급락 아님)를 통과
- G2 모멘텀: 원화 금값의 최근 252거래일 수익률이 0 초과
- G3 눌림: 원화 금값이 1년 고점 대비 10% 이상 빠졌을 때
- G4 방어: 원화 주식 가격이 1년 고점 대비 10% 이상 빠져 있을 때(주식이 흔들릴 때만 금)
통과 조건(전부): 전체 기간 연환산 수익률이 주식만보다 높고, 최대낙폭이 더 얕고, 2016년 이후 구간 수익률도 주식만보다 높다(한 시기에만 맞은 규칙을 거른다).
금이 크게 오른 때(252거래일 수익률 +25% 이상 구간)의 시작일에 각 신호가 켜져 있던 비율도 같이 적는다. 이건 사후 확인이라 판정에 안 쓴다.
"""
import json
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from . import paper, screen

CAP = 0.15
FEE = 0.003
LOOK = 252
START = "2004-12-01"
CUT = "2016-01-01"
RULES = {"G0 금 15% 상시": lambda g, s: True,
         "G1 추세(200일선 위, 과열 아님, 급락 아님)": lambda g, s: paper.hedge_ok(g)[0],
         "G2 12개월 모멘텀 0 초과": lambda g, s: len(g) > LOOK and g[-1] / g[-1 - LOOK] - 1 > 0,
         "G3 금값 1년 고점 대비 -10% 이상 눌림": lambda g, s: g[-1] <= 0.90 * max(g[-LOOK:]),
         "G4 주식이 1년 고점 대비 -10% 이상 빠졌을 때만": lambda g, s: s[-1] <= 0.90 * max(s[-LOOK:])}


def fetch_rows(ticker, start=None):
    p1 = int(datetime.strptime(start or START, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
    import time
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?period1={p1}&period2={int(time.time()) + 86400}&interval=1d&events=div%7Csplit")
    with urllib.request.urlopen(urllib.request.Request(url, headers=screen.UA), timeout=30) as r:
        return screen.parse_prices(json.loads(r.read().decode("utf-8")))[0]


def align(stock, gold, fx):
    """주식 거래일 기준으로 맞춘다. 환율은 그날 없으면 직전 값. 반환 (날짜, 원화 주식, 원화 금)."""
    g, f = {r[0]: r[2] for r in gold}, sorted(fx)
    gi, last, k = {}, None, 0
    out_d, out_s, out_g = [], [], []
    fxd = {r[0]: r[2] for r in fx}
    lastg, lastfx = None, None
    for d, adj, _c in stock:
        lastfx = fxd.get(d, lastfx)
        lastg = g.get(d, lastg)
        if lastfx is None or lastg is None:
            continue
        out_d.append(d); out_s.append(adj * lastfx); out_g.append(lastg * lastfx)
    return out_d, out_s, out_g


def _mdd(c):
    peak, w = c[0], 0.0
    for v in c:
        peak = max(peak, v); w = min(w, v / peak - 1)
    return w


def _cagr(c, a, b):
    n = b - a
    return (c[b] / c[a]) ** (252.0 / n) - 1 if n > 0 and c[a] > 0 else None


def simulate(dates, s, g, rule=None, cap=CAP):
    """반환 dict. rule None이면 주식만."""
    cur, w, sig = [1.0], 0.0, []
    for i in range(LOOK, len(dates) - 1):
        on = bool(rule(g[: i + 1], s[: i + 1])) if rule else False
        wn = cap if on else 0.0
        rs, rg = s[i + 1] / s[i] - 1, g[i + 1] / g[i] - 1
        cur.append(cur[-1] * (1 + (1 - wn) * rs + wn * rg - abs(wn - w) * (FEE + paper.COST)))
        sig.append(on); w = wn
    ds = dates[LOOK:len(dates)]
    cut = next((j for j, d in enumerate(ds) if d >= CUT), len(cur) - 1)
    return {"cagr": _cagr(cur, 0, len(cur) - 1), "mdd": _mdd(cur), "cagr_after_2016": _cagr(cur, cut, len(cur) - 1),
            "cagr_before_2016": _cagr(cur, 0, cut), "on_share": sum(sig) / len(sig) if sig else 0, "switches": sum(1 for a, b in zip(sig, sig[1:]) if a != b),
            "curve_len": len(cur), "sig": sig, "start": ds[0], "end": ds[-1]}


def big_rise_hits(dates, s, g):
    """금이 252거래일 동안 +25% 이상 오른 구간의 시작일에 각 신호가 켜져 있던 비율(사후 확인)."""
    starts = [i for i in range(LOOK, len(dates) - 1 - LOOK) if g[i + LOOK] / g[i] - 1 >= 0.25]
    out = {"big_rise_starts": len(starts), "all_days": len(dates) - 2 * LOOK - 1}
    for name, rule in RULES.items():
        if name.startswith("G0") or not starts:
            continue
        hit = sum(1 for i in starts if rule(g[: i + 1], s[: i + 1]))
        base = sum(1 for i in range(LOOK, len(dates) - 1 - LOOK, 5) if rule(g[: i + 1], s[: i + 1])) / max(1, len(range(LOOK, len(dates) - 1 - LOOK, 5)))
        out[name] = {"켜져 있던 비율": round(hit / len(starts), 3), "평소 켜진 비율": round(base, 3)}
    return out


def by_year(dates, s, g):
    ys, out = sorted({d[:4] for d in dates}), {}
    for y in ys:
        idx = [i for i, d in enumerate(dates) if d[:4] == y]
        if len(idx) > 100:
            out[y] = {"금(원화)": round(g[idx[-1]] / g[idx[0]] - 1, 3), "주식(원화)": round(s[idx[-1]] / s[idx[0]] - 1, 3)}
    return out


def main(data_dir):
    stock, gold, fx = fetch_rows("SPY"), fetch_rows("GLD"), fetch_rows("KRW=X")
    dates, s, g = align(stock, gold, fx)
    base = simulate(dates, s, g)
    res = {"generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "cap": CAP, "fee": FEE, "start": base["start"], "end": base["end"],
           "stock_only": {k: v for k, v in base.items() if k != "sig"}, "rules": {}, "by_year": by_year(dates, s, g), "big_rise": big_rise_hits(dates, s, g)}
    lines = [f"기간 {base['start']} ~ {base['end']}, 주식만(원화) 연 {base['cagr'] * 100:.1f}% 낙폭 {base['mdd'] * 100:.1f}% 2016이후 {base['cagr_after_2016'] * 100:.1f}%"]
    for name, rule in RULES.items():
        r = simulate(dates, s, g, rule)
        ok = r["cagr"] > base["cagr"] and r["mdd"] > base["mdd"] and r["cagr_after_2016"] > base["cagr_after_2016"]
        r["passed"] = bool(ok)
        res["rules"][name] = {k: v for k, v in r.items() if k != "sig"}
        lines.append(f"{name}: {'통과' if ok else '탈락'} 연 {r['cagr'] * 100:.1f}% 낙폭 {r['mdd'] * 100:.1f}% 2016전 {r['cagr_before_2016'] * 100:.1f}% 후 {r['cagr_after_2016'] * 100:.1f}% 켜진 비율 {r['on_share'] * 100:.0f}% 전환 {r['switches']}회")
    lines.append("금 크게 오른 구간 시작일에 신호가 켜져 있던 비율: " + json.dumps(res["big_rise"], ensure_ascii=False))
    p = Path(data_dir) / "out" / "gold_krw_test.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return lines
