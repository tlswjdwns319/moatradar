from copy import deepcopy
from moatradar.aiinvest import screen_v2 as v2

AT = "2026-11-27T12:00:00+00:00"
def pack(profile="software"):
    return {"built_at":AT,"items":[{"source_id":"s","kind":"financial","fetched_at":AT}],
            "quant_v2":{"profile":profile,"classification_source_ids":["s"],"metrics":{
                k:{"value":v2.LIMITS[k][1],"source_ids":["s"],"observed_at":AT,"method":"synthetic test fixture only"}
                for k in v2.PROFILES[profile]}}}

def test_profiles_and_formula():
    assert len(v2.PROFILES)==37
    for name, weights in v2.PROFILES.items():
        assert sum(weights.values())==100
        p=pack(name)
        r=v2.evaluate(p)
        assert r["profile"]==name
        assert r["coverage"]==1
        assert r["score"]==100
        assert r["authorizes_order"] is False

def test_missing_and_future_sources_never_imputed():
    p=pack()
    p["quant_v2"]["metrics"].pop("owner_fcf_yield_pct")
    r=v2.evaluate(p)
    assert r["score"] is None
    assert r["coverage"]==.85
    assert r["possible_range"]==[85,100]
    p=pack()
    p["quant_v2"]["metrics"]["per_peer_ratio"]["observed_at"]="2026-11-28T12:00:00+00:00"
    assert v2.evaluate(p)["score"] is None
    p=pack()
    p["quant_v2"]["metrics"]["per_peer_ratio"]["value"]=-5
    assert v2.evaluate(p)["components"]["per_peer_ratio"]["points"] is None

def test_unknown_classification_and_bad_numbers():
    p=pack()
    p["quant_v2"]["classification_source_ids"]=["absent"]
    assert v2.evaluate(p)["profile"] is None
    assert v2.evaluate({"items":[]})["score"] is None
    for value in (True,float("inf"),float("nan")):
        p=pack()
        p["quant_v2"]["metrics"]["per_peer_ratio"]["value"]=value
        assert v2.evaluate(p)["score"] is None

def test_midpoint_and_no_authorization():
    p=pack("property_casualty")
    p["quant_v2"]["metrics"]["combined_ratio_pct"]["value"]=97.5
    r=v2.evaluate(p)
    assert r["components"]["combined_ratio_pct"]["points"]==10
    assert r["score"]==90
    assert not r["authorizes_order"]
