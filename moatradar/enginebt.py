"""엔진 전체 재생 백테스트: 지금 라이브로 도는 세 계좌(기본, 타이밍, 버핏)를 과거 일봉으로 매일 그대로 돌린다.

종목 선정(분기 첫날 기준 S2, S5, S6 후보와 근거 수치)은 시점 보정 스크린(screen_sp500_pit.json)에서 읽고, 매일의 매수, 매도, 분할 매수,
타이밍 문, ETF 눌림, 비상금, 배당은 paper.advance_account 와 account_inputs 를 그대로 쓴다(라이브와 같은 코드).

한계(결과를 읽을 때 반드시 같이 본다):
- 후보 풀에 상장폐지 종목이 없어 생존편향이 일부 남는다(수익이 부풀려질 쪽).
- 라이브는 분기 중에도 새 공시를 쓰지만 여기는 분기 첫날 기준 후보를 분기 내내 쓴다.
- SGOV는 2020년 6월 이후에만 있어 그 전에는 비상금이 현금으로 남는다.
- 시드는 달러(1만 달러), 환율 영향은 없다. 비용은 엔진 규칙 그대로 한쪽 0.1%.
- 이 시험은 엔진 규칙을 정하는 데 쓰지 않는다. 규칙은 얼려 둔 채 결과만 본다.
"""
import contextlib
import io
import json
import os
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import paper, screen

START_DAY = "2011-04-01"
SPLIT = "2023-01-01"
STALE_DAYS = 10
MODES = ("base", "timing", "buffett")


def load_series(tickers, fetch=None):
    """티커별 일봉(날짜, 수정종가, 분할보정 종가)과 배당. 받을 수 없는 티커는 뺀다."""
    fetch = fetch or screen.fetch_full
    out = {}
    for t in sorted(tickers):
        try:
            rows, _spl, dv = screen._cached("pf", t, lambda t=t: fetch(t))
        except Exception:
            continue
        if not rows:
            continue
        out[t] = {"d": [r[0] for r in rows], "adj": [r[1] for r in rows], "c": [r[2] for r in rows],
                  "div": sorted((d, a) for d, a in dv)}
    return out


def splice_tbill(series):
    """SGOV는 2020년 6월 상장이라 그 전 구간은 같은 종류의 단기 국채 ETF인 BIL(2007년 상장)을 이어 붙여 쓴다(가격과 배당을 SGOV 수준으로 맞춤).
    이게 없으면 2020년 전 비상금이 이자 0인 현금이 돼서 버핏 계좌가 불리하게 나온다."""
    s, b = series.get(paper.PARK_CASH), series.get("BIL")
    if not b or (s and s["d"][0] <= START_DAY):
        return
    cut = s["d"][0] if s else "9999-12-31"
    i = bisect_right(b["d"], cut)            # cut 이전 BIL 봉 개수
    j = min(i, len(b["d"]) - 1) if s else None
    k = (s["c"][0] / b["c"][j]) if s and b["c"][j] else 1.0
    pre = {"d": b["d"][:i], "adj": [x * k for x in b["adj"][:i]], "c": [x * k for x in b["c"][:i]],
           "div": [(d, a * k) for d, a in b["div"] if d < cut]}
    if s:
        for key in ("d", "adj", "c"):
            pre[key] = pre[key] + s[key]
        pre["div"] = pre["div"] + list(s["div"])
    series[paper.PARK_CASH] = pre


def needed_tickers(periods):
    """재생에 필요한 모든 티커: 각 분기의 S2, S5, S6 후보와 엔진이 담을 수 있는 ETF, 방어자산, 비상금."""
    out = set(paper.ETFS) | set(paper.HEDGES) | {paper.BENCH, paper.PARK_CASH, "BIL"}
    for p in periods:
        for name, rr in p["rules"].items():
            if name.startswith(("S2", "S5", "S6")):
                out |= set(rr.get("picks", []))
    return out


