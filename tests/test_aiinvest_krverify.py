from moatradar.aiinvest import krverify as V


def test_title_flags_keep_raw_info_and_mark_corrections():
    rows = [{"rcept_no": "1", "report_nm": "유상증자결정", "rcept_dt": "20261101"}, {"rcept_no": "2", "report_nm": "[기재정정]유상증자결정", "rcept_dt": "20261102"},
            {"rcept_no": "3", "report_nm": "주요사항보고서(전환사채권발행결정)", "rcept_dt": "20261103"}, {"rcept_no": "4", "report_nm": "최대주주 변경", "rcept_dt": "20261104"}, {"rcept_no": "5", "report_nm": "분기보고서"}]
    red, watch = V.title_flags(rows)
    assert sorted(red) == ["ユ상증자".replace("ユ", "유"), "전환사채"] and len(red["유상증자"]) == 2
    assert red["유상증자"][1]["corrected"] is True and red["유상증자"][0]["rcept_no"] == "1" and watch["최대주주변경"][0]["rcept_dt"] == "20261104"


def test_quarter_trend_cumulative_and_quarter_only_is_not_comparable():
    rows = [{"sj_div": "IS", "account_nm": "매출액", "thstrm_amount": "10", "thstrm_add_amount": "300", "frmtrm_add_amount": "200", "rcept_no": "R1", "thstrm_nm": "제 10 기 3분기", "frmtrm_nm": "제 9 기 3분기"},
            {"sj_div": "IS", "account_nm": "영업이익", "thstrm_amount": "20", "thstrm_add_amount": "40", "frmtrm_add_amount": "50"}]
    q = V.quarter_trend(rows, report="11014", fs_div="CFS")
    assert round(q["rev_yoy"], 2) == 0.5 and round(q["op_yoy"], 2) == -0.2 and q["comparable"] and q["rcept_no"] == "R1" and q["report"] == "11014" and q["fs_div"] == "CFS" and q["period_cur"] == "제 10 기 3분기"
    only = V.quarter_trend([{"sj_div": "IS", "account_nm": "매출액", "thstrm_amount": "10", "frmtrm_amount": "5", "thstrm_add_amount": "-", "frmtrm_add_amount": "-"},
                            {"sj_div": "IS", "account_nm": "영업이익", "thstrm_amount": "2", "frmtrm_amount": "1", "thstrm_add_amount": "-", "frmtrm_add_amount": "-"}])
    assert only["rev_basis"] == "quarter_only" and only["comparable"] is False                 # 분기 단독 값으로 대체한 건 누적과 비교할 수 없다고 표시
    assert V.quarter_trend([])["rev_yoy"] is None


def test_judge_statuses():
    good = {"fcf_yield": 0.08, "liquid": True, "mcap": 5000e8, "ret_12m": -0.3}
    qok = {"rev_yoy": 0.2, "op_yoy": 0.3, "comparable": True}
    assert V.judge(good, {}, {}, qok)["status"] == "pass"
    hit = {"유상증자": [{"rcept_no": "1"}]}
    j = V.judge(good, hit, {}, qok)
    assert j["status"] == "review_required" and not j["pass"] and j["fails"] == []         # 키워드는 탈락이 아니라 원문 확인 대상
    assert V.judge(good, {}, {}, {"rev_yoy": None, "op_yoy": None})["status"] == "review_required"      # 확인 불가는 통과가 아니다
    assert V.judge(good, {}, {}, dict(qok, comparable=False))["status"] == "review_required"
    assert V.judge(good, {}, {}, dict(qok, op_yoy=-0.1))["status"] == "fail"
    assert V.judge(dict(good, mcap=1000e8), {}, {}, qok)["status"] == "fail"
    assert V.judge(dict(good, data_suspect=True), {}, {}, qok)["status"] == "fail"
    assert V.judge(dict(good, fcf_yield=0.01), {}, {}, qok)["status"] == "fail"
    assert V.judge(dict(good, ret_12m=1.5), {}, {"합병": [{}]}, qok)["notes"]
    assert V.judge(good, hit, {}, dict(qok, op_yoy=-0.1))["status"] == "fail"               # 수치 미달이 있으면 키워드와 무관하게 fail
