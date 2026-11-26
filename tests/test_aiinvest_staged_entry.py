"""분할 진입: 목표 비중은 도달할 모양이고, 하루에 새로 사는 총량은 시드의 3퍼센트로 묶인다.
첫날 70퍼센트를 한 번에 사는 구조가 아니라 매일 조금씩 목표에 다가간다. 임시 폴더만 쓰고 네트워크는 안 쓴다."""
import json
import os
from datetime import datetime, timedelta, timezone

from test_aiinvest_pipeline import NOW, approved

from moatradar.aiinvest import decision as D, ledger as L, rules as R, run as RUN

SEED = L.SEED_KRW


def plan_of():
    a, known = approved()
    ds, err = R.entry_decisions(a, NOW, known)
    assert err == []
    return a, ds


def fill(ticker, amount, day, decision_id=None, side="buy"):
    return {"fill_id": f"f-{ticker}-{day}", "decision_id": decision_id or f"claude-x-{ticker.lower()}-buy-{day.replace('-', '')}", "ticker": ticker,
            "side": side, "amount_krw": float(amount), "recorded_at": f"{day}T05:00:00+00:00", "date": day}


def test_first_day_buys_at_most_three_percent_of_seed_pro_rata_in_krw_amounts():
    a, plan = plan_of()
    led = L.new_ledger("claude")
    ds, err = R.stage_entries(plan, led, NOW)
    assert err == [] and [d["ticker"] for d in ds] == ["VOO", "ADBE"]
    assert all("target_weight" not in d and d["target_amount"] > 0 and D.validate_decision(d, NOW) == [] for d in ds)
    total = sum(d["target_amount"] for d in ds)
    assert 0.0299 * SEED <= total <= 0.03 * SEED                                         # 하루 총량 3퍼센트(원 단위 내림 오차만)
    v, s = ds[0]["target_amount"], ds[1]["target_amount"]
    assert abs(v / (v + s) - 0.85 / 0.925) < 0.001                                        # 남은 목표 금액에 비례해서 같은 속도로
    assert all(d["decision_id"].endswith("-" + NOW.strftime("%Y%m%d")) and len(d["decision_id"]) <= 64 for d in ds)
    assert "분할 진입" in ds[0]["rationale"]


def test_same_day_rerun_makes_nothing_and_unfilled_orders_count_against_the_budget():
    a, plan = plan_of()
    led = L.new_ledger("claude")
    ds, _ = R.stage_entries(plan, led, NOW)
    ids = {d["decision_id"] for d in ds}
    assert R.stage_entries(plan, led, NOW, existing_ids=ids)[0] == []                    # 같은 날 같은 id는 다시 만들지 않는다
    out = {d["ticker"]: d["target_amount"] for d in ds}
    nxt = NOW + timedelta(days=1)
    assert R.stage_entries(plan, led, nxt, outstanding=out)[0] == []                       # 휴장 등으로 어제 주문이 아직 체결 전이면 오늘 또 얹지 않는다(몰아서 사는 일 없음)


def test_progress_follows_fills_and_finishes_exactly_at_target_without_overshoot():
    a, known = approved()
    led = L.new_ledger("claude")
    day = NOW
    spent = 0.0
    for n in range(60):
        plan, perr = R.entry_decisions(a, day, known)                                       # 실제 흐름처럼 매일 그날 시각으로 계획을 새로 만든다
        assert perr == []
        ds, err = R.stage_entries(plan, led, day)
        assert err == []
        if not ds:
            break
        amt = sum(d["target_amount"] for d in ds)
        assert amt <= 0.03 * SEED + 1e-6
        for d in ds:
            led["fills"].append(fill(d["ticker"], d["target_amount"], day.strftime("%Y-%m-%d"), d["decision_id"]))
        spent += amt
        day += timedelta(days=1)
    assert 20 <= n <= 40                                                                   # 목표 92.5퍼센트를 하루 3퍼센트씩이면 한 달 남짓
    bought = R.entry_bought(led)
    assert abs(bought["VOO"] - 0.85 * SEED) < 5 and abs(bought["ADBE"] - 0.075 * SEED) < 5   # 목표를 넘겨 사지 않는다
    assert R.entry_remaining(a, led) == {"VOO": 0.0, "ADBE": 0.0} or all(v < 5 for v in R.entry_remaining(a, led).values())


def test_todays_filled_entries_use_up_todays_budget():
    a, plan = plan_of()
    led = L.new_ledger("claude")
    today = NOW.strftime("%Y-%m-%d")
    led["fills"].append(fill("VOO", 0.03 * SEED, today))
    assert R.stage_entries(plan, led, NOW)[0] == []                                        # 오늘 3퍼센트를 이미 샀다
    led["fills"] = [fill("VOO", 0.01 * SEED, today)]
    ds, _ = R.stage_entries(plan, led, NOW)
    assert 0.0199 * SEED <= sum(d["target_amount"] for d in ds) <= 0.02 * SEED             # 남은 2퍼센트만


def test_sold_or_exiting_satellite_is_never_bought_back():
    a, plan = plan_of()
    led = L.new_ledger("claude")
    led["fills"] = [fill("ADBE", 20000, "2026-11-20"), fill("ADBE", 19000, "2026-11-22", side="sell")]
    ds, _ = R.stage_entries(plan, led, NOW)
    assert [d["ticker"] for d in ds] == ["VOO"] and abs(ds[0]["target_amount"] - 0.03 * SEED) < 1   # 청산 규칙으로 나간 위성은 다시 안 사고 몫은 코어로
    ds, _ = R.stage_entries(plan, L.new_ledger("claude"), NOW, blocked={"ADBE"})
    assert [d["ticker"] for d in ds] == ["VOO"]
    assert "ADBE" not in R.entry_remaining(a, led)


def test_sweep_cannot_cut_in_front_of_the_unfinished_staged_entry():
    a, _ = plan_of()
    led = L.new_ledger("claude")
    amt = 0.03 * SEED
    led["fills"] = [fill("VOO", amt, "2026-11-25")]
    led["positions"]["VOO"] = {"shares": 1.0, "avg_cost_krw": amt, "market": "US", "currency": "USD", "opened": "2026-11-25"}
    led["cash_krw"] = SEED - amt * 1.001
    assert R.sweep_decisions(a, led, {"VOO": amt}, NOW) == ([], [])                        # 현금이 놀아 보여도 진입 대기분이라 재투자하지 않는다
    led["cash_krw"] += 2_000_000                                                           # 배당이나 매도 대금으로 생긴 진짜 여분
    ds, _ = R.sweep_decisions(a, led, {"VOO": amt}, NOW)
    assert len(ds) == 1 and 0.04 < ds[0]["target_weight"] <= R.SWEEP_DAILY_FRAC            # 그래도 하루 재투자 상한 안에서만


def test_decide_main_writes_only_a_daily_slice_and_never_the_full_target(tmp_path, monkeypatch):
    from test_aiinvest_e2e import setup
    data, ai = setup(tmp_path, monkeypatch, autonomous=True)
    RUN.decide_main()
    d = data / "decisions" / "claude"
    files = sorted(f for f in os.listdir(d) if f.endswith(".json"))
    got = [json.load(open(d / f)) for f in files]
    assert len(got) == 2 and all(x.get("target_weight") is None and x["target_amount"] > 0 for x in got)
    assert sum(x["target_amount"] for x in got) <= 0.03 * SEED + 1e-6                      # 0.85를 한 번에 사는 파일은 나오지 않는다
    RUN.decide_main()
    assert sorted(f for f in os.listdir(d) if f.endswith(".json")) == files               # 같은 날 다시 돌려도 늘지 않는다
