import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
from test_aiinvest_pipeline import write_joint_analyses
from moatradar.aiinvest import joint as J, sign as S

ISO = "2026-11-26T02:00:00+00:00"
NOW = datetime(2026, 11, 26, 3, 0, tzinfo=timezone.utc)


def setup(tmp_path):
    ai = tmp_path / "ai"
    (ai / "joint").mkdir(parents=True)
    (gpriv, gpub), (cpriv, cpub) = S.generate(), S.generate()
    json.dump({"keys": {"gpt": {"public": gpub, "fingerprint": S.fingerprint(gpub)}, "claude": {"public": cpub, "fingerprint": S.fingerprint(cpub)}},
               "custody_attested_by": "user", "custody_attested_at": ISO, "custody_note": "GPT 비밀키는 GPT 환경에, Claude 비밀키는 Claude 환경에만 있다고 확인함"}, open(ai / "joint" / "KEYS.json", "w"))
    refs = write_joint_analyses(ai)
    t = {"proposal_id": "p-1", "proposer": "claude", "created_at": ISO,
         "order": {"ticker": "NVDA", "market": "US", "currency": "USD", "action": "buy", "target_weight": 0.05, "order_type": "next_open", "expires_at": "2026-11-28T02:00:00+00:00", "strategy_version": "joint-v0"},
         "analyses": refs,
         "messages": [{"n": 1, "author": "gpt", "kind": "rebuttal", "at": "2026-11-26T02:10:00+00:00", "text": "gpt 반박: 근거가 약하다"},
                      {"n": 2, "author": "claude", "kind": "rebuttal", "at": "2026-11-26T02:11:00+00:00", "text": "claude 반박: 밸류에이션이 높다"}], "votes": [], "status": "open"}
    path = ai / "joint" / "p-1.json"
    json.dump(t, open(path, "w"))
    return ai, path, gpriv, cpriv


def test_two_signed_votes_reach_consensus_and_make_a_joint_decision(tmp_path):
    ai, path, gpriv, cpriv = setup(tmp_path)
    t, err = J.add_signed_vote(str(path), "gpt", "support", "지지 gpt", NOW, gpriv, str(ai))
    assert err == [] and t["status"] == "open"                                           # 한쪽 표만으로는 합의 아님
    t, err = J.add_signed_vote(str(path), "claude", "support", "지지 claude", NOW.replace(minute=1), cpriv, str(ai))
    assert err == [] and t["status"] == "consensus"
    d, err = J.make_joint_decision(json.load(open(path)), NOW.replace(minute=2), str(ai))
    assert err == [] and d["account_id"] == "joint" and d["state"] == "approved" and len(d["approvals"]) == 2     # 양쪽 서명 찬성이면 승인된 공동 결정이 나온다


def test_wrong_key_unregistered_stance_and_early_vote_are_refused(tmp_path):
    ai, path, gpriv, cpriv = setup(tmp_path)
    before = open(path).read()
    _, err = J.add_signed_vote(str(path), "gpt", "support", "남의 키", NOW, cpriv, str(ai))      # claude 키로 gpt 서명 시도
    assert err and "다름" in err[0] and open(path).read() == before
    _, err = J.add_signed_vote(str(path), "gpt", "maybe", "찬반 오류", NOW, gpriv, str(ai))
    assert err
    _, err = J.add_signed_vote(str(path), "gpt", "support", "키 형식", NOW, "not-base64!", str(ai))
    assert err and open(path).read() == before
    t = json.load(open(path))
    t["messages"] = t["messages"][:1]                                                    # claude 반박이 없는 상태
    json.dump(t, open(path, "w"))
    _, err = J.add_signed_vote(str(path), "gpt", "support", "반박 전 투표", NOW, gpriv, str(ai))
    assert err and any("반박" in e for e in err)


def test_cli_needs_env_key_and_safe_proposal_name(tmp_path, monkeypatch):
    from moatradar.__main__ import main
    monkeypatch.delenv("JOINT_KEY", raising=False)
    assert main(["jointsign", "--proposal", "p-1", "--who", "gpt", "--stance", "support", "--reason", "x"]) == 2
    monkeypatch.setenv("JOINT_KEY", "abc")
    assert main(["jointsign", "--proposal", "../x", "--who", "gpt", "--stance", "support", "--reason", "x"]) == 2


def test_workflow_never_prints_keys_and_only_writes_a_branch():
    s = open(".github/workflows/joint-sign.yml", encoding="utf-8").read()
    assert "echo" not in s.split("Sign vote")[1].split("Branch and PR")[0]
    assert s.count("secrets.JOINT_KEY") == 2 and "inputs.who == 'gpt'" in s
    assert "git push origin \"$b\"" in s and "push origin main" not in s and "push-data.sh" not in s
    assert "workflow_dispatch" in s and "schedule" not in s and "pull_request" not in s.split("on:")[1].split("permissions:")[0]
