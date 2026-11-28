from moatradar.aiinvest.quant_v2_collect import derive
from moatradar.aiinvest.screen_v2 import evaluate

def test_owner_fcf_current_shares_and_no_missing_sbc_imputation():
    at="2026-11-27T18:00:00+00:00"
    start,end="2025-01-01","2025-12-31"
    def item(s,kind,url,data):
        return dict(source_id=s,ticker="TEST",kind=kind,url=url,data=data,fetched_at=at)
    def fact(v):
        return dict(val=v,form="10-K",start=start,end=end,filed="2026-02-01",accn="test")
    pack=dict(ticker="TEST",built_at=at,items=[
        item("class","financial","https://data.sec.gov/submissions/test",{"sec_sic":7372}),
        item("annual","financial","https://www.sec.gov/Archives/edgar/data/test",dict(period_start=start,period_end=end,cfo=120,capex=20,provenance={"cfo":fact(120),"capex":fact(20)})),
        item("facts","financial","https://data.sec.gov/api/xbrl/companyfacts/test",dict(v2_period_end=end,v2_facts={"sbc":fact(10),"repurchase":fact(30),"issuance":fact(5)})),
        item("shares","financial","https://www.sec.gov/Archives/edgar/data/test",dict(shares_outstanding=100,shares_as_of="2026-11-01",shares_provenance=dict(end="2026-11-01",filed="2026-11-05",form="10-Q",accn="test"))),
        item("market","market",None,dict(currency="USD",type="EQUITY",last_close=10,last_date="2026-11-25"))])
    result=evaluate(derive(pack))
    assert result["components"]["owner_fcf_yield_pct"]["value"]==9
    assert result["components"]["net_buyback_yield_pct"]["value"]==2.5
    assert result["score"] is None and not result["authorizes_order"]
    del pack["items"][2]["data"]["v2_facts"]["sbc"]
    assert evaluate(derive(pack))["components"]["owner_fcf_yield_pct"]["value"] is None
