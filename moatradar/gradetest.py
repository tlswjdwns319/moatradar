"""매수등급(5개 체크) 검증: 분기 시작일의 등급별로 그 뒤 3개월, 12개월 수익률이 정말 등급 순서대로인지 본다.
룰은 안 바꾸고 읽기만 한다. 가격은 Yahoo(Actions에서만 받아짐). 가격이 없는 종목(상장폐지 등)은 빠지므로 생존편향이 남는다."""
import json
import statistics as st
from bisect import bisect_right
from datetime import datetime, timedelta
from pathlib import Path

from . import enginebt, paper

KEYS = ("fcfy", "de", "revcagr3", "opm_chg3", "roic5min")
SPLIT = "2023-01-01"


def _px(s, d, stale=10):
    i = bisect_right(s["d"], d) - 1
    if i < 0:
        return None
    lim = (datetime.fromisoformat(d) - timedelta(days=stale)).date().isoformat()
    return s["adj"][i] if s["d"][i] >= lim else None


def _add(date, days):
    return (datetime.fromisoformat(date) + timedelta(days=days)).date().isoformat()


def collect_rows(periods, series, horizons=(91, 365)):
    """분기마다 모든 종목: (날짜, 티커, 등급, 점수, 탈락 체크 목록, 수익률{h})."""
    voo = series.get(paper.BENCH)
    rows = []
    for p in periods:
        d = p["date"]
        if d < enginebt.START_DAY:
            continue
        for t, h in (p.get("health") or {}).items():
            if any(not isinstance(h.get(k), (int, float)) or isinstance(h.get(k), bool) for k in KEYS):
                continue                      # 5개 값이 다 있는 종목만(깨끗하게 비교)
            g = paper.grade_detail(h)
            s = series.get(t)
            if not g or not s:
                continue
            p0 = _px(s, d)
            if not p0:
                continue
            rets = {}
            for hz in horizons:
                e = _add(d, hz)
                p1 = _px(s, e)
                v0, v1 = (_px(voo, d), _px(voo, e)) if voo else (None, None)
                if p1 and v0 and v1:
                    rets[hz] = (p1 / p0 - 1, v1 / v0 - 1)
            if rets:
                rows.append({"date": d, "t": t, "grade": g["grade"], "score": g["score"],
                             "fail": [c["key"] for c in g["checks"] if not c["passed"]], "rets": rets})
    return rows


def _stat(vals):
    if not vals:
        return None
    ex = [a - b for a, b in vals]
    return {"n": len(vals), "avg": sum(a for a, _ in vals) / len(vals), "med": st.median(a for a, _ in vals),
            "ex_avg": sum(ex) / len(ex), "ex_med": st.median(ex), "win": sum(1 for x in ex if x > 0) / len(ex)}


def summarize(rows, hz):
    """등급별, 점수 4점 중 탈락 항목별, 체크 하나씩 통과 vs 탈락, 2023 전/후."""
    def pick(f):
        return [r["rets"][hz] for r in rows if hz in r["rets"] and f(r)]
    out = {"all": _stat(pick(lambda r: True))}
    out["by_grade"] = {g: _stat(pick(lambda r, g=g: r["grade"] == g)) for g in reversed(paper.GRADE_LEVELS)}
    out["score4_fail"] = {k: _stat(pick(lambda r, k=k: r["score"] == 4 and r["fail"] == [k])) for k in KEYS}
    out["check"] = {k: {"pass": _stat(pick(lambda r, k=k: k not in r["fail"])), "fail": _stat(pick(lambda r, k=k: k in r["fail"]))} for k in KEYS}
    out["by_grade_pre"] = {g: _stat(pick(lambda r, g=g: r["grade"] == g and r["date"] < SPLIT)) for g in reversed(paper.GRADE_LEVELS)}
    out["by_grade_post"] = {g: _stat(pick(lambda r, g=g: r["grade"] == g and r["date"] >= SPLIT)) for g in reversed(paper.GRADE_LEVELS)}
    return out


def _f(s):
    if not s:
        return "-"
    return f"n {s['n']:>5} | 평균 {s['avg'] * 100:+5.1f}% 중앙 {s['med'] * 100:+5.1f}% | VOO 대비 평균 {s['ex_avg'] * 100:+5.1f}%p 중앙 {s['ex_med'] * 100:+5.1f}%p 이긴 비율 {s['win'] * 100:4.0f}%"


def format_report(rows, hzs=(91, 365)):
    L = [f"[gradetest] 종목-분기 표본 {len(rows)}개 (5개 값이 다 있는 종목만, 가격 없는 종목 제외로 생존편향 남음)"]
    for hz in hzs:
        s = summarize(rows, hz)
        L.append(f"== 이후 {hz}일 수익률 (VOO 대비) ==")
        L.append("전체 " + _f(s["all"]))
        L.append("-- 등급별 --")
        L += [f"{g}: " + _f(v) for g, v in s["by_grade"].items()]
        L.append("-- 4점(A0) 중 탈락 항목별 (NVDA는 fcfy) --")
        L += [f"{k} 하나만 탈락: " + _f(v) for k, v in s["score4_fail"].items()]
        L.append("-- 체크 하나씩 통과 vs 탈락 --")
        for k, v in s["check"].items():
            L.append(f"{k} 통과: " + _f(v["pass"]))
            L.append(f"{k} 탈락: " + _f(v["fail"]))
        L.append("-- 등급별 2023 전 --")
        L += [f"{g}: " + _f(v) for g, v in s["by_grade_pre"].items()]
        L.append("-- 등급별 2023 후 --")
        L += [f"{g}: " + _f(v) for g, v in s["by_grade_post"].items()]
    return L


def main(data_dir):
    base = Path(data_dir)
    scr = json.loads((base / "out" / "screen_sp500_pit.json").read_text(encoding="utf-8"))
    periods = scr["periods"]
    tick = {paper.BENCH}
    for p in periods:
        if p["date"] >= enginebt.START_DAY:
            tick |= set((p.get("health") or {}))
    series = enginebt.load_series(tick)
    print(f"[gradetest] 가격 받은 티커 {len(series)}/{len(tick)}개, 분기 {len(periods)}개")
    rows = collect_rows(periods, series)
    for line in format_report(rows):
        print(line)
    return 0
