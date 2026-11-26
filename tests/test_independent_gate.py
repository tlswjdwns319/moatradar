import copy
import json
import os
import pytest

from moatradar.aiinvest import analysis as A, evidence as E, rules as R
from datetime import datetime, timezone

ROOT = os.path.join(os.path.dirname(__file__), "..")
NOW = datetime(2026, 11, 26, 14, 0, tzinfo=timezone.utc)


def locked(**over):
    a = json.load(open(os.path.join(ROOT, "tests/fixtures/analysis_locked_kr.json"), encoding="utf-8"))
    a.update(over)
    a["hash"] = A.lock_hash(a)
    return a


def test_independent_accounts_need_no_other_ai_cross_check():
    for author in ("claude", "gpt"):
        a = locked(author=author, account_id=author)
        assert a["status"] == "approved_for_decision" and "cross_checks" not in a
        assert A.validate_analysis(a) == []                                    # 상대 AI 승인 없이 통과


def test_joint_still_needs_the_other_ai():
    a = locked(account_id="joint")
    assert any("공동" in e and "교차검증" in e for e in A.validate_analysis(a))


@pytest.mark.real_bench_cap
def test_benchmark_etf_core_must_stay_under_twenty_percent():
    assert A.BENCH_CAP == 0.20 and A.BENCH == ("VOO", "VT")
    ok = locked()                                                              # 코어 VOO 15퍼센트
    assert A.validate_analysis(ok) == []
    c = copy.deepcopy(ok)
    c["core"]["weight"] = 0.20
    c["hash"] = A.lock_hash(c)
    assert any("20%" in e for e in A.validate_analysis(c))
    d = copy.deepcopy(ok)
    d["core"] = {"ticker": "VT", "weight": 0.5}
    d["hash"] = A.lock_hash(d)
    assert any("20%" in e for e in A.validate_analysis(d))
    f = copy.deepcopy(ok)
    f["status"] = "draft_unverified"                                           # 초안은 결정을 못 만드니 검증기가 막지 않는다
    f["core"]["weight"] = 0.85
    f["hash"] = A.lock_hash(f)
    assert not any("20%" in e for e in A.validate_analysis(f))


@pytest.mark.real_bench_cap
def test_sweep_never_pushes_benchmark_etf_past_the_cap():
    from moatradar.aiinvest import ledger as LG
    a = locked(account_id="claude", author="claude")
    a["reinvest"] = {"mode": "core", "reason": "남는 현금은 코어에 재투자한다"}
    a["hash"] = A.lock_hash(a)

    def led(voo_value):
        l = LG.new_ledger("claude")
        l["cash_krw"] = 10_000_000.0 - voo_value
        l["positions"]["VOO"] = {"shares": 10.0, "avg_cost_krw": 1.0, "market": "US", "currency": "USD", "opened": "2026-11-20"}
        l["fills"] = [{"side": "buy", "ticker": "VOO", "amount_krw": voo_value, "decision_id": "x-entry"}]
        return l
    ds, _ = R.sweep_decisions(a, led(1_900_000.0), {"VOO": 1_900_000.0}, NOW)      # 이미 19퍼센트면 재투자 상한 0.5퍼센트 안쪽
    assert all(d["target_weight"] <= 0.0051 for d in ds)
    ds2, _ = R.sweep_decisions(a, led(2_100_000.0), {"VOO": 2_100_000.0}, NOW)     # 이미 21퍼센트면 더 사지 않는다
    assert ds2 == []


def test_intraday_quote_cannot_be_used_even_without_cross_check():
    known = E.known_ids(os.path.join(ROOT, "data/ai"))
    a = locked()
    a["satellite"][0]["evidence"][0]["source_id"] = "src-e8328751dadce61a"      # 15:20 KST 장중 수집분
    a["hash"] = A.lock_hash(a)
    ds, errs = R.entry_decisions(a, NOW, known)
    assert ds == [] and any("장중" in e for e in errs)
