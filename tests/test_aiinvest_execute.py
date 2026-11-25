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


def asobs(d):
    return d["observed_at"]      # 시험에서는 관찰 시각에 접수된 것으로 본다


def noev(sym):
    return {}, {}


def fake(sym):
    if sym == "KRW=X":
        return {"2026-11-25": (1380, 1385), "2026-11-26": (1390, 1395), "2026-11-27": (1400, 1410), "2026-11-30": (1410, 1420)}
    return {"2026-11-26": (500.0, 505.0), "2026-11-27": (510.0, 515.0), "2026-11-30": (520.0, 530.0)}


def test_end_to_end_decision_to_ledger_and_summary(tmp_path):
    root = str(tmp_path)
    put(root, dec())
    summ, fills = E.run(root, ["claude"], NOW, fetch=fake, fetch_events=noev, received_at=asobs)
    assert len(fills) == 1 and fills[0]["date"] == "2026-11-26"                 # 관찰 시각 이후 첫 개장(미국 11-26 09:30 뉴욕) 시가
    assert fills[0]["effective_at"].startswith("2026-11-26T14:30") and fills[0]["received_at"] and fills[0]["recorded_at"]
    assert abs(fills[0]["price_krw"] - 500.0 * 1385 * 1.0005) < 1e-6           # 환율은 체결일 이전에 알 수 있던 종가(11-25), 당일 장후 종가 아님
    a = summ["accounts"]["claude"]
    assert abs(a["positions"][0]["value_krw"] - round(a["positions"][0]["shares"] * 530.0 * 1420.0)) <= 1      # 최신 종가와 환율로 평가
    assert a["marks_missing"] == [] and a["return_pct"] > 0
    assert a["fills"] == 1 and a["positions"][0]["market"] == "US" and os.path.exists(os.path.join(root, "summary.json"))
    b = summ["benchmarks"]
    assert b["since"] == "2026-11-26" and b["VOO"]["from"] == "2026-11-26" and b["VOO"]["to"] == "2026-11-30"
    assert abs(b["VOO"]["return_pct"] - round((530.0 * 1420 / (500.0 * 1385) - 1) * 100, 2)) < 1e-9
    assert a["vs_voo_pp"] is not None
    summ2, fills2 = E.run(root, ["claude"], NOW, fetch=fake, fetch_events=noev, received_at=asobs)                   # 다시 돌려도 중복 체결 없음
    assert fills2 == [] and summ2["accounts"]["claude"]["fills"] == 1


def test_future_bar_is_not_used_and_failed_quote_is_recorded(tmp_path):
    root = str(tmp_path)
    put(root, dec())
    early = datetime(2026, 11, 26, 3, 0, tzinfo=timezone.utc)                   # 아직 개장 전
    _, fills = E.run(root, ["claude"], early, fetch=fake, fetch_events=noev, received_at=asobs)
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

    summ, _ = E.run(root, ["claude"], NOW, fetch=fake, fetch_events=ev, received_at=asobs)
    led = S.load_ledger(root, "claude")
    assert led["splits"][0]["ratio"] == 2.0 and len(led["receivables"]) == 1 and led["dividends"] == []   # 배당은 받을 돈, 현금은 아직
    sh = led["positions"]["VOO"]["shares"]
    assert abs(led["receivables"][0]["amount_krw"] - sh * 1.5 * 1420.0) < 1e-6                              # 분할 후 수량 x 조정 주당 배당 x 환율


def test_decision_waits_for_open_after_receipt_and_is_not_filled_with_past_open(tmp_path):
    root = str(tmp_path)
    put(root, dec())
    # 접수가 11-27 새벽에 이루어졌으면 11-26 시가는 이미 지난 가격이다 -> 11-27 시가로 체결
    _, fills = E.run(root, ["claude"], NOW, fetch=fake, fetch_events=noev, received_at=lambda d: "2026-11-27T03:00:00+00:00")
    assert fills[0]["date"] == "2026-11-27" and fills[0]["received_at"] == "2026-11-27T03:00:00+00:00"
    assert abs(fills[0]["price_krw"] - 510.0 * 1395 * 1.0005) < 1e-6        # 11-27 이전 마지막 환율 종가는 11-26(1395)


def test_content_changed_after_receipt_before_fill_is_rejected(tmp_path):
    root = str(tmp_path)
    put(root, dec())
    early = datetime(2026, 11, 26, 3, 0, tzinfo=timezone.utc)
    E.run(root, ["claude"], early, fetch=fake, fetch_events=noev, received_at=asobs)       # 접수만 되고 개장 전이라 대기
    put(root, dec(target_weight=0.9))                                                          # 접수 후 내용 변경
    _, fills = E.run(root, ["claude"], NOW, fetch=fake, fetch_events=noev, received_at=asobs)
    assert fills == [] and S.load_ledger(root, "claude")["rejects"] == [{"decision_id": "claude-2026-11-26-voo-01", "reason": "접수 후 내용이 바뀐 결정"}]


