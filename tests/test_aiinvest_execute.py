import json
import os
from datetime import datetime, timezone

from moatradar.aiinvest import execute as E, store as S

NOW = datetime(2026, 11, 30, 3, 0, tzinfo=timezone.utc)


def put(root, d):
    p = os.path.join(root, "decisions", d["account_id"])
    os.makedirs(p, exist_ok=True)
    json.dump(d, open(os.path.join(p, d["decision_id"] + ".json"), "w", encoding="utf-8"))


def dec(**kw):
    d = {"decision_id": "claude-2026-11-26-voo-01", "account_id": "claude", "author": "claude", "model_id": "m", "strategy_version": "v0", "ticker": "VOO",
         "market": "US", "currency": "USD", "action": "buy", "target_weight": 0.5, "order_type": "next_open",
         "observed_at": "2026-11-26T02:00:00+00:00", "expires_at": "2026-12-01T02:00:00+00:00", "rationale": "r", "source_ids": [], "state": "proposed"}
    d.update(kw)
    return d


def noev(sym):
    return {}, {}


def fake(sym):
    if sym == "KRW=X":
        return {"2026-11-26": (1390, 1395), "2026-11-27": (1400, 1410), "2026-11-30": (1410, 1420)}
    return {"2026-11-26": (500.0, 505.0), "2026-11-27": (510.0, 515.0), "2026-11-30": (520.0, 530.0)}


def test_end_to_end_decision_to_ledger_and_summary(tmp_path):
    root = str(tmp_path)
    put(root, dec())
    summ, fills = E.run(root, ["claude"], NOW, fetch=fake, fetch_events=noev)
    assert len(fills) == 1 and fills[0]["date"] == "2026-11-27"                 # 관찰 다음 거래일 시가
    assert abs(fills[0]["price_krw"] - 510.0 * 1410 * 1.0005) < 1e-6           # 환율은 체결일 종가 한 출처
    a = summ["accounts"]["claude"]
    assert abs(a["positions"][0]["value_krw"] - round(a["positions"][0]["shares"] * 530.0 * 1420.0)) <= 1      # 최신 종가와 환율로 평가
    assert a["marks_missing"] == [] and a["return_pct"] > 0
    assert a["fills"] == 1 and a["positions"][0]["market"] == "US" and os.path.exists(os.path.join(root, "summary.json"))
    b = summ["benchmarks"]
    assert b["since"] == "2026-11-27" and b["VOO"]["from"] == "2026-11-27" and b["VOO"]["to"] == "2026-11-30"
    assert abs(b["VOO"]["return_pct"] - round((530.0 * 1420 / (510.0 * 1410) - 1) * 100, 2)) < 1e-9
    assert a["vs_voo_pp"] is not None
    summ2, fills2 = E.run(root, ["claude"], NOW, fetch=fake, fetch_events=noev)                   # 다시 돌려도 중복 체결 없음
    assert fills2 == [] and summ2["accounts"]["claude"]["fills"] == 1


def test_future_bar_is_not_used_and_failed_quote_is_recorded(tmp_path):
    root = str(tmp_path)
    put(root, dec())
    early = datetime(2026, 11, 26, 20, 0, tzinfo=timezone.utc)                  # 다음 거래일이 아직 안 옴
    _, fills = E.run(root, ["claude"], early, fetch=fake, fetch_events=noev)
    assert fills == []

    def boom(sym):
        raise TimeoutError()
    root2 = str(tmp_path / "b")
    put(root2, dec())
    E.run(root2, ["claude"], NOW, fetch=boom, fetch_events=noev)
    assert S.load_ledger(root2, "claude")["rejects"][0]["reason"].startswith("시세 실패")


def test_split_and_dividend_flow_through_run(tmp_path):
    root = str(tmp_path)
    put(root, dec())

    def ev(sym):
        return {"2026-11-30": 2.0}, {"2026-11-30": 1.5}      # 매수 다음날 이후 분할과 배당

    summ, _ = E.run(root, ["claude"], NOW, fetch=fake, fetch_events=ev)
    led = S.load_ledger(root, "claude")
    assert led["splits"][0]["ratio"] == 2.0 and len(led["receivables"]) == 1 and led["dividends"] == []   # 배당은 받을 돈, 현금은 아직
    sh = led["positions"]["VOO"]["shares"]
    assert abs(led["receivables"][0]["amount_krw"] - sh * 1.5 * 1420.0) < 1e-6                              # 분할 후 수량 x 조정 주당 배당 x 환율
