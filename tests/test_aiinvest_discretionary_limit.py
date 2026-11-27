from datetime import datetime, timezone
from moatradar.aiinvest import rules, decision

NOW = datetime(2026, 11, 27, 14, 30, tzinfo=timezone.utc)

def order(**kwargs):
    o = dict(order_id="gpt-limit-test", account_id="gpt", author="gpt",
             ticker="CTSH", action="buy", rationale="A documented investment decision with an explicit maximum price.",
             created_at=NOW.isoformat(), target_weight=0.01, source_ids=["src-test"])
    o.update(kwargs)
    o["hash"] = rules.order_hash(o)
    return o

def run(o):
    return rules.discretionary_decisions("gpt", [o], {"positions": {}}, {"src-test"}, NOW)

def test_limit_retained_and_validated():
    ds, errors = run(order(order_type="limit", limit_price=60))
    assert not errors and len(ds) == 1
    assert ds[0]["order_type"] == "limit" and ds[0]["limit_price"] == 60
    assert not decision.validate_decision(ds[0], NOW)

def test_missing_invalid_and_conflicting_limit_rejected():
    for kw in ({"order_type": "limit"}, {"order_type": "limit", "limit_price": -1},
               {"order_type": "limit", "limit_price": True}, {"order_type": "limit", "limit_price": float("inf")},
               {"limit_price": 60}, {"order_type": "invalid"}):
        ds, errors = run(order(**kw))
        assert not ds and errors

def test_legacy_market_order_unchanged():
    ds, errors = run(order())
    assert not errors and ds[0]["order_type"] == "now"
    assert "limit_price" not in ds[0]

def test_limit_change_invalidates_order_hash():
    o = order(order_type="limit", limit_price=60)
    o["limit_price"] = 70
    ds, errors = run(o)
    assert not ds and errors

def test_original_order_hash_retained():
    o = order(order_type="limit", limit_price=60)
    ds, errors = run(o)
    assert not errors and ds[0]["source_order_hash"] == o["hash"]