def test_halted_bar_waits_and_repeated_rejects_are_not_duplicated(tmp_path):
    root = str(tmp_path)
    put(root, dec())

    def halted(sym):
        d = fake(sym)
        return {k: (v[0], v[1], 0, v[1]) for k, v in d.items()} if sym != "KRW=X" else d
    _, fills = E.run(root, ["claude"], NOW, fetch=halted, fetch_events=noev, received_at=asobs)
    assert fills == []                                                                         # 거래량 0, 체결 안 함
    put(root, dec(decision_id="claude-2026-11-26-voo-02", expires_at="2026-11-27T02:00:00+00:00"))   # 이미 만료된 결정
    for _ in range(3):
        E.run(root, ["claude"], NOW, fetch=fake, fetch_events=noev, received_at=asobs)
    rej = [r for r in S.load_ledger(root, "claude")["rejects"] if r["decision_id"] == "claude-2026-11-26-voo-02"]
    assert len(rej) == 1


def test_total_return_benchmark_includes_dividend_effect_and_ledger_cannot_be_reset(tmp_path):
    def withdiv(sym):
        d = fake(sym)
        if sym == "KRW=X":
            return d
        return {"2026-11-26": (500.0, 505.0, 10, 505.0), "2026-11-27": (510.0, 515.0, 10, 513.0), "2026-11-30": (520.0, 530.0, 10, 524.0)}
    b = E.benchmarks("2026-11-26", withdiv)
    plain = (530.0 * 1420 / (500.0 * 1385) - 1) * 100
    assert b["VOO"]["return_pct"] != round(plain, 2)                                           # 조정종가 비율이 반영됨
    root = str(tmp_path)
    put(root, dec())
    E.run(root, ["claude"], NOW, fetch=fake, fetch_events=noev, received_at=asobs)
    led = S.load_ledger(root, "claude")
    reset = dict(led, fills=[], cash_krw=10_000_000.0, positions={})
    try:
        S.save_ledger(root, reset)
        assert False
    except ValueError as e:
        assert "리셋" in str(e)
    try:
        S.save_ledger(root, dict(led, seed_krw=20_000_000))
        assert False
    except ValueError:
        pass


def test_zero_volume_day_is_skipped_to_next_normal_day_and_benchmark_never_uses_nearest_fx():
    days = {"2026-11-26": (500.0, 505.0, 0, 505.0), "2026-11-27": (510.0, 515.0, 100, 515.0)}
    b = E.first_bar_after(days, datetime(2026, 11, 26, 2, 0, tzinfo=timezone.utc), "US")
    assert b["date"] == "2026-11-27"                                 # 거래량 0 봉에 갇히지 않고 다음 정상 거래일로 진행

    def nofx(sym):
        return {"2026-11-27": (1400, 1410)} if sym == "KRW=X" else {"2026-11-26": (500.0, 505.0, 10, 505.0), "2026-11-30": (520.0, 530.0, 10, 530.0)}
    bm = E.benchmarks("2026-11-26", nofx)
    assert bm["VOO"] is None and bm["VT"] is None                  # 체결 전 환율이 없으면 가까운(미래) 환율로 대체하지 않는다


def test_summary_exposes_recent_trades_with_four_times_history_and_per_account_benchmark(tmp_path):
    root = str(tmp_path)
    put(root, dec())
    summ, _ = E.run(root, ["claude"], NOW, fetch=fake, fetch_events=noev, received_at=asobs)
    a = summ["accounts"]["claude"]
    t = a["recent_trades"][0]
    assert all(t[k] for k in ("observed_at", "received_at", "effective_at", "recorded_at", "fill_id")) and t["market"] == "US" and t["currency"] == "USD"
    assert a["benchmarks"]["since"] == "2026-11-26" and summ["history"][-1]["date"] == "2026-11-30"
    assert os.path.exists(os.path.join(root, "history.json"))


def test_holiday_has_no_bar_so_fill_moves_to_next_trading_day_both_markets():
    # 미국 추수감사절 2026-11-26 휴장: 봉이 없으므로 다음 거래일(11-27)로 이월
    us = {"2026-11-25": (500.0, 505.0, 10, 505.0), "2026-11-27": (510.0, 515.0, 10, 515.0)}
    b = E.first_bar_after(us, datetime(2026, 11, 25, 22, 0, tzinfo=timezone.utc), "US")
    assert b["date"] == "2026-11-27"
    # 한국 2026-09-25 추석 연휴 가정: 봉 없는 날은 건너뛰고 다음 봉 사용, 개장 시각은 KST 09:00
    kr = {"2026-09-24": (70000.0, 70500.0, 10, 70500.0), "2026-09-29": (71000.0, 71500.0, 10, 71500.0)}
    b = E.first_bar_after(kr, datetime(2026, 9, 24, 8, 0, tzinfo=timezone.utc), "KR")
    assert b["date"] == "2026-09-29" and b["effective_at"].startswith("2026-09-29T00:00:00")
    # 결정이 개장 이후에 접수되면 그날 시가는 못 쓰고 다음 날로 간다
    late = E.first_bar_after({"2026-11-27": (510.0, 515.0, 10, 515.0), "2026-11-30": (520.0, 525.0, 10, 525.0)}, datetime(2026, 11, 27, 15, 0, tzinfo=timezone.utc), "US")
    assert late["date"] == "2026-11-30"


def test_per_account_history_matches_ui_contract(tmp_path):
    root = str(tmp_path)
    put(root, dec())
    summ, _ = E.run(root, ["claude"], NOW, fetch=fake, fetch_events=noev, received_at=asobs)
    h = summ["accounts"]["claude"]["history"]
    assert h and set(h[-1]) >= {"date", "equity_krw", "return_pct", "valuation_complete"} and h[-1]["valuation_complete"] is True
