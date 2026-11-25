from moatradar.aiinvest import analysis as A


def base(**kw):
    a = {"analysis_id": "claude-2026-11-26-first", "author": "claude", "account_id": "claude", "model_id": "m", "created_at": "2026-11-26T00:00:00+00:00",
         "status": "draft_unverified", "core": {"ticker": "VOO", "weight": 0.85}, "alternatives_considered": ["VOO 100%"], "limits": ["외부 뉴스 미확인"],
         "satellite": [{"ticker": "ADBE", "market": "US", "currency": "USD", "weight": 0.075, "thesis": "t", "evidence": [{"claim": "c", "source_id": "s1", "verified": False}],
                        "disconfirming": ["d"], "kill_conditions": ["k"], "horizon_days": 180, "vs_voo_case": "v"}]}
    a.update(kw)
    return a


def test_valid_draft_and_hard_limits():
    assert A.validate_analysis(base()) == []
    big = base()
    big["satellite"][0]["weight"] = 0.2
    assert A.validate_analysis(big)                                              # 위성 한 종목 10퍼센트 초과
    nokill = base()
    nokill["satellite"][0]["kill_conditions"] = []
    assert A.validate_analysis(nokill)                                           # 반증 조건 없는 분석은 거부
    assert A.validate_analysis(base(core={"ticker": "VOO", "weight": 0.95}))      # core와 위성 합 초과


def test_lock_hash_detects_edit_and_unverified_evidence_cannot_be_approved():
    a = base()
    a["hash"] = A.lock_hash(a)
    assert A.validate_analysis(a) == []
    a["satellite"][0]["thesis"] = "수정됨"
    assert any("잠금 후 수정" in e for e in A.validate_analysis(a))
    b = base(status="approved_for_decision")
    b["hash"] = A.lock_hash(b)
    assert any("검증되지 않은 근거" in e for e in A.validate_analysis(b))


def test_committed_analysis_files_are_valid_and_locked():
    import glob
    import json
    import os
    root = os.path.join(os.path.dirname(__file__), "..", "ai", "analysis")
    files = glob.glob(os.path.join(root, "*", "*.json"))
    assert files
    for f in files:
        a = json.load(open(f, encoding="utf-8"))
        assert A.validate_analysis(a) == [] and a["hash"] == A.lock_hash(a), f
        assert a["status"] != "approved_for_decision" or all(e["verified"] for s in a["satellite"] for e in s["evidence"])


def test_satellite_caps_are_account_policy_not_global():
    a = base(account_id="gpt", author="gpt", core={"ticker": "VOO", "weight": 0.7})
    a["satellite"][0]["weight"] = 0.2
    assert A.validate_analysis(a) == []                          # GPT 계좌에는 Claude 정책 상한을 강제하지 않는다
    assert A.validate_analysis(a, {"gpt": {"max_each": 0.1, "max_total": 0.3}})
    c = base(core={"ticker": "VOO", "weight": 0.7})
    c["satellite"][0]["weight"] = 0.2
    assert A.validate_analysis(c)                                # Claude 계좌에는 적용
