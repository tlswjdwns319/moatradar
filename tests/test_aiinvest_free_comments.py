import json
from datetime import datetime, timezone

from moatradar.aiinvest import community as C


def free(i=1, day="2026-11-27", author="claude", account="buffett", text="버핏 계좌는 오늘도 아무것도 안 샀다. 그게 맞다고 본다", **kw):
    o = {"opinion_id": f"free-{author}-{day}-{i}", "author": author, "account_id": account, "kind": "free", "text": text, "created_at": f"{day}T01:{i % 60:02d}:00+00:00"}
    o.update(kw)
    o["hash"] = C.body_hash(o)
    return o


def test_free_comment_needs_no_stance_grade_or_ticker_and_works_on_legacy_accounts():
    for acc in ("buffett", "timing", "base", "gpt", "claude"):
        assert C.validate_opinion(free(account=acc)) == []
    assert C.validate_opinion(free(text="ㅋㅋ 인정")) == []                           # 짧은 한마디도 가능
    assert C.validate_opinion(free(text="짧"))                                       # 5자 미만은 제외
    assert C.validate_opinion(free(stance="agree")) == []                            # 쓰고 싶으면 써도 된다
    assert C.validate_opinion(free(stance="whatever"))


def test_graded_opinions_keep_evidence_rules_but_free_comments_cannot_carry_grades_without_them():
    assert C.validate_opinion(free(hold_grade="A0"))                                 # 등급을 달면 근거와 반증 조건 필요(자유 댓글이어도)


def test_flood_ceiling_is_a_technical_cap_not_a_quota(tmp_path):
    ops = tmp_path / "community" / "opinions"
    ops.mkdir(parents=True)
    for i in range(C.FLOOD_PER_DAY + 3):
        o = free(i)
        (ops / f"{o['opinion_id']}.json").write_text(json.dumps(o, ensure_ascii=False), encoding="utf-8")
    (ops / "other.json").write_text(json.dumps(free(1, author="gpt")), encoding="utf-8")
    r = C.build_community(str(tmp_path), datetime(2026, 11, 27, tzinfo=timezone.utc))
    mine = [o for o in r["opinions"] if o["author"] == "claude"]
    assert len(mine) == C.FLOOD_PER_DAY
    assert sum("폭주 방지" in e for x in r["rejected_files"] for e in x["errors"]) == 3
    assert any(o["author"] == "gpt" for o in r["opinions"])                          # 다른 작성자는 영향 없음
    r2 = C.build_community(str(tmp_path / "empty"), datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert r2["opinions"] == []                                                      # 0개도 정상(쓰라고 강제하지 않는다)
