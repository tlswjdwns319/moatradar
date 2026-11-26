from moatradar.aiinvest import krverify as V


def test_title_flags_dedupe_corrections_and_keywords():
    rows = [{"report_nm": "유상증자결정"}, {"report_nm": "[기재정정]유상증자결정"}, {"report_nm": "주요사항보고서(전환사채권발행결정)"}, {"report_nm": "최대주주 변경"}, {"report_nm": "분기보고서"}]
    red, watch = V.title_flags(rows)
    assert red == {"유상증자": 2, "전환사채": 1} and watch == {"최대주주변경": 1}      # 정정 문구는 지우지만 건수는 센다(보수적)


def test_quarter_trend_cumulative_and_fallback():
    rows = [{"sj_div": "IS", "account_nm": "매출액", "thstrm_amount": "10", "thstrm_add_amount": "300", "frmtrm_add_amount": "200"},
            {"sj_div": "IS", "account_nm": "영업이익", "thstrm_amount": "1", "frmtrm_amount": "2", "thstrm_add_amount": "-", "frmtrm_add_amount": "-"}]
    q = V.quarter_trend(rows)
    assert round(q["rev_yoy"], 2) == 0.5 and q["op_yoy"] == -0.5                      # 누적이 없으면 분기 값으로 대체
    assert V.quarter_trend([])["rev_yoy"] is None


def test_judge_rejects_on_risk_trend_size_and_unknowns():
    good = {"fcf_yield": 0.08, "liquid": True, "mcap": 5000e8, "ret_12m": -0.3}
    ok = V.judge(good, {}, {}, {"rev_yoy": 0.2, "op_yoy": 0.3})
    assert ok["pass"] and ok["why_not"] == []
    assert not V.judge(good, {"유상증자": 1}, {}, {"rev_yoy": 0.2, "op_yoy": 0.3})["pass"]
    assert not V.judge(good, {}, {}, {"rev_yoy": 0.2, "op_yoy": -0.1})["pass"]
    assert not V.judge(good, {}, {}, {"rev_yoy": None, "op_yoy": None})["pass"]        # 확인 불가는 통과가 아니다
    assert not V.judge(dict(good, mcap=1000e8), {}, {}, {"rev_yoy": 0.2, "op_yoy": 0.3})["pass"]
    assert not V.judge(dict(good, data_suspect=True), {}, {}, {"rev_yoy": 0.2, "op_yoy": 0.3})["pass"]
    assert not V.judge(dict(good, fcf_yield=0.01), {}, {}, {"rev_yoy": 0.2, "op_yoy": 0.3})["pass"]
    assert V.judge(dict(good, ret_12m=1.5), {}, {"합병": 1}, {"rev_yoy": 0.2, "op_yoy": 0.3})["notes"]
