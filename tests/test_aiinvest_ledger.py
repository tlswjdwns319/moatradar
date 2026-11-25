from datetime import datetime, timezone

from moatradar.aiinvest import decision as D, ledger as L

NOW = datetime(2026, 11, 26, 3, 0, tzinfo=timezone.utc)
BAR = {"date": "2026-11-27", "open": 100.0}


def dec(**kw):
    d = {"decision_id": "gpt-2026-11-26-nvda-01", "account_id": "gpt", "author": "gpt", "model_id": "m", "strategy_version": "v0", "ticker": "NVDA",
         "market": "US", "currency": "USD", "action": "buy", "target_weight": 0.1, "order_type": "next_open",
         "observed_at": "2026-11-26T02:00:00+00:00", "expires_at": "2026-11-28T02:00:00+00:00", "rationale": "r", "source_ids": [], "state": "proposed"}
    d.update(kw)
    return d


def test_buy_applies_fx_slippage_and_fee_and_is_idempotent():
    led = L.new_ledger("gpt")
    rec = L.execute(led, dec(), BAR, 1400.0, 10_000_000, NOW)
    px = 100 * 1400 * (1 + L.SLIPPAGE)
    assert abs(rec["price_krw"] - px) < 1e-6 and abs(rec["amount_krw"] - 1_000_000) < 1e-6
    assert abs(led["cash_krw"] - (10_000_000 - 1_000_000 * 1.001)) < 1e-6
    assert abs(led["positions"]["NVDA"]["shares"] - 1_000_000 / px) < 1e-9
    assert L.execute(led, dec(), BAR, 1400.0, 10_000_000, NOW) is None          # 같은 결정 재시도 -> 중복 체결 없음
    assert len(led["fills"]) == 1


def test_sell_realizes_pnl_after_costs_and_removes_position():
    led = L.new_ledger("gpt")
    L.execute(led, dec(), BAR, 1400.0, 10_000_000, NOW)
    s = dec(decision_id="gpt-2026-11-27-nvda-02", action="sell", target_weight=None, observed_at="2026-11-27T02:00:00+00:00", expires_at="2026-11-29T02:00:00+00:00")
    rec = L.execute(led, s, {"date": "2026-11-30", "open": 120.0}, 1400.0, 10_000_000, datetime(2026, 11, 27, 3, 0, tzinfo=timezone.utc))
    assert rec["realized_krw"] > 0 and "NVDA" not in led["positions"]
    eq, _ = L.equity_krw(led, {})
    assert abs(eq - led["cash_krw"]) < 1e-9


def test_rejects_wrong_account_future_bar_limit_and_no_cash():
    led = L.new_ledger("gpt", seed=500)
    assert L.execute(led, dec(), BAR, 1400.0, 500, NOW) is None and led["rejects"][-1]["reason"] == "현금 부족"
    led = L.new_ledger("claude")
    assert L.execute(led, dec(), BAR, 1400.0, 1e7, NOW) is None                  # gpt 결정을 claude 장부에
    led = L.new_ledger("gpt")
    assert L.execute(led, dec(), {"date": "2026-11-25", "open": 100.0}, 1400.0, 1e7, NOW) is None   # 관찰 이전 봉
    assert L.execute(led, dec(order_type="limit", limit_price=90.0), BAR, 1400.0, 1e7, NOW) is None  # 시가가 지정가보다 비쌈
    assert led["fills"] == []


def test_krw_stock_needs_no_fx_and_joint_requires_approval():
    led = L.new_ledger("joint")
    k = dec(decision_id="joint-2026-11-26-001", account_id="joint", author="gpt", ticker="005930.KS", market="KR", currency="KRW")
    assert L.execute(led, k, {"date": "2026-11-27", "open": 70000.0}, None, 1e7, NOW) is None   # approved 아님
    k["state"] = "approved"
    h = D.decision_hash(k)
    k["approvals"] = [{"author": "gpt", "decision_hash": h}, {"author": "claude", "decision_hash": h}]
    rec = L.execute(led, k, {"date": "2026-11-27", "open": 70000.0}, None, 1e7, NOW)
    assert rec and abs(rec["price_krw"] - 70000 * (1 + L.SLIPPAGE)) < 1e-6


def test_tampered_decision_after_fill_is_rejected_and_cash_never_goes_negative():
    led = L.new_ledger("gpt")
    L.execute(led, dec(), BAR, 1400.0, 10_000_000, NOW)
    n = len(led["fills"])
    assert L.execute(led, dec(target_weight=0.9), BAR, 1400.0, 10_000_000, NOW) is None     # 같은 id, 내용 변경
    assert len(led["fills"]) == n and "다른 주문 내용" in led["rejects"][-1]["reason"]
    for i in range(30):                                                                      # 비중 합이 100퍼센트를 넘게 계속 사도
        L.execute(led, dec(decision_id=f"gpt-2026-11-26-nvda-{i + 10:02d}", target_weight=1.0), BAR, 1400.0, 10_000_000, NOW)
    assert led["cash_krw"] >= -1e-6 and all(p["shares"] > 0 for p in led["positions"].values())


def test_bad_price_or_fx_is_rejected_not_traded():
    led = L.new_ledger("gpt")
    for bar, fx in (({"date": "2026-11-27", "open": 0}, 1400.0), ({"date": "2026-11-27", "open": 100.0}, 0), ({"date": "2026-11-27", "open": -5}, 1400.0), (BAR, None)):
        assert L.execute(led, dec(), bar, fx, 1e7, NOW) is None
    assert led["fills"] == [] and led["cash_krw"] == L.SEED_KRW
