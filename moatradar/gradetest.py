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


def price_feats(s, d):
    """분기 시작일 기준 가격 지표 3개(그날까지의 가격만 쓴다): 12-1개월 모멘텀, 52주 고점 대비, 200일선 대비."""
    i = bisect_right(s["d"], d) - 1
    if i < 260:
        return None
    a = s["adj"]
    j = bisect_right(s["d"], _add(d, -30)) - 1
    k = bisect_right(s["d"], _add(d, -365)) - 1
    if j < 0 or k < 0 or a[k] <= 0:
        return None
    return {"mom": a[j] / a[k] - 1, "dd": a[i] / max(a[i - 251:i + 1]) - 1, "ma": a[i] / (sum(a[i - 199:i + 1]) / 200) - 1}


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
            feats = price_feats(s, d)
            for hz in horizons:
                e = _add(d, hz)
                p1 = _px(s, e)
                v0, v1 = (_px(voo, d), _px(voo, e)) if voo else (None, None)
                if p1 and v0 and v1:
                    rets[hz] = (p1 / p0 - 1, v1 / v0 - 1)
            if rets:
                rows.append({"date": d, "t": t, "grade": g["grade"], "score": g["score"],
                             "fail": [c["key"] for c in g["checks"] if not c["passed"]], "rets": rets,
                             "feats": dict(feats or {}, fcfy=h["fcfy"], biz=g["score"] - (1 if "fcfy" not in [c["key"] for c in g["checks"] if not c["passed"]] else 0))})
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


def price_report(rows, hzs=(91, 365), nb=5):
    """가격 지표 후보를 분기마다 종목끼리 순위를 매겨 5분위로 나눈 뒤 분위별 이후 수익률(VOO 대비)을 본다. 어느 쪽이 좋은지(낮은 값, 높은 값)는 결과로 본다."""
    names = {"fcfy": "FCF 수익률(높을수록 쌈)", "mom": "12-1개월 모멘텀", "dd": "52주 고점 대비(낮을수록 많이 빠짐)", "ma": "200일선 대비"}
    by_date = {}
    for r in rows:
        by_date.setdefault(r["date"], []).append(r)
    L = ["== 가격 지표 5분위(1분위=값 낮음, 5분위=값 높음), 같은 분기 종목끼리 순위, 사업 4개 체크 통과 수 무관 =="]
    for hz in hzs:
        L.append(f"-- 이후 {hz}일, VOO 대비 평균/중앙 %p, 이긴 비율 (전체 | 2023 전 | 2023 후) --")
        for f, nm in names.items():
            bk = {q: {"all": [], "pre": [], "post": []} for q in range(nb)}
            for d, rs in by_date.items():
                rs = [r for r in rs if hz in r["rets"] and r["feats"].get(f) is not None]
                if len(rs) < 20:
                    continue
                rs.sort(key=lambda r: r["feats"][f])
                for i, r in enumerate(rs):
                    q = min(nb - 1, i * nb // len(rs))
                    for key in ("all", "pre" if d < SPLIT else "post"):
                        bk[q][key].append(r["rets"][hz])
            L.append(nm)
            for q in range(nb):
                cells = []
                for key in ("all", "pre", "post"):
                    v = _stat(bk[q][key])
                    cells.append("-" if not v else f"{v['ex_avg'] * 100:+5.1f}/{v['ex_med'] * 100:+5.1f} {v['win'] * 100:3.0f}%")
                L.append(f"  {q + 1}분위: " + " | ".join(cells))
    return L


def six_report(rows, hzs=(91, 365), dips=(0.10, 0.20)):
    """6개 체크 시험(사전등록): 사업 4개(부채, 성장, 이익률, 5년 최저 ROIC) + 가격 2개(FCF 수익률 6% 이상, 52주 고점 대비 dip 이상 빠짐).
    가격 2개는 합의 점수: 둘 다 통과 2점, 하나만 1점, 둘 다 탈락 0점. 총점 0~6별, 가격 2x2별 수익률을 본다."""
    L = []
    for dip in dips:
        for hz in hzs:
            def pick(f):
                return [r["rets"][hz] for r in rows if hz in r["rets"] and r["feats"].get("dd") is not None and f(r)]
            def ps(r):
                return (r["feats"]["fcfy"] >= 0.06) + (r["feats"]["dd"] <= -dip)
            L.append(f"== 6개 체크, 52주 고점 대비 {dip * 100:.0f}% 이상 빠짐, 이후 {hz}일 (VOO 대비) ==")
            for tot in range(6, -1, -1):
                L.append(f"총점 {tot}/6: " + _f(_stat(pick(lambda r, t=tot: r["feats"]["biz"] + ps(r) == t))))
            for a in (True, False):
                for b in (True, False):
                    L.append(f"FCF {'통과' if a else '탈락'} x 낙폭 {'통과' if b else '탈락'}: " + _f(_stat(pick(lambda r, a=a, b=b: (r["feats"]["fcfy"] >= 0.06) == a and (r["feats"]["dd"] <= -dip) == b))))
            for ph, nm in (("pre", "2023 전"), ("post", "2023 후")):
                for tot in (6, 5, 4, 0, 1, 2):
                    L.append(f"{nm} 총점 {tot}/6: " + _f(_stat(pick(lambda r, t=tot, ph=ph: (r["date"] < SPLIT) == (ph == "pre") and r["feats"]["biz"] + ps(r) == t))))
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
    for line in six_report(rows) + price_report(rows):
        print(line)
    return 0
