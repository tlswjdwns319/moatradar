import json
from moatradar.aiinvest import community as C, autonomy as A, screen as SC


def sc(cleared, notes="회계와 유동성 위험을 증거 팩 재무로 확인했다"):
    return {"hard_risk": {"cleared": cleared, "notes": notes}}


def test_hard_risk_requires_both_authors_and_notes():
    s = {("gpt", "X"): sc(True), ("claude", "X"): sc(True)}
    assert C._hard_risk(s, "X") is False
    assert C._hard_risk({("gpt", "X"): sc(True)}, "X") is None
    assert C._hard_risk({("gpt", "X"): sc(True), ("claude", "X"): sc(True, "짧음")}, "X") is None
    assert C._hard_risk({("gpt", "X"): sc(True), ("claude", "X"): sc(False)}, "X") is True


def test_sizing_proposal_ready_only_with_hard_risk_cleared():
    r = SC.recommend_size(88.5, 73, 72, hard_risk=None, available_weight=0.03)
    assert r["status"] == "blocked" and r["target_weight"] == 0
    r = SC.recommend_size(88.5, 73, 72, hard_risk=False, available_weight=0.03)
    assert r["status"] == "proposal_ready" and r["target_weight"] == 0.01 and r["authorizes_order"] is False


def test_gate_screen_pass_requires_ready_and_weight_cap(tmp_path):
    (tmp_path / "data" / "ai").mkdir(parents=True)
    (tmp_path / "ai").mkdir()
    ok = {"joint_screen": {"items": [{"ticker": "ADBE", "sizing": {"status": "proposal_ready", "target_weight": 0.01}}]}}
    (tmp_path / "data" / "ai" / "community.json").write_text(json.dumps(ok))
    ai = str(tmp_path / "ai")
    assert A._screen_pass(ai, {"ticker": "ADBE", "target_weight": 0.01})
    assert not A._screen_pass(ai, {"ticker": "ADBE", "target_weight": 0.02})
    assert not A._screen_pass(ai, {"ticker": "CVS", "target_weight": 0.01})
    ok["joint_screen"]["items"][0]["sizing"]["status"] = "blocked"
    (tmp_path / "data" / "ai" / "community.json").write_text(json.dumps(ok))
    assert not A._screen_pass(ai, {"ticker": "ADBE", "target_weight": 0.01})
