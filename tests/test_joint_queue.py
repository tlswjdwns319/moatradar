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


def joint_files(ai):
    for who in ("gpt", "claude"):
        a, _ = approved(analysis_id=f"{who}-joint-adbe", author=who, account_id="joint", locked_at="2026-11-26T01:00:00+00:00")
        a["cross_checks"] = [{"author": "claude" if who == "gpt" else "gpt", "verdict": "approve", "analyzed_hash": a["hash"], "at": "2026-11-26T01:30:00+00:00"}]
        d = os.path.join(str(ai), "analysis", who)
        os.makedirs(d, exist_ok=True)
        json.dump(a, open(os.path.join(d, "j.json"), "w"))


def _item(t="ADBE", status="proposal_ready", w=0.01):
    return {"ticker": t, "market": "US", "sizing": {"status": status, "target_weight": w, "reason": "x"}}


def _scores(g=190.0, c=185.0):
    return {("gpt", "ADBE"): {"approval": {"max_buy_price": g}}, ("claude", "ADBE"): {"approval": {"max_buy_price": c, "max_weight": 0.005}}}


def test_queue_builds_intersection_order_once_and_is_idempotent(tmp_path):
    ai, path, gpriv, cpriv = setup(tmp_path)
    joint_files(ai)
    now = NOW + timedelta(hours=1)
    th, sk = Q.build_threads([_item()], _scores(), str(ai), now, {"ADBE": 0.03})
    assert len(th) == 1 and not sk
    o = th[0]["order"]
    assert o["limit_price"] == 185.0 and o["target_weight"] == 0.005 and o["order_type"] == "limit"          # 낮은 상한가와 작은 비중
    th2, _ = Q.build_threads([_item()], _scores(), str(ai), now, {"ADBE": 0.03}, existing_ids={th[0]["proposal_id"]})
    assert th2 == []                                                                                       # 다시 돌려도 중복 없음
    th3, _ = Q.build_threads([_item()], _scores(190.0, 180.0), str(ai), now, {"ADBE": 0.03})
    assert th3[0]["proposal_id"] != th[0]["proposal_id"]                                                   # 조건이 바뀌면 새 제안(옛 투표 무효)


def test_queue_refuses_without_explicit_approval_or_capacity_or_pass(tmp_path):
    ai, *_ = setup(tmp_path)
    joint_files(ai)
    now = NOW + timedelta(hours=1)
    s = _scores()
    del s[("gpt", "ADBE")]["approval"]
    th, sk = Q.build_threads([_item()], s, str(ai), now, {"ADBE": 0.03})
    assert th == [] and "gpt" in sk[0]["reason"]
    th, sk = Q.build_threads([_item()], _scores(), str(ai), now, {"ADBE": 0.0})
    assert th == [] and "가용" in sk[0]["reason"]
    th, sk = Q.build_threads([_item(status="blocked")], _scores(), str(ai), now, {"ADBE": 0.03})
    assert th == [] and "점수 통과 아님" in sk[0]["reason"]


def test_preopen_flags_missing_consensus_and_never_ready_without_votes(tmp_path):
    ai, path, gpriv, cpriv = setup(tmp_path)
    t = json.load(open(path))
    r = Q.preopen_check(t, NOW, str(ai), open_at=NOW + timedelta(minutes=10))
    assert r["ready"] is False and r["problems"]


def test_queue_price_readiness_and_export_identity(tmp_path):
    ai, *_ = setup(tmp_path)
    joint_files(ai)
    now = NOW + timedelta(hours=1)
    args = ([ _item() ], _scores(), str(ai), now, {"ADBE": 0.03})
    th, sk = Q.build_threads(*args, reference_prices={"ADBE": 235})
    assert not th and "가격대기" in sk[0]["reason"]
    th, sk = Q.build_threads(*args, reference_prices={})
    assert not th and "관측 가격 없음" in sk[0]["reason"]
    th, sk = Q.build_threads(*args, reference_prices={"ADBE": 180})
    assert len(th) == 1 and not sk
    item = dict(_item(), gpt_score_id="different")
    th, sk = Q.build_threads([item], _scores(), str(ai), now, {"ADBE": 0.03})
    assert not th and "export" in sk[0]["reason"]


def test_price_cap_prefers_approval_then_score_basis():
    assert Q.price_cap({"approval": {"max_buy_price": 100}, "price_basis": {"reference_close": 50}}) == (100, "approval")
    cap, src = Q.price_cap({"price_basis": {"reference_close": 100}})
    assert src == "score_basis" and abs(cap - 102) < 1e-9
    assert Q.price_cap({}) == (None, None)
    assert Q.price_cap({"price_basis": {"reference_close": True}}) == (None, None)
    assert Q.price_cap({"price_basis": {"reference_close": float("inf")}}) == (None, None)


def test_queue_accepts_score_basis_without_separate_approval(tmp_path):
    ai, *_ = setup(tmp_path)
    joint_files(ai)
    now = NOW + timedelta(hours=1)
    sc = {k: {kk: vv for kk, vv in v.items() if kk != "approval"} | {"price_basis": {"reference_close": 200}} for k, v in _scores().items()}
    args = ([_item()], sc, str(ai), now, {"ADBE": 0.03})
    th, sk = Q.build_threads(*args, reference_prices={"ADBE": 203})
    assert len(th) == 1 and th[0]["order"]["limit_price"] == 204.0
    th, sk = Q.build_threads(*args, reference_prices={"ADBE": 210})
    assert not th and "가격대기" in sk[0]["reason"]
    sc2 = {k: {kk: vv for kk, vv in v.items() if kk not in ("approval", "price_basis")} for k, v in sc.items()}
    th, sk = Q.build_threads([_item()], sc2, str(ai), now, {"ADBE": 0.03}, reference_prices={"ADBE": 203})
    assert not th and "price_basis" in sk[0]["reason"]
