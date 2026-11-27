"""공동 모의체결 종단간(합성 종목, 격리 장부): 양측 서명과 지정가 조건이 모두 맞을 때만 체결 1건, 아니면 0건."""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
from test_joint_sign import setup, NOW  # noqa: E402
from test_aiinvest_execute import fake, noev, put  # noqa: E402
from test_aiinvest_intraday import LIVE, quote_at  # noqa: E402
from moatradar.aiinvest import execute as E, joint as J  # noqa: E402


def limit_thread(path, limit=520.0):
    t = json.load(open(path))
    t["order"].update({"order_type": "limit", "limit_price": limit, "expires_at": "2026-12-02T02:00:00+00:00"})
    json.dump(t, open(path, "w"))


def run_live(root, price):
    return E.run(root, ["joint"], LIVE, fetch=fake, fetch_events=noev, quote=quote_at(price))


def decide(path, ai):
    d, err = J.make_joint_decision(json.load(open(path)), NOW.replace(minute=2), str(ai))
    return d, err


def test_both_signatures_and_limit_met_fill_once(tmp_path):
    ai, path, gpriv, cpriv = setup(tmp_path)
    limit_thread(path)
    J.add_signed_vote(str(path), "gpt", "support", "지지 gpt", NOW, gpriv, str(ai))
    J.add_signed_vote(str(path), "claude", "support", "지지 claude", NOW.replace(minute=1), cpriv, str(ai))
    d, err = decide(path, ai)
    assert err == [] and d["order_type"] == "limit" and len(d["approvals"]) == 2
    root = str(tmp_path / "data")
    put(root, d)
    _, fills = run_live(root, 530.0)
    assert fills == []                                                 # 현재가가 지정가 위면 0건
    _, fills = run_live(root, 510.0)
    assert len(fills) == 1 and fills[0]["ticker"] == "NVDA"           # 조건 충족이면 1건
    _, fills = run_live(root, 505.0)
    assert fills == []                                                 # 다시 돌려도 중복 체결 없음


def test_one_sided_signature_makes_no_decision_and_no_fill(tmp_path):
    ai, path, gpriv, cpriv = setup(tmp_path)
    limit_thread(path)
    J.add_signed_vote(str(path), "gpt", "support", "지지 gpt", NOW, gpriv, str(ai))
    d, err = decide(path, ai)
    assert d is None and err
    root = str(tmp_path / "data")
    os.makedirs(os.path.join(root, "decisions", "joint"), exist_ok=True)
    _, fills = run_live(root, 400.0)
    assert fills == []


def test_oppose_vote_makes_no_decision(tmp_path):
    ai, path, gpriv, cpriv = setup(tmp_path)
    limit_thread(path)
    J.add_signed_vote(str(path), "gpt", "support", "지지 gpt", NOW, gpriv, str(ai))
    J.add_signed_vote(str(path), "claude", "oppose", "반대 claude", NOW.replace(minute=1), cpriv, str(ai))
    d, err = decide(path, ai)
    assert d is None and err
