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


def test_price_report_buckets_by_period_rank():
    ok = dict(fcfy=.07, de=.5, revcagr3=.1, opm_chg3=.01, roic5min=.15)
    names = [f"T{i}" for i in range(25)]
    periods = [{"date": f"{y}-{m:02d}-01", "health": {n: dict(ok, fcfy=0.01 + i * 0.004) for i, n in enumerate(names)}}
               for y in range(2012, 2014) for m in (1, 7)]
    series = {"VOO": _mk(.0003)}
    series.update({n: _mk(.0001 + i * .00004) for i, n in enumerate(names)})   # 값이 높을수록 더 오르게 만든 가짜 시세
    rows = gradetest.collect_rows(periods, series)
    out = "\n".join(gradetest.price_report(rows))
    assert "FCF 수익률" in out and "5분위" in out
    assert rows and set(rows[0]["feats"]) >= {"mom", "dd", "ma", "fcfy"}


def test_six_report_scores_price_agreement():
    ok = dict(fcfy=.07, de=.5, revcagr3=.1, opm_chg3=.01, roic5min=.15)
    periods = [{"date": f"{y}-{m:02d}-01", "health": {"A": ok, "B": dict(ok, fcfy=.02)}} for y in range(2012, 2015) for m in (1, 7)]
    rows = gradetest.collect_rows(periods, {"VOO": _mk(.0003), "A": _mk(.0006), "B": _mk(.0001)})
    assert all(r["feats"]["biz"] == 4 for r in rows)
    out = "\n".join(gradetest.six_report(rows))
    assert "총점 6/6" in out and "FCF 통과 x 낙폭" in out


def test_dip_gate_only_blocks_when_set_and_not_deep_enough():
    from moatradar import paper
    closes = {"A": [100.0] * 300 + [85.0], "B": [100.0] * 301}
    t = {"A": (True, ""), "B": (True, "")}
    assert paper.apply_dip_gate(dict(t), ["A", "B"], closes, None) == t          # 꺼져 있으면 그대로
    out = paper.apply_dip_gate(dict(t), ["A", "B"], closes, 0.10)
    assert out["A"][0] is True and out["B"][0] is False and "52주" in out["B"][1]
    assert paper.apply_dip_gate(dict(t), ["A"], closes, 0.20)["A"][0] is False   # -15%는 20% 문을 못 넘는다
