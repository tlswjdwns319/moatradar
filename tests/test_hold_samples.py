import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hold_samples  # noqa: E402


def test_hold_sell_sample_fixture_matches_code_and_covers_every_case(monkeypatch):
    from moatradar import paper as P
    monkeypatch.setattr(P, "DROP_SELL", 60)   # 다른 테스트가 바꿔 둔 값에 기대지 않는다
    monkeypatch.setattr(P, "SELL_WATCH_FROM", 45)
    built = hold_samples.build()
    saved = json.loads((Path(__file__).parent / "fixtures" / "hold_sell_samples.json").read_text(encoding="utf-8"))
    assert json.loads(json.dumps(built, ensure_ascii=False, sort_keys=True)) == saved, "표본이 코드와 다르다: python tests/hold_samples.py --write"
    b, f = saved["base"], saved["buffett"]
    assert b["sell_states"]["DDD"]["state"] == "D" and b["sell_states"]["FFF"]["state"] == "F" and b["sell_states"]["NNN"]["state"] is None
    assert b["hold_grades"]["MMM"]["unrated"] and b["sell_states"]["MMM"]["state"] is None            # 자료 누락: 미평가, 배지 없음
    assert b["sell_states"]["MDE"]["state"] == "F" and b["sell_states"]["ZZZ"]["state"] == "F"          # 갑작스런 강제 정리는 D 없이 F
    assert {b["hold_grades"][t]["label"] for t in ("VOO", "GLD", "SGOV")} == {"보유평가 미정", "현금 대기용"}
    assert f["sell_states"]["BDD"]["state"] == "D" and f["sell_states"]["BFF"]["state"] == "F"
    assert f["hold_grades"]["BCC"]["grade"] == "C0" and f["hold_grades"]["BCC"]["missing"]            # 자료가 비어도 확인된 매도 조건은 경고
    assert any(t["side"] == "SELL" for t in b["recent_trades"]) and any(t["side"] == "SELL" for t in f["recent_trades"])   # 매도 완료
    assert "표시용" in saved["_note"]


def test_swap_target_is_f_off_hours_and_sold_in_hours_without_display_mutating_ledger(monkeypatch):
    import copy
    from moatradar import paper as P
    monkeypatch.setattr(P, "DROP_SELL", 60)
    monkeypatch.setattr(P, "SELL_WATCH_FROM", 45)
    led, s = hold_samples.swap_case(23)   # 매매 시간 밖: 교체 판단은 실행 안 되고 표시만 한다
    assert "H0" in led["positions"] and not [t for t in led["trades"] if t["side"] == "SELL"]
    assert s["sell_states"]["H0"]["state"] == "F" and "교체" in s["sell_states"]["H0"]["reasons"][0]
    assert all(s["sell_states"][f"H{i}"]["state"] is None for i in range(1, 8))   # 교체 대상은 한 종목
    # 표시 계산은 장부와 거래를 바꾸지 않는다
    before = copy.deepcopy({k: led[k] for k in ("positions", "trades", "dropped", "plans", "cash")})
    sw = P.swap_pair(led, ["NEW"], {"NEW": (True, "")}, {**{f"H{i}": dict(hold_samples.OK, fcfy=0.03) for i in range(8)}, "NEW": dict(hold_samples.OK, fcfy=0.12)}, "2026-11-25")
    P.sell_state("buffett", led, "H0", dict(hold_samples.OK, fcfy=0.03), sw)
    assert before == {k: led[k] for k in before}
    led2, s2 = hold_samples.swap_case(16)   # 매매 시간 안: 실제로 교체 매도가 일어나고 매도 완료가 남는다
    assert "H0" not in led2["positions"] and any(t["ticker"] == "H0" and t["side"] == "SELL" and "교체" in t["reason"] for t in led2["trades"])
    assert "H0" not in s2["sell_states"]
