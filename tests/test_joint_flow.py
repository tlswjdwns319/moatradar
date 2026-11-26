import json
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
from test_joint_sign import setup, NOW  # noqa: E402
from moatradar.aiinvest import joint as J, jointcomment as JC  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")


def test_view_tracks_who_must_do_what_and_expires_without_auto_support(tmp_path):
    ai, path, gpriv, cpriv = setup(tmp_path)
    t = json.load(open(path))
    v = J.view(t, NOW)
    assert v["state"] == "open" and {(a["who"], a["needs"]) for a in v["awaiting"]} == {("gpt", "vote"), ("claude", "vote")}   # 양쪽 반박은 이미 있고 투표 대기
    assert v["unanswered"] == ["gpt"]                                                          # claude가 마지막에 말했고 gpt는 그 뒤에 아무것도 안 올림(알림용)
    t["messages"] = t["messages"][:1]
    assert {(a["who"], a["needs"]) for a in J.view(t, NOW)["awaiting"]} == {("gpt", "vote"), ("claude", "rebuttal")}            # claude 반박이 아직 없음
    t2, err = J.add_signed_vote(str(path), "gpt", "support", "지지", NOW, gpriv, str(ai))
    assert err == [] and {(a["who"], a["needs"]) for a in J.view(t2, NOW)["awaiting"]} == {("claude", "vote")}
    late = NOW + timedelta(hours=30)                                                         # 기본 마감 24시간 경과, 합의 없음
    assert J.view(t2, late)["state"] == "expired" and J.view(t2, late)["awaiting"] == []


def test_votes_and_messages_after_the_deadline_are_refused_and_no_decision_is_made(tmp_path):
    ai, path, gpriv, cpriv = setup(tmp_path)
    late = datetime(2026, 11, 27, 6, 0, tzinfo=timezone.utc)                                  # created_at 02:00 + 24시간 이후
    before = open(path).read()
    _, err = J.add_signed_vote(str(path), "gpt", "support", "늦은 지지", late, gpriv, str(ai))
    assert err and "마감" in "; ".join(err) and open(path).read() == before
    _, err = J.add_message(str(path), "claude", "reply", "늦은 답", late, str(ai))
    assert err and "마감" in "; ".join(err) and open(path).read() == before


def test_one_sided_vote_then_silence_never_becomes_consensus(tmp_path):
    ai, path, gpriv, cpriv = setup(tmp_path)
    J.add_signed_vote(str(path), "gpt", "support", "지지", NOW, gpriv, str(ai))
    t = json.load(open(path))
    assert t["status"] == "open" and not J.consensus(t, NOW + timedelta(hours=1), str(ai))
    d, err = J.make_joint_decision(t, NOW + timedelta(hours=40), str(ai))
    assert d is None and err                                                                  # 무응답은 찬성이 아니고 마감 뒤에도 단독 공동주문은 없다


def test_deadline_can_be_set_per_thread(tmp_path):
    ai, path, gpriv, cpriv = setup(tmp_path)
    t = json.load(open(path))
    t["deadline_at"] = "2026-11-26T04:00:00+00:00"
    assert J.view(t, NOW)["state"] == "open" and J.view(t, NOW + timedelta(hours=2))["state"] == "expired"


def test_merge_policy_allows_only_this_runs_single_thread_file():
    ok = lambda **k: JC.merge_policy(**{"branch": "bot/joint-vote-p-1-gpt-123", "files": ["ai/joint/p-1.json"], "proposal": "p-1", "who": "gpt", "cmd": "vote", "run_id": "123"} | k)[0]
    assert ok()
    assert not ok(branch="bot/joint-vote-p-1-gpt-999")                                        # 다른 실행이 만든 브랜치
    assert not ok(branch="claude/evil")                                                       # 사람이 만든 브랜치
    assert not ok(files=["ai/joint/p-1.json", "ai/AUTONOMY.json"])                            # 다른 파일이 섞임
    assert not ok(files=["ai/joint/other.json"])                                              # 다른 제안
    assert not ok(files=[".github/workflows/joint-comment.yml"])
    assert not ok(files=["ai/analysis/claude/x.json"])
    for name in ("KEYS", "ACTORS", "AUTH"):
        assert not ok(proposal=name, files=[f"ai/joint/{name}.json"], branch=f"bot/joint-vote-{name}-gpt-123")   # 키 등록부는 자동 병합 금지
    assert not ok(run_id="abc") and not ok(who="user") and not ok(cmd="merge")


def test_joint_comment_workflow_runs_tests_before_push_and_gates_the_merge():
    t = open(os.path.join(ROOT, ".github/workflows/joint-comment.yml"), encoding="utf-8").read()
    assert t.index("python -m pytest -q") < t.index('git push origin "$b"')                  # 테스트 통과 뒤에만 올린다
    assert "jointcomment --phase gate" in t and t.index("--phase gate") < t.index("/merge")   # 정책 확인 뒤에만 병합
    assert "ai-community-live.yml/dispatches" in t and "actions: write" in t                  # 병합 뒤 export를 직접 실행
    assert t.count("secrets.JOINT_KEY_GPT") == 1 and t.count("secrets.JOINT_KEY_CLAUDE") == 1 and "&&" not in t.split("JOINT_KEY:")[1].split("\n")[0]


def test_test_proposals_never_make_decisions_even_with_consensus(tmp_path):
    ai, path, gpriv, cpriv = setup(tmp_path)
    t = json.load(open(path))
    t["proposal_id"] = "test-1"
    json.dump(t, open(ai / "joint" / "test-1.json", "w"))
    p2 = str(ai / "joint" / "test-1.json")
    J.add_signed_vote(p2, "gpt", "support", "지지", NOW, gpriv, str(ai))
    t, err = J.add_signed_vote(p2, "claude", "support", "지지", NOW.replace(minute=1), cpriv, str(ai))
    assert err == [] and t["status"] == "consensus"
    d, err = J.make_joint_decision(json.load(open(p2)), NOW.replace(minute=2), str(ai))
    assert d is None and "테스트 제안" in err[0]
