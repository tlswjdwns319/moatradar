import json
import os
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(__file__))
from test_joint_sign import setup, NOW  # noqa: E402
from test_aiinvest_pipeline import approved  # noqa: E402
from moatradar.aiinvest import capacity as CP, joint_queue as Q, joint as J  # noqa: E402


def ledger(**kw):
    l = {"seed_krw": 10_000_000, "cash_krw": 9_000_000, "fills": [], "positions": {}}
    l.update(kw)
    return l


def test_capacity_uses_cash_daily_cap_pending_and_position():
    assert CP.available_weight(ledger(), "X", "2026-11-27") == 0.03                          # 일일 3퍼센트가 가장 작다
    assert CP.available_weight(ledger(cash_krw=100_000), "X", "2026-11-27") == 0.01          # 현금 1퍼센트만 남음
    f = [{"side": "buy", "amount_krw": 200_000, "recorded_at": "2026-11-27T01:00:00"}]
    assert CP.available_weight(ledger(fills=f), "X", "2026-11-27") == 0.01                   # 오늘 이미 2퍼센트 체결
    assert CP.available_weight(ledger(), "X", "2026-11-27", pending=[{"action": "buy", "target_weight": 0.02}]) == 0.01
    held = {"X": {"shares": 100, "avg_cost_krw": 14_000}}
    assert CP.available_weight(ledger(positions=held), "X", "2026-11-27") == 0.01            # 보유 14퍼센트라 종목 상한 15까지 1퍼센트
    assert CP.available_weight({"cash_krw": 1}, "X", "2026-11-27") is None                   # 불명은 None


DAY = "2026-11-26"


def rec(who, price, score=75.0, stance="buy", day=DAY, hard=True, t="ADBE"):
    r = {"score_id": f"{who}-score-{t}-1", "author": who, "ticker": t, "market": "US", "score": score,
         "created_at": "2026-11-26T02:30:00+00:00", "price_basis": {"reference_close": price, "evidence_date": day, "stance": stance}}
    if hard is not None:
        r["hard_risk"] = {"cleared": hard, "notes": "회계 불일치 유동성 장애 없음 확인함 충분히 긴 메모"}
    return r


def put(ai, recs):
    for (who, t), r in recs.items():
        d = os.path.join(str(ai), "scores", who)
        os.makedirs(d, exist_ok=True)
        json.dump(r, open(os.path.join(d, t + ".json"), "w"))
    return recs


def pair(ai, g=200.0, c=198.0, **kw):
    return put(ai, {("gpt", "ADBE"): rec("gpt", g, **kw), ("claude", "ADBE"): rec("claude", c)})


def _item(t="ADBE", status="proposal_ready", w=0.01):
    return {"ticker": t, "market": "US", "evidence_date": DAY, "sizing": {"status": status, "target_weight": w, "reason": "x"}}


def test_price_cap_basis_is_exact_and_excludes_legacy_mix():
    assert Q.price_cap({"price_basis": {"reference_close": 100, "evidence_date": DAY, "stance": "buy"}, "approval": {"max_buy_price": 999}}, DAY) == (100, "score_basis", None)
    assert Q.price_cap({"approval": {"max_buy_price": 180}}, DAY) == (180, "approval", None)
    assert Q.price_cap({}, DAY)[0] is None
    assert Q.price_cap(rec("gpt", 100, stance="hold"), DAY) == (100, "score_basis", None)
    assert Q.price_cap(rec("gpt", 100, day="2026-11-25"), DAY)[0] is None
    assert Q.price_cap({"price_basis": {"reference_close": 100, "evidence_date": DAY}}, DAY) == (100, "score_basis", None)
    assert Q.price_cap({"price_basis": {"reference_close": True, "stance": "buy"}}, None)[0] is None
    assert Q.price_cap({"price_basis": {"reference_close": float("inf"), "stance": "buy"}}, None)[0] is None


def test_score_pass_builds_one_thread_at_lower_basis_price_and_rerun_adds_none(tmp_path):
    ai, *_ = setup(tmp_path)
    recs = pair(ai)
    now = NOW + timedelta(hours=1)
    th, sk = Q.build_threads([_item()], recs, str(ai), now, {"ADBE": 0.03}, reference_prices={"ADBE": 198})
    assert len(th) == 1 and not sk and th[0]["basis"] == "score"
    assert th[0]["order"]["limit_price"] == 198.0 and th[0]["order"]["order_type"] == "limit" and th[0]["order"]["target_weight"] == 0.01
    th2, _ = Q.build_threads([_item()], recs, str(ai), now, {"ADBE": 0.03}, reference_prices={"ADBE": 198}, existing_ids={th[0]["proposal_id"]})
    assert th2 == []
    th3, sk3 = Q.build_threads([_item()], recs, str(ai), now, {"ADBE": 0.03}, reference_prices={"ADBE": 198}, active_tickers={"ADBE"})
    assert th3 == [] and "중복" in sk3[0]["reason"]