def _with_empty_rules(p):
    """그 분기에 후보가 없어 규칙 항목이 빠진 경우(라이브에서는 생기지 않는다) 빈 후보로 채운다."""
    rules = dict(p["rules"])
    for k in ("S2", "S5", "S6"):
        if not any(n.startswith(k) for n in rules):
            rules[f"{k} (후보 없음)"] = {"n": 0, "ret": None, "picks": []}
    return {**p, "rules": rules}


def _quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


def max_drawdown(vals):
    peak, mdd = float("-inf"), 0.0
    for v in vals:
        peak = max(peak, v)
        if peak > 0:
            mdd = min(mdd, v / peak - 1)
    return mdd


def cagr(first, last, d0, d1):
    yrs = (datetime.fromisoformat(d1) - datetime.fromisoformat(d0)).days / 365.25
    return (last / first) ** (1 / yrs) - 1 if yrs > 0 and first > 0 and last > 0 else None


def simulate(periods, series, start=START_DAY, modes=MODES):
    """반환: {"days": [...], "equity": {mode: [...]}, "voo": [...], "ledgers": {...}, "monthly": [...]}"""
    bench = series[paper.BENCH]
    periods = [_with_empty_rules(p) for p in periods]
    pdates = [p["date"] for p in periods]
    ledgers, eq, monthly, days, voo = {}, {m: [] for m in modes}, [], [], []
    voo0, last_month = None, None
    inputs_cache = {}
    for d in [x for x in bench["d"] if x >= start]:
        pi = bisect_right(pdates, d) - 1
        if pi < 0:
            continue
        last = periods[pi]
        try:
            held = set()
            for lg in ledgers.values():
                held |= set(lg["positions"])
            need = set(paper.ETFS) | set(paper.HEDGES) | {paper.BENCH, paper.PARK_CASH} | held
            for n, rr in last["rules"].items():
                if n.startswith(("S2", "S5", "S6")):
                    need |= set(rr.get("picks", []))
            closes, prices = {}, {}
            lim = (datetime.fromisoformat(d) - timedelta(days=STALE_DAYS)).date().isoformat()
            for t in need:
                s = series.get(t)
                if not s:
                    continue
                i = bisect_right(s["d"], d)
                if i == 0:
                    continue
                prices[t] = s["c"][i - 1]   # 거래가 끝난 종목은 마지막 종가로 평가(상장폐지 후 처분 가정이 아니라 마지막 가격 고정)
                if s["d"][i - 1] >= lim:
                    closes[t] = s["c"][max(0, i - 260):i]
            if paper.BENCH not in prices:
                continue
            inp = _quiet(paper.account_inputs, last, closes, set())
            now = datetime.fromisoformat(d).replace(hour=15, minute=30, tzinfo=timezone.utc)
            dvs = {}
            for t in held | {paper.BENCH}:
                s = series.get(t)
                if s:
                    dvs[t] = [(dd, a) for dd, a in s["div"] if dd <= d]
            for m in modes:
                if m not in ledgers:
                    ledgers[m] = paper.new_ledger(d, prices, None)
                lg = ledgers[m]
                i_m = inp[m]
                _quiet(paper.advance_account, lg, m, i_m["picks"], prices, i_m["timing"], d, now, None, True,
                       etf=i_m["etf"], notes=i_m["notes"], divs=dvs, dets=i_m["dets"])
                lg["report_queue"] = []
                eq[m].append(paper.equity(lg, prices))
            vi = bisect_right(bench["d"], d) - 1
            voo0 = voo0 if voo0 is not None else bench["adj"][vi]
            voo.append(paper.START_CASH * bench["adj"][vi] / voo0)
            days.append(d)
            if d[:7] != last_month:
                last_month = d[:7]
                monthly.append({"date": d, "voo": round(voo[-1], 2),
                                **{m: {"eq": round(eq[m][-1], 2), "n": len([1 for q in ledgers[m]["positions"].values() if q.get("kind") != "etf"]),
                                       "cash": round(ledgers[m].get("cash", 0.0) / eq[m][-1], 3) if eq[m][-1] else None} for m in modes}})
        except Exception as ex:   # 하루가 터져도 전체를 버리지 않는다. 몇 번 터졌는지는 결과에 남긴다
            monthly.append({"date": d, "error": f"{type(ex).__name__}: {ex}"[:160]})
            continue
    return {"days": days, "equity": eq, "voo": voo, "ledgers": ledgers, "monthly": monthly}


