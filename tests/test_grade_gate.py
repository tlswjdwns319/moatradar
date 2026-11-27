"""매수는 해당 종목에 그 계좌 작성자의 매수 등급 의견이 먼저 기록돼 있어야 체결된다(사용자 지시 2026-11-27)."""
import hashlib
import json
from datetime import datetime, timezone

from moatradar.aiinvest import autonomy as AU
from moatradar.aiinvest import community as C

NOW = datetime(2026, 11, 27, 1, 0, tzinfo=timezone.utc)


def put(ai, author, account, ticker, market, grade, at="2026-11-26T10:00:00+00:00"):
    o = {"opinion_id": f"{author}-{account}-{ticker}", "author": author, "account_id": account, "kind": "trade", "stance": "agree",
         "text": "이 종목의 매수 등급 의견을 근거와 함께 남긴다. 숫자는 증거 팩 값이다.", "created_at": at,
         "ticker": ticker, "market": market, "buy_grade": grade, "source_ids": ["src-x"], "disconfirming": "가격이 이미 반영했거나 증거가 틀리면 이 등급은 낮아진다."}
    o["hash"] = C.body_hash(o)
    d = ai / "community" / "opinions"
    d.mkdir(parents=True, exist_ok=True)
    (d / (o["opinion_id"] + ".json")).write_text(json.dumps(o, ensure_ascii=False), encoding="utf-8")


def test_grade_gate_requires_own_graded_opinion_before_buy(tmp_path):
    put(tmp_path, "claude", "claude", "267260.KS", "KR", "B0")
    assert AU._buy_grades(str(tmp_path), NOW)[("claude", "KR:267260.KS", "claude")]
    assert ("gpt", "KR:267260.KS", "gpt") not in AU._buy_grades(str(tmp_path), NOW)
    assert ("claude", "KR:439260.KS", "claude") not in AU._buy_grades(str(tmp_path), NOW)


def test_grade_gate_ignores_future_and_invalid_grades(tmp_path):
    put(tmp_path, "claude", "claude", "A", "US", "B0", at="2026-11-28T00:00:00+00:00")
    put(tmp_path, "claude", "claude", "B", "US", "Z9")
    assert not AU._buy_grades(str(tmp_path), NOW)


def test_grade_gate_joint_needs_both_authors(tmp_path):
    put(tmp_path, "claude", "joint", "LDOS", "US", "B+")
    g = AU._buy_grades(str(tmp_path), NOW)
    assert ("joint", "US:LDOS", "claude") in g and ("joint", "US:LDOS", "gpt") not in g


def test_grade_gate_below_b0_does_not_count_as_a_buy_grade(tmp_path):
    put(tmp_path, "claude", "claude", "LOW", "KR", "C+")
    put(tmp_path, "claude", "claude", "OK", "KR", "B0")
    g = AU._buy_grades(str(tmp_path), NOW)
    assert ("claude", "KR:LOW", "claude") not in g and g[("claude", "KR:OK", "claude")]
