from moatradar.aiinvest.quant_v2_facts import parse

def test_supplemental_facts_reject_future_and_wrong_period():
    rows=[{"val":100,"start":"2025-01-01","end":"2025-12-31","filed":"2026-02-01","form":"10-K","accn":"a"},
          {"val":900,"start":"2025-01-01","end":"2025-12-31","filed":"2027-02-01","form":"10-K","accn":"b"},
          {"val":500,"start":"2025-10-01","end":"2025-12-31","filed":"2026-02-01","form":"10-K","accn":"c"}]
    j={"cik":1,"facts":{"us-gaap":{"ShareBasedCompensation":{"units":{"USD":rows}}}}}
    r=parse(j,"X","2026-11-27T12:00:00+00:00")
    assert len(r)==1
    assert r[0]["data"]["v2_facts"]["sbc"]["val"]==100
    assert not r[0]["verified"]
