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


def needed_tickers(periods):
    """재생에 필요한 모든 티커: 각 분기의 S2, S5, S6 후보와 엔진이 담을 수 있는 ETF, 방어자산, 비상금."""
    out = set(paper.ETFS) | set(paper.HEDGES) | {paper.BENCH, paper.PARK_CASH}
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
        out["accounts"][m] = row
    return out


def main(data_dir):
    base = Path(data_dir)
    src = base / "out" / "screen_sp500_pit.json"
    scr = json.loads(src.read_text(encoding="utf-8"))
    periods = scr["periods"]
    series = load_series(needed_tickers(periods))
    print(f"[enginebt] 가격 받은 티커 {len(series)}개, 분기 {len(periods)}개")
    if paper.BENCH not in series:
        raise RuntimeError("VOO 가격을 못 받음")
    res = simulate(periods, series)
    summ = summarize(res)
    (base / "out").mkdir(parents=True, exist_ok=True)
    (base / "out" / "engine_backtest.json").write_text(json.dumps({"summary": summ, "monthly": res["monthly"], "note": __doc__}, ensure_ascii=False, indent=1), encoding="utf-8")
    f = lambda x: "-" if x is None else f"{x * 100:.1f}%"
    lines = [f"엔진 재생 {summ['start']} ~ {summ['end']}, 오류 난 날 {summ['errors']}번"]
    for m, r in summ["accounts"].items():
        lines.append(f"{m}: 연 {f(r['cagr'])} (VOO {f(r['voo_cagr'])}) | 2023 전 {f(r.get('cagr_before'))} vs {f(r.get('voo_cagr_before'))} | 2023 후 {f(r.get('cagr_after'))} vs {f(r.get('voo_cagr_after'))} | 최대낙폭 {f(r['mdd'])} (VOO {f(r['voo_mdd'])}) | 매수 {r['buys']} 매도 {r['sells']}")
    return lines
