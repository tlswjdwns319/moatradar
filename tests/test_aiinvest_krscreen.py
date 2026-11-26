from moatradar.aiinvest import krscreen as K


def yrs(rev, op, cfo, capex, eq=1e12, debt=5e11):
    return {y: {"rev": r, "op": o, "cfo": cfo, "capex": capex, "equity": eq, "debt": debt, "cash": 1e10} for y, r, o in zip((2023, 2024, 2025), rev, op)}


def test_metrics_and_filters():
    good, _ = K.stage1_metrics(yrs((1e11, 1.3e11, 1.6e11), (5e9, 1e10, 2e10), 3e10, -1e10), "좋은회사")
    assert K.passes(good) and round(good["rev_cagr2"], 2) == 0.26 and good["fcf"] == 2e10
    assert K.stage1_metrics(yrs((1e11,) * 3, (5e9,) * 3, 3e10, -1e10), "KB금융")[1] == "금융업 등 제외"
    assert K.stage1_metrics({2025: {"rev": 1}}, "x")[1] == "연도 부족"
    assert K.stage1_metrics(yrs((1e9, 1e9, 1e9), (1e8,) * 3, 1e8, -1e7), "작은회사")[1] == "규모나 자본 기준 미달"
    shrink, _ = K.stage1_metrics(yrs((2e11, 1.8e11, 1.6e11), (2e10, 1e10, 5e9), 3e10, -1e10), "역성장")
    assert not K.passes(shrink)                                     # 역성장과 마진 악화는 거른다
    lever, _ = K.stage1_metrics(yrs((1e11, 1.3e11, 1.6e11), (5e9, 1e10, 2e10), 3e10, -1e10, eq=1e11, debt=5e11), "빚많은회사")
    assert not K.passes(lever)


def test_rank_and_stage2_with_failures():
    def row(c, g):
        r3 = 1e11 * (1 + g) ** 2                                    # 이익과 현금흐름도 매출 비율로 키워 마진은 같고 성장만 다르게 한다
        m, _ = K.stage1_metrics(yrs((1e11, 1e11 * (1 + g), r3), (5e9, 1e10 * (1 + g), 0.2 * r3), 0.3 * r3, -0.1 * r3), "회사")
        return {"code": c, "m": m}
    top = K.rank_candidates([row("000001", 0.2), row("000002", 0.4), {"code": "000003", "m": None}])
    assert [r["code"] for r in top] == ["000002", "000001"]
    out = K.stage2(top, lambda c, y: 1e7 if c == "000002" else (_ for _ in ()).throw(ValueError("x")),
                   lambda c: {"last_close": 10000.0, "ret_12m": 0.5, "ret_1m": -0.1, "avg_dollar_vol20": 1e9, "symbol": c + ".KS"})
    assert out[0]["mcap"] == 1e11 and round(out[0]["fcf_yield"], 3) == 0.392 and out[0]["liquid"] and out[1]["stage2_error"] == "ValueError"


def test_stage1_parallel_matches_serial():
    rows = [{"sj_div": "IS", "account_nm": "매출액", "thstrm_amount": "1", "frmtrm_amount": "1", "bfefrmtrm_amount": "1"}]
    f = lambda c, y, d: ("000", rows)
    a, b = {}, {}
    codes = [f"{i:06d}" for i in range(30)]
    K.run_stage1(codes, {}, f, a, 2025, workers=1)
    K.run_stage1(codes, {}, f, b, 2025, workers=6)
    assert a == b and len(b) == 30


def test_stage1_resumes_and_respects_budget():
    calls = []
    def fetch(c, y, div):
        calls.append((c, div))
        rows = [{"sj_div": "IS", "account_nm": "매출액", "thstrm_amount": "1", "frmtrm_amount": "1", "bfefrmtrm_amount": "1"}]
        return ("000", rows if div == "CFS" else [])
    state = {"000001": {"m": None, "err": "이미"}}
    t = iter(range(0, 100, 10))
    n = K.run_stage1(["000001", "000002", "000003", "000004"], {}, fetch, state, 2025, budget_s=15, now=lambda: next(t))
    assert n == 1 and "000002" in state and "000003" not in state and ("000001", "CFS") not in calls     # 이미 처리한 건 건너뛰고 예산이 끝나면 멈춘다
    st2 = {}
    K.run_stage1(["000009"], {}, lambda c, y, d: (_ for _ in ()).throw(TimeoutError()), st2, 2025)
    assert st2["000009"]["err"] == "TimeoutError"


def test_common_shares_variants_and_suspect_flag():
    import pytest
    assert K.common_shares([{"se": "보통주", "istc_totqy": "1,000", "tesstk_co": "100"}]) == 900
    assert K.common_shares([{"se": "우선주", "istc_totqy": "5", "tesstk_co": "0"}, {"se": "보통주식", "istc_totqy": "50", "tesstk_co": "-"}]) == 50
    assert K.common_shares([{"se": "합계", "istc_totqy": "70", "tesstk_co": "0"}]) == 70
    for bad in ([], [{"se": "우선주", "istc_totqy": "5"}], [{"se": "보통주", "istc_totqy": "10", "tesstk_co": "20"}]):
        with pytest.raises(ValueError):
            K.common_shares(bad)
    m, _ = K.stage1_metrics(yrs((1e11, 1.3e11, 1.6e11), (5e9, 1e10, 2e10), 3e10, -1e10), "회사")
    out = K.stage2([{"code": "1", "m": m}], lambda c, y: 1e3, lambda c: {"last_close": 100.0, "avg_dollar_vol20": 1e9})
    assert out[0]["data_suspect"] is True                              # 시총 10만원 대비 FCF 200억: 비정상


def test_pick_price_requires_equity_and_prefers_liquid_market():
    import pytest
    def fetch(sym):
        if sym == "204620.KS":
            return {"type": "MUTUALFUND", "avg_dollar_vol20": 1.0, "last_close": 1.0}      # 같은 코드가 다른 상품으로 조회된 경우
        if sym == "204620.KQ":
            return {"type": "EQUITY", "avg_dollar_vol20": 9e8, "last_close": 6000.0}
        raise ValueError("no_result")
    p = K.pick_price("204620", fetch)
    assert p["symbol"] == "204620.KQ" and p["last_close"] == 6000.0
    with pytest.raises(ValueError):
        K.pick_price("000000", lambda s: {"type": "ETF", "avg_dollar_vol20": 1})
    both = {"000001.KS": {"type": "EQUITY", "avg_dollar_vol20": 5.0}, "000001.KQ": {"type": "EQUITY", "avg_dollar_vol20": 9.0}}
    assert K.pick_price("000001", lambda s: both[s])["symbol"] == "000001.KQ"
