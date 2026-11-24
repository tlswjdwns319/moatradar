"""ETF를 언제 얼마씩 사야 하는지 과거 시세로 시험한다. 규칙은 결과를 보기 전에 여기 고정한다.

질문: 현금으로 시작해서 ETF에 들어갈 때 "-10% 눌림에서만" 같은 단순 규칙이 즉시 전액 매수나 분할 매수보다 나은가, 시장에 제때 참여는 하는가.
대상 ETF: SPY(1993~), QQQ(1999~), VTI(2001~), VUG(2004~), VIG(2006~), SCHD(2011~). 수정종가(배당 포함). 시작일은 상장 후 1년 지난 시점부터 매달 첫 거래일.
각 시작일에서 36개월(756거래일) 동안 굴려 마지막 날 자산을 비교한다. 현금은 연 2%로 불어난다고 가정(실제 T-bill과 다름), 매수 비용 paper.COST.
기준선 E0는 시작일에 전액 매수다. 다른 규칙의 성적은 "E0 대비 자산 차이(%)".
사전등록 규칙:
- E0 시작일에 전액 매수
- E1 12개월 균등 분할(21거래일마다 1/12)
- E2 지금 엔진 방식: 1년 고점 대비 -10% 이상 눌리고 5일 급락(-7%)이 아닐 때, 14거래일 간격으로 1/3씩
- E3 E2와 같고 문턱만 -5%
- E4 추세 속 눌림: 200일선 위이면서 1년 고점 대비 -5% 이상 눌릴 때, 14거래일 간격으로 1/3씩
- E5 혼합: E1의 월 1/12 강제 분할 + 1년 고점 대비 -10% 이상 눌리면 14거래일 간격으로 1/6 추가(참여를 보장하면서 눌릴 때 가속)
- E6 사다리: 고점 대비 -5, -10, -15, -20%에서 각 1/4씩(한 번씩), 12개월째에 남은 돈 전부 매수
- E7 E3(-5% 눌림) + 6개월째에 남은 돈 전부 매수
채택 조건(모두): 12개월 안에 전액 편입된 시작일이 95% 이상, 36개월 E0 대비 중앙값이 -1.0% 이상.
조건을 채운 규칙이 없으면 E1(분할)을 기본으로 한다. 눌림 규칙은 평균적으로 즉시 매수보다 뒤처지는 경향이 있다는 점을 미리 감안한 설계다.
"""
import json
from datetime import datetime, timezone
from pathlib import Path

from . import goldkrw, paper

TICKERS = ["SPY", "QQQ", "VTI", "VUG", "VIG", "SCHD"]
H = 756
FULL_BY = 252
RATE_D = 1.02 ** (1 / 252) - 1
STEP = 21
RULES = ["E0 즉시 전액", "E1 12개월 균등 분할", "E2 -10% 눌림(지금 엔진)", "E3 -5% 눌림", "E4 200일선 위 + -5% 눌림", "E5 월 분할 + -10% 눌리면 가속", "E6 사다리(-5/-10/-15/-20) + 12개월 시한", "E7 -5% 눌림 + 6개월 시한"]


def prep(c):
    n = len(c)
    mx = [max(c[max(0, i - 251):i + 1]) for i in range(n)]
    ma = [sum(c[max(0, i - 199):i + 1]) / len(c[max(0, i - 199):i + 1]) for i in range(n)]
    r5 = [c[i] / c[i - 5] - 1 if i >= 5 else 0.0 for i in range(n)]
    return mx, ma, r5


