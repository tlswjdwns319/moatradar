from datetime import date, timedelta

from moatradar import gradetest


def _mk(g):
    d0, d, a, v = date(2010, 12, 1), [], [], 100.0
    for i in range(6200):
        x = d0 + timedelta(days=i)
        if x.weekday() < 5:
            v *= 1 + g
            d.append(x.isoformat())
            a.append(v)
    return {"d": d, "adj": a, "c": a, "div": []}


def test_grade_forward_returns_split_by_grade():
    ok = dict(fcfy=.07, de=.5, revcagr3=.1, opm_chg3=.01, roic5min=.15)
    periods = [{"date": f"{y}-{m:02d}-01", "health": {"A": ok, "B": dict(ok, fcfy=.02), "C": dict(ok, fcfy=None)}}
               for y in range(2012, 2015) for m in (1, 7)]
    rows = gradetest.collect_rows(periods, {"VOO": _mk(.0003), "A": _mk(.0006), "B": _mk(.0001)})
    assert {r["t"] for r in rows} == {"A", "B"}            # 값이 빠진 C는 제외
    s = gradetest.summarize(rows, 365)
    assert s["by_grade"]["A+"]["ex_avg"] > 0 > s["by_grade"]["A0"]["ex_avg"]
    assert s["score4_fail"]["fcfy"]["n"] == s["by_grade"]["A0"]["n"]
    assert any("A+" in line for line in gradetest.format_report(rows))
