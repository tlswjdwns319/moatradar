from moatradar.aiinvest.screen import recommend_size

def assess(q, g, c, **kw):
    args = dict(hard_risk=False, available_weight=.1)
    args.update(kw)
    return recommend_size(q, g, c, **args)

def test_band_boundaries():
    for score, expected in [(73,.01),(75,.01),(84.99,.01),(85,.03),(89.99,.03),(90,.05),(100,.05)]:
        r = assess(score,score,score)
        assert r["target_weight"] == expected and r["status"] == "proposal_ready"
        assert r["authorizes_order"] is False

def test_disagreement_and_capacity():
    assert assess(95,75,95)["target_weight"] == .01
    assert assess(90,90,90,available_weight=.02)["target_weight"] == .02
    assert assess(90,90,90,available_weight=0)["target_weight"] == 0

def test_missing_and_invalid():
    for x in (None, True, float("nan"), float("inf"), "B0", 101, -1):
        assert assess(x,90,90)["status"] == "pending"
    assert assess(90,90,90,available_weight=None)["status"] == "pending"

def test_hard_risk_and_thresholds():
    for x in (None,True):
        assert assess(100,100,100,hard_risk=x)["status"] == "blocked"
    for values in [(67.99,100,100),(100,67.99,100),(100,100,67.99)]:
        assert assess(*values)["status"] == "rejected"
    assert assess(72.99,72.99,72.99)["status"] == "watch"
    assert assess(73,73,73)["status"] == "proposal_ready"
    assert assess(80.4,68,72)["status"] == "proposal_ready"
    assert assess(80.4,68,72,hard_risk=None)["status"] == "blocked"