def yearly_returns(days, vals):
    """달력 연도별 수익률. 첫 해는 시작값 기준, 마지막 해는 마지막 날까지(덜 찬 해)."""
    out, prev, last_year = {}, vals[0], None
    for d, v in zip(days, vals):
        y = d[:4]
        if last_year is not None and y != last_year:
            out[last_year] = prev_close / prev - 1
            prev = prev_close
        prev_close, last_year = v, y
    if last_year is not None and prev > 0:
        out[last_year] = prev_close / prev - 1
    return out


def summarize(res):
    days, voo = res["days"], res["voo"]
    out = {"start": days[0] if days else None, "end": days[-1] if days else None, "errors": sum(1 for m in res["monthly"] if "error" in m), "accounts": {}}
    if not days:
        return out
    for m, e in res["equity"].items():
        lg = res["ledgers"][m]
        k = bisect_right(days, SPLIT)
        row = {"final": round(e[-1], 2), "voo_final": round(voo[-1], 2),
               "cagr": cagr(e[0], e[-1], days[0], days[-1]), "voo_cagr": cagr(voo[0], voo[-1], days[0], days[-1]),
               "mdd": max_drawdown(e), "voo_mdd": max_drawdown(voo),
               "trades": len(lg["trades"]), "buys": sum(1 for t in lg["trades"] if t.get("side") == "BUY"), "sells": sum(1 for t in lg["trades"] if t.get("side") == "SELL")}
        if 0 < k < len(days):
            row["cagr_before"], row["voo_cagr_before"] = cagr(e[0], e[k - 1], days[0], days[k - 1]), cagr(voo[0], voo[k - 1], days[0], days[k - 1])
            row["cagr_after"], row["voo_cagr_after"] = cagr(e[k - 1], e[-1], days[k - 1], days[-1]), cagr(voo[k - 1], voo[-1], days[k - 1], days[-1])
        nonstock = set(paper.ETFS) | set(paper.HEDGES) | {paper.PARK_CASH}
        sells = [t for t in lg["trades"] if t.get("side") == "SELL"]
        why = {}
        for t in sells:
            r = t.get("reason", "")
            k = ("선정 탈락" if "연속 탈락" in r else "강제(ROIC 못 믿음)" if ("신뢰" in r or "강제" in r) else "파킹 되돌림" if "파킹" in r else "비상금/ETF/방어자산" if t["ticker"] in nonstock else "기타")
            why[k] = why.get(k, 0) + 1
        held_days = sorted(c["days"] for c in lg["closed"] if c["ticker"] not in nonstock)
        row["stock_buys"] = sum(1 for t in lg["trades"] if t.get("side") == "BUY" and t["ticker"] not in nonstock)
        row["stock_sells"] = sum(1 for t in sells if t["ticker"] not in nonstock)
        row["sell_reasons"] = why
        row["by_year"], row["voo_by_year"] = yearly_returns(days, e), yearly_returns(days, voo)
        row["closed_stock"] = len(held_days)
        row["quick_roundtrips"] = sum(1 for c in lg["closed"] if c["ticker"] not in nonstock and c["days"] <= 5)   # 5일 안에 사고판 왕복(0이어야 정상)
        row["median_hold_days"] = held_days[len(held_days) // 2] if held_days else None
        out["accounts"][m] = row
    return out


# 사전 등록(결과를 보기 전에 고정): 필터를 단계적으로만 푼다. (이름, 근거 충족 최소 점수, FCF 수익률 하한). 하한 -1은 값만 있으면 통과.
# 5개 전부를 보고하고 최고만 고르지 않는다. 푸는 방향으로 수익이 일관되게 달라지는지 본다.
# 한계: 버핏 계좌 후보(S5, S6)는 스크린이 이미 FCF 6% 기준으로 뽑아 둬서 이 변형으로는 거의 안 바뀐다. 의미 있는 건 기본, 타이밍 계좌다.
FILTER_VARIANTS = [("A 현재(점수 3/5, FCF 6%)", 3, 0.06), ("B FCF 하한만 4%", 3, 0.04), ("C 점수 3/5만(FCF 하한 없음)", 3, -1.0),
                   ("D 점수 2/5만", 2, -1.0), ("E 점수 필터 전부 끔(ROIC 신뢰 필터만)", 0, -1.0)]


# 버핏 계좌 사전 등록 변형(기본, 타이밍 계좌는 라이브와 같은 D 설정으로 고정하고 버핏 계좌만 본다). (이름, 살 수 있는 ETF, ETF 눌림 기준, 5/5 종목 FCF 하한)
BUFFETT_VARIANTS = [("B0 지금(VOO만 -20%, FCF 6%)", ("VOO",), 0.20, None),
                    ("B1 이전(ETF 전부 -10%, FCF 6%)", None, 0.10, None),
                    ("B2 지금 + 5/5는 FCF 4%", ("VOO",), 0.20, 0.04),
                    ("B3 VOO만 -10%", ("VOO",), 0.10, None),
                    ("B4 VOO -10% + 5/5는 FCF 4%", ("VOO",), 0.10, 0.04)]


# 국채 세트: 버크셔는 쓸 데 없는 현금을 전부 단기 국채에 둔다. 버핏 계좌도 쉬는 현금을 전부 SGOV(2020년 전은 BIL 이어붙임)에 두는 설정을 본다.
# (이름, 살 수 있는 ETF, ETF 눌림 기준, 5/5 종목 FCF 하한, 비상금(국채) 비중 한도)
TBILL_VARIANTS = [("T0 비상금 10%(지금)", ("VOO",), 0.20, None, 0.10),
                  ("T1 쉬는 현금 전부 국채", ("VOO",), 0.20, None, 1.0),
                  ("T2 T1 + VOO -10%", ("VOO",), 0.10, None, 1.0),
                  ("T3 T1 + 5/5는 FCF 4%", ("VOO",), 0.20, 0.04, 1.0),
                  ("T4 T1 + VOO -10% + 5/5는 FCF 4%", ("VOO",), 0.10, 0.04, 1.0)]


# 매도 세트(사전등록, 결과 보기 전): 버핏은 사업이 나빠졌을 때만 판다. 동결한 나머지 설정(VOO -10%, 쉬는 현금 전부 SGOV)은 그대로.
# (이름, 매도 방식, 물타기 중단 하락폭)
SELL_VARIANTS = [("U0 예전: 60거래일 탈락 매도 + 20% 넘게 빠지면 물타기 중단", None, 0.20),
                 ("U1 사업 악화(느슨한 기준) 때만 매도 + 물타기 제한 없음", "loose", None),
                 ("U2 점수표 탈락(엄격한 기준) 때만 매도 + 물타기 제한 없음", "strict", None),
                 ("U3 사업 악화(느슨) 때만 매도 + 20% 넘게 빠지면 물타기 중단", "loose", 0.20)]


SWAP_VARIANTS = [("S0 교체 없음", False), ("S1 더 좋은 기회로 교체(보유 FCF 6% 미만, 후보 만점에 두 배 이상, 최소 10%)", True)]


def run_swap_variants(periods, series):
    keep = (paper.CONV_MIN, screen.MIN_FCFY, paper.BUFFETT_SWAP)
    out = []
    try:
        paper.CONV_MIN, screen.MIN_FCFY = 3, 0.06
        for name, on in SWAP_VARIANTS:
            paper.BUFFETT_SWAP = on
            res = simulate(periods, series, modes=("buffett",))
            summ = summarize(res)
            summ["name"] = name
            rows = [x for x in res["monthly"] if "error" not in x]
            summ["avg"] = {"buffett": {"cash": round(sum(x["buffett"]["cash"] for x in rows if x["buffett"]["cash"] is not None) / max(1, len(rows)), 3),
                                       "n": round(sum(x["buffett"]["n"] for x in rows) / max(1, len(rows)), 1)}}
            out.append(summ)
    finally:
        paper.CONV_MIN, screen.MIN_FCFY, paper.BUFFETT_SWAP = keep
    return out


def run_sell_variants(periods, series):
    keep = (paper.CONV_MIN, screen.MIN_FCFY, paper.BROKEN_SELL, paper.BUFFETT_ADD_DD)
    out = []
    try:
        paper.CONV_MIN, screen.MIN_FCFY = 3, 0.06
        for name, mode, dd in SELL_VARIANTS:
            paper.BROKEN_SELL, paper.BUFFETT_ADD_DD = mode, dd
            res = simulate(periods, series, modes=("buffett",))
            summ = summarize(res)
            summ["name"] = name
            rows = [x for x in res["monthly"] if "error" not in x]
            summ["avg"] = {"buffett": {"cash": round(sum(x["buffett"]["cash"] for x in rows if x["buffett"]["cash"] is not None) / max(1, len(rows)), 3),
                                       "n": round(sum(x["buffett"]["n"] for x in rows) / max(1, len(rows)), 1)}}
            out.append(summ)
    finally:
        paper.CONV_MIN, screen.MIN_FCFY, paper.BROKEN_SELL, paper.BUFFETT_ADD_DD = keep
    return out


def run_buffett_variants(periods, series, tbill=False):
    keep = (paper.CONV_MIN, screen.MIN_FCFY, paper.BUFFETT_ETFS, paper.BUFFETT_ETF_DIP, paper.BUFFETT_TOP_FCFY, paper.DRY_POWDER)
    out = []
    try:
        paper.CONV_MIN, screen.MIN_FCFY = 3, 0.06   # 버핏 계좌 자체는 3/5, 6%를 쓴다. 기본, 타이밍은 account_inputs에서 LOOSE_*를 따로 쓴다
        rows_v = TBILL_VARIANTS if tbill else [(n, a, b, c, paper.DRY_POWDER) for n, a, b, c in BUFFETT_VARIANTS]
        for name, etfs, dip, top, dry in rows_v:
            paper.BUFFETT_ETFS = tuple(paper.ETFS) if etfs is None else etfs
            paper.BUFFETT_ETF_DIP, paper.BUFFETT_TOP_FCFY, paper.DRY_POWDER = dip, top, dry
            res = simulate(periods, series, modes=("buffett",))
            summ = summarize(res)
            summ["name"] = name
            rows = [x for x in res["monthly"] if "error" not in x]
            summ["avg"] = {"buffett": {"cash": round(sum(x["buffett"]["cash"] for x in rows if x["buffett"]["cash"] is not None) / max(1, len(rows)), 3),
                                       "n": round(sum(x["buffett"]["n"] for x in rows) / max(1, len(rows)), 1)}}
            out.append(summ)
    finally:
        paper.CONV_MIN, screen.MIN_FCFY, paper.BUFFETT_ETFS, paper.BUFFETT_ETF_DIP, paper.BUFFETT_TOP_FCFY, paper.DRY_POWDER = keep
    return out


def run_variants(periods, series, variants=FILTER_VARIANTS):
    only = os.environ.get("ENGINEBT_ONLY", "").strip()   # 예: "D"면 이름이 D로 시작하는 변형만(시간 절약)
    if only:
        variants = [v for v in variants if v[0].startswith(tuple(only.split(",")))]
    keep = (paper.CONV_MIN, screen.MIN_FCFY)
    out = []
    try:
        for name, cmin, fy in variants:
            paper.CONV_MIN, screen.MIN_FCFY = cmin, fy
            res = simulate(periods, series)
            summ = summarize(res)
            summ["name"] = name
            summ["avg"] = {m: {"cash": round(sum(x[m]["cash"] for x in res["monthly"] if "error" not in x and x[m]["cash"] is not None) / max(1, sum(1 for x in res["monthly"] if "error" not in x)), 3),
                               "n": round(sum(x[m]["n"] for x in res["monthly"] if "error" not in x) / max(1, sum(1 for x in res["monthly"] if "error" not in x)), 1)} for m in MODES}
            out.append(summ)
    finally:
        paper.CONV_MIN, screen.MIN_FCFY = keep
    return out


# 사전 등록(결과를 보기 전에 고정): 사용자 요청(2026-11-25)으로 문턱을 위아래로 움직여 본다. 선택은 2023 전(탐색)에서 하고 2023 후(검증)에서 확인한다.
# (이름, 기본/타이밍 근거 충족 최소 점수, 버핏 근거 충족 최소 점수, 기본/타이밍 FCF 하한, 버핏 FCF 하한). 버핏 후보 목록(S5, S6)은 스크린이 미리 만든 그대로라 FCF 하한은 S5 후보에만 영향이 있다.
GATE_VARIANTS = [("G0 지금(기본/타이밍 2/5, 버핏 3/5, 버핏 FCF 6%)", 2, 3, -1.0, 0.06),
                 ("G1 기본/타이밍 1/5", 1, 3, -1.0, 0.06), ("G2 기본/타이밍 3/5", 3, 3, -1.0, 0.06),
                 ("G3 기본/타이밍 4/5", 4, 3, -1.0, 0.06), ("G4 기본/타이밍 5/5", 5, 3, -1.0, 0.06),
                 ("G5 버핏 2/5", 2, 2, -1.0, 0.06), ("G6 버핏 4/5", 2, 4, -1.0, 0.06), ("G7 버핏 5/5", 2, 5, -1.0, 0.06),
                 ("G8 버핏 FCF 4%", 2, 3, -1.0, 0.04), ("G9 버핏 FCF 3%", 2, 3, -1.0, 0.03), ("G10 버핏 FCF 8%", 2, 3, -1.0, 0.08),
                 ("G11 기본/타이밍 3/5 + 버핏 4/5", 3, 4, -1.0, 0.06)]


def run_gate_variants(periods, series):
    only = os.environ.get("ENGINEBT_ONLY", "").strip()
    variants = [v for v in GATE_VARIANTS if not only or v[0].startswith(tuple(only.split(",")))]
    keep = (paper.LOOSE_CONV_MIN, paper.CONV_MIN, paper.LOOSE_FCFY, screen.MIN_FCFY)
    out = []
    try:
        for name, lc, bc, lf, bf in variants:
            paper.LOOSE_CONV_MIN, paper.CONV_MIN, paper.LOOSE_FCFY, screen.MIN_FCFY = lc, bc, lf, bf
            res = simulate(periods, series)
            summ = summarize(res)
            summ["name"] = name
            rows = [x for x in res["monthly"] if "error" not in x]
            summ["avg"] = {m: {"cash": round(sum(x[m]["cash"] for x in rows if x[m]["cash"] is not None) / max(1, len(rows)), 3),
                               "n": round(sum(x[m]["n"] for x in rows) / max(1, len(rows)), 1)} for m in MODES}
            out.append(summ)
    finally:
        paper.LOOSE_CONV_MIN, paper.CONV_MIN, paper.LOOSE_FCFY, screen.MIN_FCFY = keep
    return out


# 사전 등록(결과를 보기 전에 고정): 6개 체크 시험에서 가격 쪽은 FCF 수익률이 아니라 52주 고점 대비 낙폭만 갈렸다. 그 낙폭을 새 매수 문으로 넣으면 엔진 전체 결과가 나아지는지 본다.
# 채택 규칙: 2023 전과 후 둘 다 지금(D0)보다 나아야 하고 낙폭(MDD)이 3%p 넘게 나빠지면 안 된다. (이름, 낙폭 문, 기본/타이밍 FCF 하한, 버핏 FCF 하한)
DIP_VARIANTS = [("D0 지금", None, -1.0, 0.06), ("D1 낙폭 10% 문 추가", 0.10, -1.0, 0.06), ("D2 낙폭 20% 문 추가", 0.20, -1.0, 0.06),
                ("D3 FCF 문 빼고 낙폭 20%(버핏은 S6 후보 FCF 6%가 미리 걸려 있어 S5에만 적용)", 0.20, -1.0, -1.0)]


def run_dip_variants(periods, series):
    keep = (paper.DIP_GATE, paper.LOOSE_FCFY, screen.MIN_FCFY)
    out = []
    try:
        for name, dip, lf, bf in DIP_VARIANTS:
            paper.DIP_GATE, paper.LOOSE_FCFY, screen.MIN_FCFY = dip, lf, bf
            res = simulate(periods, series)
            summ = summarize(res)
            summ["name"] = name
            rows = [x for x in res["monthly"] if "error" not in x]
            summ["avg"] = {m: {"cash": round(sum(x[m]["cash"] for x in rows if x[m]["cash"] is not None) / max(1, len(rows)), 3),
                               "n": round(sum(x[m]["n"] for x in rows) / max(1, len(rows)), 1)} for m in MODES}
            out.append(summ)
    finally:
        paper.DIP_GATE, paper.LOOSE_FCFY, screen.MIN_FCFY = keep
    return out


def main(data_dir):
    base = Path(data_dir)
    src = base / "out" / "screen_sp500_pit.json"
    scr = json.loads(src.read_text(encoding="utf-8"))
    periods = scr["periods"]
    series = load_series(needed_tickers(periods))
    splice_tbill(series)
    print(f"[enginebt] 가격 받은 티커 {len(series)}개, 분기 {len(periods)}개")
    if paper.BENCH not in series:
        raise RuntimeError("VOO 가격을 못 받음")
    sel = os.environ.get("ENGINEBT_SET", "").strip()
    if sel == "swap":
        variants = run_swap_variants(periods, series)
    elif sel == "dip":
        variants = run_dip_variants(periods, series)
    elif sel == "gate":
        variants = run_gate_variants(periods, series)
    elif sel == "sell":
        variants = run_sell_variants(periods, series)
    elif sel in ("buffett", "tbill"):
        variants = run_buffett_variants(periods, series, tbill=(sel == "tbill"))
    else:
        variants = run_variants(periods, series)
    (base / "out").mkdir(parents=True, exist_ok=True)
    (base / "out" / ({"buffett": "engine_backtest_buffett.json", "tbill": "engine_backtest_tbill.json", "sell": "engine_backtest_sell.json", "swap": "engine_backtest_swap.json", "gate": "engine_backtest_gate.json", "dip": "engine_backtest_dip.json"}.get(os.environ.get("ENGINEBT_SET", "").strip(), "engine_backtest_variants.json"))).write_text(json.dumps({"variants": variants, "note": __doc__}, ensure_ascii=False, indent=1), encoding="utf-8")
    f = lambda x: "-" if x is None else f"{x * 100:.1f}%"
    lines = []
    for v in variants:
        lines.append(f"[{v['name']}] {v['start']} ~ {v['end']}, 오류 {v['errors']}번")
        for m, r in v["accounts"].items():
            lines.append(f"  {m} 주식 매수 {r['stock_buys']} 매도 {r['stock_sells']}(청산 {r['closed_stock']}건, 보유 중앙값 {r['median_hold_days']}일) 매도 사유 {r['sell_reasons']}, 5일 내 왕복 {r['quick_roundtrips']}")
            lines.append(f"  {m}: 연 {f(r['cagr'])} (VOO {f(r['voo_cagr'])}) | 2023 전 {f(r.get('cagr_before'))} vs {f(r.get('voo_cagr_before'))} | 후 {f(r.get('cagr_after'))} vs {f(r.get('voo_cagr_after'))} | 낙폭 {f(r['mdd'])} | 평균 현금 {f(v['avg'][m]['cash'])}, 종목 {v['avg'][m]['n']} | 매수 {r['buys']} 매도 {r['sells']}")
            lines.append(f"  {m} 연도별: " + ", ".join(f"{y} {r['by_year'][y] * 100:+.1f}%(VOO {r['voo_by_year'].get(y, 0) * 100:+.1f}%)" for y in sorted(r.get("by_year", {}))))
    return lines
