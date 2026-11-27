from moatradar.aiinvest.decision_quality import evaluate, WEIGHTS

AT = "2026-11-27T03:00:00+00:00"
EVIDENCE = {"src-a": "2026-11-27T02:00:00+00:00"}
def record(action="buy"):
    return {"author": "gpt", "action": action, "observed_at": AT,
            "checks": {k: {"status": "pass", "rationale": "A sufficiently detailed documented judgment.", "source_ids": ["src-a"]} for k in WEIGHTS}}

def test_full_score_never_authorizes():
    assert sum(WEIGHTS.values()) == 100
    for action in ("buy", "add", "hold", "trim", "sell", "pass"):
        r = evaluate(record(action), EVIDENCE)
        assert r["score"] == 100 and r["coverage"] == 100
        assert r["authorizes_order"] is False

def test_missing_is_unknown_not_zero_or_renormalized():
    d = record()
    del d["checks"]["causal_thesis"]
    r = evaluate(d, EVIDENCE)
    assert r["score"] is None and r["coverage"] == 92
    assert r["possible_range"] == [92, 100]

def test_future_evidence_rejected():
    r = evaluate(record(), {"src-a": "2026-11-28T02:00:00+00:00"})
    assert r["score"] is None and r["coverage"] == 0
    assert r["errors"]

def test_failed_check_has_coverage_but_no_points():
    d = record()
    d["checks"]["causal_thesis"]["status"] = "fail"
    r = evaluate(d, EVIDENCE)
    assert r["score"] == 92 and r["coverage"] == 100

def test_no_fabricated_source():
    d = record()
    d["checks"]["costs"]["source_ids"] = ["invented"]
    assert evaluate(d, EVIDENCE)["score"] is None

def test_invalid_inputs_fail_closed():
    assert evaluate([], {})["authorizes_order"] is False
    d = record()
    d["observed_at"] = "2026-11-27T03:00:00"
    assert evaluate(d, EVIDENCE)["score"] is None
