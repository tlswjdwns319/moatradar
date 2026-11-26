import copy
import glob
import json
import os
from datetime import datetime, timezone

from moatradar.aiinvest import analysis as A, evidence as E, jointcomment as JC, preflight as P

ROOT = os.path.join(os.path.dirname(__file__), "..")
NOW = datetime(2026, 11, 26, 14, 0, tzinfo=timezone.utc)


def v5():
    a = json.load(open(os.path.join(ROOT, "tests/fixtures/analysis_locked_kr.json"), encoding="utf-8"))
    a.pop("cross_checks", None)
    return a


def test_add_cross_check_requires_opposite_ai_and_exact_hash():
    a = v5()
    h = a["hash"]
    b, err = A.add_cross_check(a, "gpt", "approve", h, "DART와 종가를 직접 대조", NOW)
    assert err == [] and A.validate_analysis(b) == [] and b["hash"] == A.lock_hash(b)
    assert "cross_checks" not in a                                  # 원본은 그대로
    assert A.add_cross_check(a, "claude", "approve", h, "x", NOW)[1]       # 쓴 본인은 못 한다
    assert A.add_cross_check(a, "gpt", "approve", "0" * 64, "x", NOW)[1]   # 본 해시가 다르면 거부
    assert A.add_cross_check(a, "gpt", "approve", h, "  ", NOW)[1]          # 무엇을 확인했는지 필요
    assert A.add_cross_check(a, "gpt", "maybe", h, "x", NOW)[1]


def test_content_changed_after_lock_cannot_be_cross_checked():
    a = v5()
    h = a["hash"]
    a["satellite"][0]["weight"] = 0.04
    assert A.add_cross_check(a, "gpt", "approve", h, "x", NOW)[1]


def test_later_reject_blocks_and_later_approve_restores_for_joint_accounts():
    a = v5()
    a["account_id"] = "joint"
    a["hash"] = A.lock_hash(a)
    h = a["hash"]
    b, _ = A.add_cross_check(a, "gpt", "approve", h, "확인함", NOW)
    c, err = A.add_cross_check(b, "gpt", "reject", h, "글로벌텍스프리 근거가 약함", NOW)
    assert err == [] and any("교차검증" in e for e in A.validate_analysis(c))
    d, err = A.add_cross_check(c, "gpt", "approve", h, "재검토 후 승인", NOW)
    assert err == [] and A.validate_analysis(d) == []
    assert A.add_cross_check(d, "gpt", "approve", h, "재검토 후 승인", NOW)[1]   # 같은 내용 중복은 거부


def test_parse_crosscheck_strict():
    h = "a" * 64
    ok, e = JC.parse_crosscheck(f"/cross-check 175 approve {h} DART 3개년 직접 대조함\n종가도 확인")
    assert e is None and ok["pr"] == 175 and ok["verdict"] == "approve" and "종가도" in ok["text"]
    for bad in (f"/cross-check x approve {h} n", f"/cross-check 1 yes {h} n", "/cross-check 1 approve abc n", f"/cross-check 1 approve {h}", f"/cross-check 1 approve {h.upper()} n"):
        assert JC.parse_crosscheck(bad)[0] is None and JC.parse_crosscheck(bad)[1]
    assert JC.parse_crosscheck("/joint-vote a b c") == (None, None)
    assert JC.parse_crosscheck("그냥 댓글") == (None, None)


def mk(ticker, fetched, last):
    return {"kind": "market", "ticker": ticker, "fetched_at": fetched, "data": {"last_date": last}, "published_at": last}


def test_preflight_flags_intraday_market_evidence():
    assert P.intraday_market(mk("267260.KS", "2026-11-26T06:20:01+00:00", "2026-11-26"))        # 15:20 KST 장중
    assert not P.intraday_market(mk("267260.KS", "2026-11-26T08:45:03+00:00", "2026-11-26"))    # 17:45 KST 마감 후
    assert not P.intraday_market(mk("267260.KS", "2026-11-26T04:42:19+00:00", "2026-11-25"))    # 어제 일봉은 확정
    assert P.intraday_market(mk("VOO", "2026-11-26T15:00:00+00:00", "2026-11-26"))
    assert not P.intraday_market(mk("VOO", "2026-11-27T00:30:00+00:00", "2026-11-26"))


def test_preflight_catches_missing_source_and_kill_rules():
    a = v5()
    known = E.known_ids(os.path.join(ROOT, "data/ai"))
    a["status"] = "draft_unverified"
    a["satellite"][0]["evidence"][0]["source_id"] = "뉴스 제목 같은 것"
    a["satellite"][1].pop("kill_rules")
    errs = P.check(a, known)
    assert any("증거팩에 없는" in e for e in errs) and any("kill_rules 없음" in e for e in errs)
    # 장중 수집 시세를 근거로 쓰면 걸린다(원래 v5가 15:20 수집분을 썼음)
    b = v5()
    b["status"] = "draft_unverified"
    b["satellite"][0]["evidence"][0]["source_id"] = "src-e8328751dadce61a"
    assert any("장중" in e for e in P.check(b, known))


def test_committed_approved_analyses_pass_preflight():
    known = E.known_ids(os.path.join(ROOT, "data/ai"))
    for f in glob.glob(os.path.join(ROOT, "ai/analysis/*/*.json")):
        a = json.load(open(f, encoding="utf-8"))
        if a["status"] in ("cross_checked", "approved_for_decision"):
            assert P.check(a, known) == [], f


def test_cross_check_workflow_is_safe():
    t = open(os.path.join(ROOT, ".github/workflows/cross-check.yml"), encoding="utf-8").read()
    assert "secrets." not in t.replace("secrets.GITHUB_TOKEN", "")      # 비밀키를 쓰지 않는다
    assert "ref: main" in t and "FETCH_HEAD --" in t                    # 코드는 main, PR에서는 파일 하나만 데이터로
    assert "github.event.issue.number == 3" in t and "OWNER" in t and "COLLABORATOR" in t
    assert "pytest" in t and t.index("pytest") < t.index("git push")    # 테스트 통과 뒤에만 올린다