def test_queue_allows_hold_annotation_but_rejects_stale_price_and_blocked_sizing(tmp_path):
    ai, *_ = setup(tmp_path)
    now = NOW + timedelta(hours=1)
    ref = {"ADBE": 190}
    recs = pair(ai, stance="hold")
    th, sk = Q.build_threads([_item()], recs, str(ai), now, {"ADBE": 0.03}, reference_prices=ref)
    assert len(th) == 1 and not sk and th[0]["order"]["limit_price"] == 198.0
    recs = pair(ai)
    th, sk = Q.build_threads([_item()], recs, str(ai), now, {"ADBE": 0.03}, reference_prices={"ADBE": 199})
    assert not th and "가격대기" in sk[0]["reason"]
    th, sk = Q.build_threads([dict(_item(), evidence_date="2026-11-27")], recs, str(ai), now, {"ADBE": 0.03}, reference_prices=ref)
    assert not th and "재채점" in sk[0]["reason"]
    th, sk = Q.build_threads([_item()], recs, str(ai), now, {"ADBE": 0.0}, reference_prices=ref)
    assert not th and "가용" in sk[0]["reason"]
    th, sk = Q.build_threads([_item(status="blocked")], recs, str(ai), now, {"ADBE": 0.03}, reference_prices=ref)
    assert not th and "점수 통과 아님" in sk[0]["reason"]
    legacy = {("gpt", "ADBE"): {"score_id": "g", "created_at": "2026-11-26T02:30:00+00:00", "approval": {"max_buy_price": 180}}, ("claude", "ADBE"): recs[("claude", "ADBE")]}
    th, sk = Q.build_threads([_item()], legacy, str(ai), now, {"ADBE": 0.03}, reference_prices={"ADBE": 232.83})
    assert not th and sk                                                                   # 레거시 상한 180 + 기준가 232.83은 가격 대기


def test_thread_invalid_if_score_file_changes_or_risk_not_cleared_or_score_low(tmp_path):
    ai, *_ = setup(tmp_path)
    recs = pair(ai)
    now = NOW + timedelta(hours=1)
    th, _ = Q.build_threads([_item()], recs, str(ai), now, {"ADBE": 0.03}, reference_prices={"ADBE": 190})
    t = th[0]
    assert J.validate_thread(t, now, str(ai)) == []
    for mod in ({"score": 60.0}, {"hard_risk": {"cleared": False, "notes": "x" * 25}}):
        bad = dict(recs[("gpt", "ADBE")], **mod)
        json.dump(bad, open(os.path.join(str(ai), "scores", "gpt", "ADBE.json"), "w"))
        assert J.validate_thread(t, now, str(ai))                                          # 점수 수정이나 위험 미해소는 스레드 무효
    put(ai, recs)
    assert J.validate_thread(t, now, str(ai)) == []


def test_score_pass_to_signed_fill_decision_end_to_end_and_one_sided_signature_gives_zero(tmp_path):
    ai, path, gpriv, cpriv = setup(tmp_path)
    recs = pair(ai, score=68, stance="hold")
    now = NOW + timedelta(hours=1)
    th, _ = Q.build_threads([_item()], recs, str(ai), now, {"ADBE": 0.03}, reference_prices={"ADBE": 190})
    t = th[0]
    t["messages"] = [{"n": 1, "author": "gpt", "kind": "rebuttal", "at": (now + timedelta(minutes=1)).isoformat(), "text": "gpt 반박: 가격 반영 점수 확인"},
                     {"n": 2, "author": "claude", "kind": "rebuttal", "at": (now + timedelta(minutes=2)).isoformat(), "text": "claude 반박: 기준가 이하 지정가만"}]
    p = os.path.join(str(ai), "joint", t["proposal_id"] + ".json")
    json.dump(t, open(p, "w"))
    _, err = J.add_signed_vote(p, "gpt", "support", "지지 gpt", now + timedelta(minutes=3), gpriv, str(ai))
    assert err == []
    d, err = J.make_joint_decision(json.load(open(p)), now + timedelta(minutes=4), str(ai))
    assert d is None and err                                                                # 한쪽 서명만으로는 결정 0건
    _, err = J.add_signed_vote(p, "claude", "support", "지지 claude", now + timedelta(minutes=5), cpriv, str(ai))
    assert err == []
    d, err = J.make_joint_decision(json.load(open(p)), now + timedelta(minutes=6), str(ai))
    assert err == [] and d["state"] == "approved" and d["limit_price"] == 198.0
    assert len(d["approvals"]) == 2


def test_preopen_flags_missing_consensus_and_never_ready_without_votes(tmp_path):
    ai, path, gpriv, cpriv = setup(tmp_path)
    t = json.load(open(path))
    r = Q.preopen_check(t, NOW, str(ai), open_at=NOW + timedelta(minutes=10))
    assert r["ready"] is False and r["problems"]
