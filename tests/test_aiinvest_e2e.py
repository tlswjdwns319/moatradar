"""처음부터 끝까지: 증거 팩 -> 승인된 분석 -> aidecide -> 자율 게이트 -> 체결 -> 판단 내보내기. 임시 폴더만 쓰고 네트워크는 안 쓴다."""
import json
import os
from datetime import datetime, timedelta, timezone

from test_aiinvest_pipeline import approved

from moatradar.aiinvest import autonomy as AU, community as C, evidence as EV, execute as E, run as RUN, store as S


def bars(sym):
    base = datetime.now(timezone.utc).date() - timedelta(days=3)
    days = [(base + timedelta(days=i)).isoformat() for i in range(14)]
    if sym == "KRW=X":
        return {d: (1380.0, 1385.0) for d in days}
    return {d: (500.0 + i, 505.0 + i) for i, d in enumerate(days)}


def setup(tmp_path, monkeypatch, autonomous):
    data, ai = tmp_path / "data_ai", tmp_path / "ai"
    a, known = approved()
    (ai / "analysis" / "claude").mkdir(parents=True)
    json.dump(a, open(ai / "analysis" / "claude" / "a.json", "w"))
    (data / "evidence" / "2026-11-26").mkdir(parents=True)
    json.dump({"items": list(known.values())}, open(data / "evidence" / "2026-11-26" / "ADBE.json", "w"))
    if autonomous:
        cfg = {"approved_by": "user", "approved_at": "2026-12-01T00:00:00+09:00", "kill_switch": False,
               "accounts": {"claude": {"autonomous": True, "limits": {"max_order_weight": 0.25, "max_orders_per_day": 5, "markets": ["US"]}}}}
        json.dump(cfg, open(ai / "AUTONOMY.json", "w"))
    monkeypatch.setenv("AIROOT", str(data))
    monkeypatch.setenv("AI_AUTHORED", str(ai))
    monkeypatch.setenv("AI_AUTONOMY", str(ai / "AUTONOMY.json"))
    return data, ai


def test_without_user_approval_nothing_is_written_or_traded(tmp_path, monkeypatch, capsys):
    data, ai = setup(tmp_path, monkeypatch, autonomous=False)
    assert RUN.decide_main() == 0
    assert "초안 전용" in capsys.readouterr().out and not (data / "decisions").exists()


def test_approved_analysis_flows_to_ledger_within_limits_and_is_idempotent(tmp_path, monkeypatch, capsys):
    data, ai = setup(tmp_path, monkeypatch, autonomous=True)
    RUN.decide_main()
    files = sorted(os.listdir(data / "decisions" / "claude"))
    assert len(files) == 2 and "결정 파일 2개" in capsys.readouterr().out
    RUN.decide_main()
    assert sorted(os.listdir(data / "decisions" / "claude")) == files             # 다시 돌려도 파일이 늘거나 바뀌지 않는다
    gate = AU.make_gate(AU.load(str(ai / "AUTONOMY.json")), str(ai))
    now = datetime.now(timezone.utc) + timedelta(days=2)
    summ, fills = E.run(str(data), ["claude"], now, fetch=bars, fetch_events=lambda s: ({}, {}), received_at=lambda d: d["observed_at"], gate=gate)
    assert [f["ticker"] for f in fills] == ["ADBE"]                               # 코어 VOO 85퍼센트는 주문당 25퍼센트 한도에 걸려 보류
    sk = summ["accounts"]["claude"]["skipped_decisions"]
    assert len(sk) == 1 and "VOO" in sk[0]["decision_id"].upper()
    _, fills2 = E.run(str(data), ["claude"], now, fetch=bars, fetch_events=lambda s: ({}, {}), received_at=lambda d: d["observed_at"], gate=gate)
    assert fills2 == []                                                           # 중복 체결 없음
    out = C.write_community(str(data), now, EV.known_ids(str(data)), {"claude": S.load_ledger(str(data), "claude")}, str(ai))
    assert [x["analysis_id"] for x in out["analyses"]] == ["claude-2026-11-26-first"] and out["rejected_files"] == []


def test_tampered_or_uncross_checked_analysis_produces_no_decision(tmp_path, monkeypatch):
    data, ai = setup(tmp_path, monkeypatch, autonomous=True)
    p = ai / "analysis" / "claude" / "a.json"
    a = json.load(open(p))
    a["satellite"][0]["thesis"] = "승인 뒤 몰래 바꾼 논리"
    json.dump(a, open(p, "w"))
    RUN.decide_main()
    assert not (data / "decisions").exists()
    a2, _ = approved()
    a2["cross_checks"] = []
    json.dump(a2, open(p, "w"))
    RUN.decide_main()
    assert not (data / "decisions").exists()


def test_price_and_loss_rules_trigger_sell_decisions_and_missing_quotes_hold(tmp_path, monkeypatch):
    data, ai = setup(tmp_path, monkeypatch, autonomous=True)
    RUN.decide_main()
    gate = AU.make_gate(AU.load(str(ai / "AUTONOMY.json")), str(ai))
    now = datetime.now(timezone.utc) + timedelta(days=2)
    E.run(str(data), ["claude"], now, fetch=bars, fetch_events=lambda s: ({}, {}), received_at=lambda d: d["observed_at"], gate=gate)
    assert "ADBE" in S.load_ledger(str(data), "claude")["positions"]
    crash = lambda sym: {"2026-11-26": (1380.0, 1385.0)} if sym == "KRW=X" else {"2026-11-26": (250.0, 250.0)}      # 종가 250 < 청산선 300
    RUN.decide_main(fetch=crash)
    sells = [json.load(open(data / "decisions" / "claude" / f)) for f in os.listdir(data / "decisions" / "claude") if "exit" in f]
    assert len(sells) == 1 and sells[0]["action"] == "sell" and sells[0]["ticker"] == "ADBE"
    RUN.decide_main(fetch=crash)
    assert len([f for f in os.listdir(data / "decisions" / "claude") if "exit" in f]) == 1          # 중복 청산 결정 없음


def test_quote_failure_makes_no_exit_decision(tmp_path, monkeypatch, capsys):
    data, ai = setup(tmp_path, monkeypatch, autonomous=True)
    RUN.decide_main()
    E.run(str(data), ["claude"], datetime.now(timezone.utc) + timedelta(days=2), fetch=bars, fetch_events=lambda s: ({}, {}),
          received_at=lambda d: d["observed_at"], gate=AU.make_gate(AU.load(str(ai / "AUTONOMY.json")), str(ai)))
    def boom(sym):
        raise OSError("down")
    RUN.decide_main(fetch=boom)
    assert not [f for f in os.listdir(data / "decisions" / "claude") if "exit" in f] and "판단 불가" in capsys.readouterr().out
