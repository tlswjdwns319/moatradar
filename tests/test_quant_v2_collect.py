from moatradar.aiinvest import quant_v2_collect as c, screen_v2 as v2

AT = "2026-11-27T12:00:00+00:00"

def fixture():
    items=[{"kind":"financial","ticker":"X","source_id":"sic","fetched_at":AT,"url":"https://data.sec.gov/submissions/CIK0000000001.json","data":{"sec_sic":3674}}]
    for y in range(2021,2026):
        start,end=f"{y}-01-01",f"{y}-12-31"
        fields={"cfo":200,"capex":100,"revenue":100*(1.1**(y-2021))}
        prov={k:{"form":"10-K","start":start,"end":end,"filed":f"{y+1}-02-01","accn":str(y)} for k in fields}
        items.append({"kind":"financial","ticker":"X","source_id":str(y),"fetched_at":AT,"data":dict(fields,period_start=start,period_end=end,provenance=prov)})
    return {"ticker":"X","built_at":AT,"items":items}

def test_derive_supported_metrics_only():
    p=fixture()
    r=v2.evaluate(c.derive(p))
    assert r["profile"]=="semiconductor"
    assert r["components"]["fcf_positive_fraction"]["value"]==1
    assert abs(r["components"]["revenue_cagr_pct"]["value"]-10)<1e-8
    assert r["score"] is None
    assert r["coverage"]==.17
    assert "quant_v2" not in p

def test_no_guess_and_future_filing():
    p=fixture()
    p["items"][0]["data"]["sec_sic"]=9999
    assert v2.evaluate(c.derive(p))["profile"] is None
    p=fixture()
    p["items"][-1]["data"]["provenance"]["cfo"]["filed"]="2027-01-01"
    assert v2.evaluate(c.derive(p))["components"]["fcf_positive_fraction"]["points"] is None


def test_verified_korean_industrial_codes_preserve_missing_metrics():
    for code, expected in (("281", "industrial"), ("3111", "industrial"),
                           ("9999", None)):
        p = {"ticker": "X.KS", "built_at": AT, "items": [{
            "kind": "financial", "ticker": "X.KS", "source_id": "ksic",
            "fetched_at": AT, "url": "https://opendart.fss.or.kr/guide/main.do",
            "data": {"induty_code": code},
        }]}
        result = v2.evaluate(c.derive(p))
        assert result["profile"] == expected
        assert result["coverage"] == 0
        assert result["score"] is None
        assert result["authorizes_order"] is False