def sim(rule, c, i0, mx, ma, r5):
    """반환 (마지막 자산, 전액 편입까지 걸린 거래일 수 또는 None)."""
    cash, sh, last, last_x, full_at, done = 1.0, 0.0, -999, -999, None, set()

    def buy(frac, px):
        nonlocal cash, sh
        amt = min(cash, frac)
        if amt > 1e-12:
            sh += amt * (1 - paper.COST) / px
            cash -= amt

    for j in range(H + 1):
        i = i0 + j
        px = c[i]
        cash *= 1 + RATE_D
        if rule == 0:
            if j == 0: buy(1.0, px)
        elif rule == 1:
            if j % STEP == 0 and j <= STEP * 11: buy(1 / 12, px)
        elif rule in (2, 3, 4, 7):
            thr = 0.90 if rule == 2 else 0.95
            on = (px <= thr * mx[i] and r5[i] > -0.07) if rule != 4 else (px > ma[i] and px <= 0.95 * mx[i])
            if on and j - last >= 14 and cash > 1e-9:
                buy(1 / 3, px); last = j
            if rule == 7 and j == 126: buy(1.0, px)
        elif rule == 5:
            if j % STEP == 0 and j <= STEP * 11: buy(1 / 12, px)
            if px <= 0.90 * mx[i] and j - last_x >= 14 and cash > 1e-9:
                buy(1 / 6, px); last_x = j
        elif rule == 6:
            for th in (0.05, 0.10, 0.15, 0.20):
                if th not in done and px <= (1 - th) * mx[i]:
                    buy(0.25, px); done.add(th)
            if j == 252: buy(1.0, px)
        if full_at is None and cash < 0.01 and j > 0 or (full_at is None and cash < 0.01 and rule == 0):
            full_at = j
    return cash + sh * c[i0 + H], full_at


def stats(xs):
    xs = sorted(xs)
    q = lambda p: xs[min(len(xs) - 1, int(p * len(xs)))]
    return {"n": len(xs), "mean": sum(xs) / len(xs), "median": q(0.5), "p10": q(0.10), "p90": q(0.90), "win": sum(1 for x in xs if x > 0) / len(xs)}


def main(data_dir):
    rel = {r: [] for r in RULES}
    full = {r: [] for r in RULES}
    era = {r: {"전": [], "후": []} for r in RULES}
    per = {t: {r: [] for r in RULES} for t in TICKERS}
    span = {}
    for t in TICKERS:
        rows = goldkrw.fetch_rows(t, "1993-01-01")
        d, c = [r[0] for r in rows], [r[1] for r in rows]
        mx, ma, r5 = prep(c)
        first = 252
        span[t] = f"{d[first]}~{d[-1]}"
        for i0 in range(first, len(c) - H - 1, STEP):
            w0, _ = sim(0, c, i0, mx, ma, r5)
            for k, name in enumerate(RULES):
                w, fa = sim(k, c, i0, mx, ma, r5)
                x = w / w0 - 1
                rel[name].append(x); per[t][name].append(x)
                full[name].append(fa is not None and fa <= FULL_BY)
                era[name]["전" if d[i0] < "2013-01-01" else "후"].append(x)
    out = {"generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "spans": span, "horizon_days": H, "cash_rate": 0.02, "rules": {}}
    lines = [f"36개월 보유 후 자산, E0(즉시 전액) 대비. 시작일 {len(rel[RULES[0]])}개(ETF 6종 합산)"]
    for name in RULES:
        s = stats(rel[name])
        fr = sum(full[name]) / len(full[name])
        ok = fr >= 0.95 and s["median"] >= -0.01
        out["rules"][name] = {**s, "full_in_12m": fr, "passed": bool(ok),
                              "median_by_etf": {t: stats(per[t][name])["median"] for t in TICKERS if per[t][name]},
                              "median_before_2013": stats(era[name]["전"])["median"] if era[name]["전"] else None,
                              "median_after_2013": stats(era[name]["후"])["median"] if era[name]["후"] else None}
        lines.append(f"{name}: {'통과' if ok else '탈락'} 중앙값 {s['median'] * 100:+.1f}% 평균 {s['mean'] * 100:+.1f}% 하위10% {s['p10'] * 100:+.1f}% 상위10% {s['p90'] * 100:+.1f}% 이긴 비율 {s['win'] * 100:.0f}% 12개월 내 전액 편입 {fr * 100:.0f}%")
    p = Path(data_dir) / "out" / "etf_entry_test.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return lines
