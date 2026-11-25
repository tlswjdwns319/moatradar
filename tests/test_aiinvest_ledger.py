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


def test_split_adjusts_shares_once_and_ignores_splits_before_purchase():
    led = L.new_ledger("gpt")
    L.execute(led, dec(), BAR, 1400.0, 10_000_000, NOW)
    sh, avg = led["positions"]["NVDA"]["shares"], led["positions"]["NVDA"]["avg_cost_krw"]
    L.apply_corporate_actions(led, "NVDA", {"2026-11-20": 10.0, "2026-12-03": 10.0}, {}, {}, "2026-12-05")
    L.apply_corporate_actions(led, "NVDA", {"2026-12-03": 10.0}, {}, {}, "2026-12-06")             # 재실행해도 한 번만
    p = led["positions"]["NVDA"]
    assert abs(p["shares"] - sh * 10) < 1e-9 and abs(p["avg_cost_krw"] - avg / 10) < 1e-9          # 매수 전 분할(11-20)은 무시
    assert abs(p["shares"] * p["avg_cost_krw"] - sh * avg) < 1e-6                                   # 투자 원금 보존


def test_dividend_is_receivable_at_ex_date_and_cash_only_after_assumed_pay_date():
    led = L.new_ledger("gpt")
    L.execute(led, dec(), BAR, 1400.0, 10_000_000, NOW)
    sh, cash0 = led["positions"]["NVDA"]["shares"], led["cash_krw"]
    L.apply_corporate_actions(led, "NVDA", {}, {"2026-12-05": 0.5, "2026-11-20": 9.9}, {"2026-12-05": 1400.0, "2026-11-20": 1400.0}, "2026-12-06")
    assert len(led["receivables"]) == 1 and led["cash_krw"] == cash0                                # 매수 전 배당락 제외, 현금은 아직
    L.settle_receivables(led, "2026-12-10")
    assert led["cash_krw"] == cash0 and len(led["receivables"]) == 1                                # 지급 가정일 전
    L.settle_receivables(led, "2026-12-26")
    assert abs(led["cash_krw"] - (cash0 + sh * 0.5 * 1400.0)) < 1e-6 and led["dividends"][0]["pay_date_is_assumed"] is True
    L.apply_corporate_actions(led, "NVDA", {}, {"2026-12-05": 0.5}, {"2026-12-05": 1400.0}, "2026-12-27")
    assert led["receivables"] == []                                                                 # 이미 정산된 배당은 다시 안 생김


def test_limit_fill_never_exceeds_limit_even_with_slippage_and_halt_waits():
    led = L.new_ledger("gpt")
    lim = 100.02                                                       # 시가 100.0에 슬리피지를 붙이면 100.05로 한도를 넘는 경우
    rec = L.execute(led, dec(order_type="limit", limit_price=lim), BAR, 1.0, 10_000_000, NOW)
    assert rec and rec["price_krw"] <= lim * 1.0 + 1e-9
    led2 = L.new_ledger("gpt")
    assert L.execute(led2, dec(), dict(BAR, volume=0), 1400.0, 1e7, NOW) is None and led2["rejects"] == [] and led2["fills"] == []   # 거래정지는 기록 없이 대기


def test_effective_time_must_not_precede_observation_or_receipt():
    led = L.new_ledger("gpt")
    bar = dict(BAR, effective_at="2026-11-26T01:00:00+00:00", received_at="2026-11-26T02:30:00+00:00")      # 접수보다 이른 개장
    assert L.execute(led, dec(), bar, 1400.0, 1e7, NOW) is None and "이전" in led["rejects"][-1]["reason"]
    ok = dict(BAR, effective_at="2026-11-26T14:30:00+00:00", received_at="2026-11-26T02:30:00+00:00")
    rec = L.execute(led, dec(), ok, 1400.0, 1e7, NOW)
    assert rec["effective_at"] == ok["effective_at"] and rec["received_at"] == ok["received_at"] and rec["market"] == "US" and rec["recorded_at"]


def test_bool_inf_nan_are_rejected_everywhere():
    for bad in (True, float("inf"), float("nan")):
        assert D.validate_decision(dec(target_weight=bad), NOW)
        assert D.validate_decision(dec(order_type="limit", limit_price=bad), NOW)
        assert D.validate_decision(dec(target_weight=None, target_amount=bad), NOW)
    led = L.new_ledger("gpt")
    assert L.execute(led, dec(), {"date": "2026-11-27", "open": float("inf")}, 1400.0, 1e7, NOW) is None
    assert L.execute(led, dec(), BAR, float("inf"), 1e7, NOW) is None and led["fills"] == []


def test_dividend_entitlement_uses_shares_held_before_ex_date_and_covers_sold_and_later_buys():
    led = L.new_ledger("gpt")
    L.execute(led, dec(), dict(BAR, date="2026-11-27"), 1400.0, 10_000_000, NOW)
    sh1 = led["positions"]["NVDA"]["shares"]
    # 배당락일(12-05) 이후 추가 매수는 그 배당 권리가 없다
    later = dec(decision_id="gpt-2026-12-06-nvda-02", observed_at="2026-12-06T02:00:00+00:00", expires_at="2026-12-08T02:00:00+00:00")
    L.execute(led, later, {"date": "2026-12-07", "open": 100.0}, 1400.0, 10_000_000, datetime(2026, 12, 6, 3, 0, tzinfo=timezone.utc))
    assert led["positions"]["NVDA"]["shares"] > sh1
    L.apply_corporate_actions(led, "NVDA", {}, {"2026-12-05": 1.0}, {"2026-12-05": 1400.0}, "2026-12-10")
    assert abs(led["receivables"][0]["amount_krw"] - sh1 * 1.0 * 1400.0) < 1e-6
    # 배당락 후 전량 매도해도(포지션이 사라져도) 권리 당시 수량으로 계산, 미래 이벤트는 무시
    led2 = L.new_ledger("gpt")
    L.execute(led2, dec(), dict(BAR, date="2026-11-27"), 1400.0, 10_000_000, NOW)
    s = dec(decision_id="gpt-2026-12-06-nvda-03", action="sell", target_weight=None, observed_at="2026-12-06T02:00:00+00:00", expires_at="2026-12-08T02:00:00+00:00")
    L.execute(led2, s, {"date": "2026-12-07", "open": 110.0}, 1400.0, 10_000_000, datetime(2026, 12, 6, 3, 0, tzinfo=timezone.utc))
    assert "NVDA" not in led2["positions"]
    L.apply_corporate_actions(led2, "NVDA", {}, {"2026-12-05": 1.0, "2027-03-01": 1.0}, {"2026-12-05": 1400.0, "2027-03-01": 1400.0}, "2026-12-10")
    assert len(led2["receivables"]) == 1 and abs(led2["receivables"][0]["amount_krw"] - sh1 * 1400.0) < 1e-6
    eq, _ = L.equity_krw(led2, {})
    assert abs(eq - (led2["cash_krw"] + led2["receivables"][0]["amount_krw"])) < 1e-6          # 받을 배당도 평가액에 포함
