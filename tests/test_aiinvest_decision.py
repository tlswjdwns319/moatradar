from datetime import datetime, timedelta, timezone

from moatradar.aiinvest import decision as D

NOW = datetime(2026, 11, 26, 3, 0, tzinfo=timezone.utc)


def base(**kw):
    d = {"decision_id": "gpt-2026-11-26-nvda-01", "account_id": "gpt", "author": "gpt", "model_id": "gpt-x", "strategy_version": "v0",
         "ticker": "NVDA", "market": "US", "currency": "USD", "action": "buy", "target_weight": 0.1, "order_type": "next_open",
         "observed_at": "2026-11-26T02:00:00+00:00", "expires_at": "2026-11-28T02:00:00+00:00", "rationale": "근거",
         "source_ids": ["s1"], "state": "proposed"}
    d.update(kw)
    return d


def test_valid_decision_passes_and_basic_errors_are_reported():
    assert D.validate_decision(base(), NOW) == []
    assert D.validate_decision(base(market="KR"), NOW)                 # 통화 불일치
    assert D.validate_decision(base(author="claude"), NOW)             # 남의 독립 계좌
    assert D.validate_decision(base(target_weight=None), NOW)          # 금액과 비중 둘 다 없음
    assert D.validate_decision(base(target_weight=0.1, target_amount=100), NOW)
    assert D.validate_decision(base(order_type="limit"), NOW)          # 지정가인데 가격 없음
    assert D.validate_decision(base(decision_id="x"), NOW)


def test_expiry_future_and_lifetime_rules():
    assert D.validate_decision(base(expires_at="2026-11-26T03:30:00+00:00", observed_at="2026-11-26T02:00:00+00:00"), NOW) == []
    assert D.validate_decision(base(expires_at="2026-11-26T02:30:00+00:00"), NOW + timedelta(hours=1))        # 이미 만료
    assert D.validate_decision(base(expires_at="2026-12-20T00:00:00+00:00"), NOW)                           # 7일 초과
    assert D.validate_decision(base(observed_at="2026-11-27T00:00:00+00:00", expires_at="2026-11-28T00:00:00+00:00"), NOW)
    assert D.validate_decision(base(observed_at="2026-11-26T02:00:00", expires_at="2026-11-27T02:00:00"), NOW)   # 시간대 없음


def test_hash_changes_with_order_terms_but_not_rationale_and_fill_id_is_deterministic():
    a = base()
    assert D.decision_hash(a) == D.decision_hash(base(rationale="다른 설명"))
    assert D.decision_hash(a) != D.decision_hash(base(target_weight=0.2))
    assert D.fill_id("abc-123456") == D.fill_id("abc-123456") != D.fill_id("abc-123457")


def test_joint_needs_both_ai_approvals_for_the_current_order_terms():
    j = base(account_id="joint", state="approved", decision_id="joint-2026-11-26-001")
    assert D.validate_decision(j, NOW)                                        # 승인 없음
    h = D.decision_hash(j)
    j["approvals"] = [{"author": "gpt", "decision_hash": h}]
    assert D.validate_decision(j, NOW)                                        # 한쪽만
    j["approvals"].append({"author": "claude", "decision_hash": h})
    assert D.validate_decision(j, NOW) == []
    j["target_weight"] = 0.3                                                  # 조건 변경 -> 기존 승인 무효
    assert D.validate_decision(j, NOW)
