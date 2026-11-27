"""AI가 분석 규칙과 별개로 판단으로 직접 내는 매수, 매도 주문(사용자 지시 2026-11-27)."""
from datetime import datetime, timezone

from moatradar.aiinvest import decision as D, ledger as LG, rules as R

NOW = datetime(2026, 11, 27, 2, 0, tzinfo=timezone.utc)
LED = {"positions": {"267260.KS": {"shares": 10.0, "avg_cost_krw": 1000.0, "market": "KR", "currency": "KRW", "opened": "2026-11-27"}}}


def order(**kw):
    o = {"order_id": "sell-hd-1", "account_id": "claude", "author": "claude", "ticker": "267260.KS", "action": "sell",
         "rationale": "수익이 났고 더 확신이 가는 종목에 자금을 옮기려고 일부를 정리한다. 등급이 B0에서 C+로 낮아졌다.",
         "created_at": "2026-11-27T01:50:00+00:00", "sell_fraction": 0.5}
    o.update(kw)
    o["hash"] = R.order_hash(o)
    return o


def test_ai_can_sell_part_of_a_position_by_judgment_and_it_becomes_a_now_decision():
    ds, errs = R.discretionary_decisions("claude", [order()], LED, {}, NOW)
    assert errs == [] and len(ds) == 1
    d = ds[0]
    assert d["action"] == "sell" and d["order_type"] == "now" and d["sell_fraction"] == 0.5 and D.validate_decision(d, NOW) == []


def test_partial_sell_reduces_shares_and_full_sell_removes_position():
    ds, _ = R.discretionary_decisions("claude", [order()], LED, {}, NOW)
    led = {"account_id": "claude", "cash_krw": 0.0, "seed_krw": 1e7, "fills": [], "received": {}, "rejects": [], "positions": {"267260.KS": dict(LED["positions"]["267260.KS"])}}
    bar = {"date": "2026-11-27", "open": 2000.0, "volume": 1, "effective_at": NOW.isoformat(), "received_at": NOW.isoformat()}
    rec = LG.execute(led, ds[0], bar, None, 1e7, NOW)
    assert rec and abs(led["positions"]["267260.KS"]["shares"] - 5.0) < 1e-9 and rec["realized_krw"] > 0
    assert abs(rec["shares"] - 5.0) < 1e-9
    full, _ = R.discretionary_decisions("claude", [order(order_id="sell-hd-2", sell_fraction=1.0)], led, {}, NOW)
    LG.execute(led, full[0], dict(bar, effective_at=NOW.isoformat()), None, 1e7, NOW)
    assert "267260.KS" not in led["positions"]


def test_orders_are_validated_own_account_rationale_hash_holdings_and_buy_evidence():
    bad = [order(account_id="gpt"), order(rationale="짧음"), order(ticker="NOPE.KS"), dict(order(), hash="0" * 64)]
    ds, errs = R.discretionary_decisions("claude", bad, LED, {}, NOW)
    assert ds == [] and len(errs) == 4
    buy = order(order_id="buy-x", action="buy", target_weight=0.02, source_ids=["src-nope"])
    buy.pop("sell_fraction"); buy["hash"] = R.order_hash({k: v for k, v in buy.items() if k != "hash"})
    ds, errs = R.discretionary_decisions("claude", [buy], LED, {"src-ok": {}}, NOW)
    assert ds == [] and "증거" in errs[0]
    ok = dict(buy, source_ids=["src-ok"]); ok["hash"] = R.order_hash({k: v for k, v in ok.items() if k != "hash"})
    ds, errs = R.discretionary_decisions("claude", [ok], LED, {"src-ok": {}}, NOW)
    assert errs == [] and ds[0]["action"] == "buy" and ds[0]["target_weight"] == 0.02


def test_same_order_is_not_issued_twice():
    ds, _ = R.discretionary_decisions("claude", [order()], LED, {}, NOW)
    again, errs = R.discretionary_decisions("claude", [order()], LED, {}, NOW, {ds[0]["decision_id"]})
    assert again == [] and errs == []


def test_partial_sell_fill_shares_and_learning_cost_split():
    from moatradar.aiinvest import learning
    led = {"fills": [
        {"fill_id": "b1", "ticker": "X", "side": "buy", "date": "2026-11-01", "shares": 10.0, "amount_krw": 10000.0, "fee_krw": 0.0},
        {"fill_id": "s1", "ticker": "X", "side": "sell", "date": "2026-11-10", "shares": 5.0, "amount_krw": 9995.0, "fee_krw": 0.0},
        {"fill_id": "s2", "ticker": "X", "side": "sell", "date": "2026-11-20", "shares": 5.0, "amount_krw": 4000.0, "fee_krw": 0.0}]}
    t = learning.closed_trades(led)
    assert len(t) == 2
    assert t[0]["cost_krw"] == 5000.0 and t[0]["pnl_krw"] == 4995.0 and t[0]["outcome"] == "win"
    assert t[1]["cost_krw"] == 5000.0 and t[1]["pnl_krw"] == -1000.0
    assert t[0]["sell_fill_id"] != t[1]["sell_fill_id"]


def test_decision_hash_distinguishes_partial_and_full_sell_and_keeps_legacy():
    from moatradar.aiinvest import decision as D
    base = {"account_id": "claude", "ticker": "X", "market": "KR", "currency": "KRW", "action": "sell", "order_type": "now", "strategy_version": "v"}
    legacy = D.decision_hash(base)
    assert legacy == D.decision_hash({**base, "sell_fraction": None})        # 필드가 없으면 옛 해시와 동일
    assert D.decision_hash({**base, "sell_fraction": 0.5}) != D.decision_hash({**base, "sell_fraction": 1.0}) != legacy
    assert D.decision_hash({**base, "sell_fraction": 0.5}) != D.decision_hash({**base, "sell_fraction": 0.5, "source_order_hash": "a" * 64})
