from moatradar.aiinvest import krfin as K


def rows(rev, op, eq, debt, cash, cfo, capex):
    def r(sj, nm, v):
        return {"sj_div": sj, "account_nm": nm, "thstrm_amount": f"{v[0]:,}", "frmtrm_amount": f"{v[1]:,}", "bfefrmtrm_amount": f"{v[2]:,}"}
    return [r("IS", "매출액", rev), r("IS", "영업이익", op), r("BS", "자본총계", eq), r("BS", "부채총계", debt),
            r("BS", "현금및현금성자산", cash), r("CF", "영업활동현금흐름", cfo), r("CF", "유형자산의 취득", capex)]


def test_extract_maps_three_years_and_checks_compute():
    a = K.extract(rows((1331, 1210, 1100), (200, 180, 150), (1000, 900, 800), (500, 480, 450), (100, 90, 80), (300, 280, 250), (-100, -90, -80)), 2025)
    b = K.extract(rows((1000, 950, 900), (100, 95, 90), (700, 650, 600), (400, 380, 350), (70, 60, 50), (150, 140, 130), (-60, -55, -50)), 2022)
    y = K.merge(a, b)
    assert sorted(y) == [2020, 2021, 2022, 2023, 2024, 2025]
    c = K.checks(y, price_cap=2000)
    assert abs(c["fcfy"] - (300 - 100) / 2000) < 1e-9
    assert abs(c["de"] - 0.5) < 1e-9
    assert abs(c["revcagr3"] - ((1331 / 1000) ** (1 / 3) - 1)) < 1e-9     # 2025 vs 2022
    assert c["opm_chg3"] > 0 and c["roic5min"] is not None and not c["missing"]
    y3 = {k: v for k, v in y.items() if k >= 2023}
    assert K.checks(y3, 2000)["roic5min"] is None                      # 5년 미만이면 계산 안 함


def test_missing_data_is_reported_not_guessed():
    c = K.checks({}, 1000)
    assert c["missing"] == ["no_data"]
    y = K.extract([{"sj_div": "BS", "account_nm": "자본총계", "thstrm_amount": "100", "frmtrm_amount": "90", "bfefrmtrm_amount": "80"}], 2025)
    c = K.checks(y, None)
    assert c["fcfy"] is None and "fcfy" in c["missing"] and c["de"] is None and "de" in c["missing"]
