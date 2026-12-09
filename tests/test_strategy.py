import copy
import datetime
import json
import os
import random
from datetime import date, datetime as dt, timezone

import pytest

from moatradar.aiinvest import evidence as E, journal as J, rules as R, strategy as S

NOW = dt(2026, 12, 1, 8, 0, tzinfo=timezone.utc)


def synth(n, start=datetime.date(2026, 3, 1), signal=20.0, seed=1, prefix="o"):
    """합성 관측: 12개월 모멘텀이 초과수익을 설명한다(signal로 세기를 조절)."""
    rnd = random.Random(seed)
    out = []
    for i in range(n):
        f = {"momentum_12m": rnd.gauss(0, .3), "momentum_1m": rnd.gauss(0, .1), "drawdown_from_high": -abs(rnd.gauss(.2, .1)), "range_position": rnd.random()}
        y = signal * f["momentum_12m"] + rnd.gauss(0, 3)
        day = (start + datetime.timedelta(days=i)).isoformat()
        out.append({"id": f"{prefix}{i}", "ticker": "T", "kind": "hypothesis", "made_at": "2026-01-01", "matured_at": day, "features": f, "excess_pp": y, "net_pp": y - S.COST_PP})
    return out


def test_features_use_only_values_that_exist_and_costs_are_round_trip():
    f = S.feature_vector({"data": {"ret_12m": 0.5, "ret_1m": -0.1, "last_close": 80.0, "high52": 100.0, "low52": 40.0}})
    assert f["momentum_12m"] == 0.5 and f["drawdown_from_high"] == pytest.approx(-0.2) and f["range_position"] == pytest.approx(40 / 60)
    assert S.feature_vector({"data": {"ret_12m": 0.5}}) == {"momentum_12m": 0.5}              # 없는 특징은 추정하지 않고 뺀다
    assert S.feature_vector(None) == {} and S.feature_vector({"data": {"ret_12m": float("nan")}}) == {}
    assert S.COST_PP == pytest.approx(0.3)                                                    # (수수료 0.1 + 슬리피지 0.05) x 2


def test_too_few_samples_means_no_update_and_no_tilt():
    st = S.learn(S.new_state("claude"), synth(S.MIN_SAMPLES - 1), "2026-06-01")
    assert st["active"] == "v0" and st["shadow"] is None and len(st["versions"]) == 1
    ex = S.export_fields(st)
    assert ex["status"] == "collecting" and ex["samples"] == S.MIN_SAMPLES - 1 and "표본 부족" in ex["reason"]
    assert S.tilt(st, {"A": {"momentum_12m": 1.0, "momentum_1m": 0.0}, "B": {"momentum_12m": -1.0, "momentum_1m": 0.0}}) == {}


def test_informative_feature_gets_more_weight_through_a_validated_shadow_then_changes_ranking():
    obs = synth(90)
    st = S.learn(S.new_state("claude"), obs, "2026-08-01")
    assert st["shadow"] == "v1" and st["active"] == "v0"                                      # 검증 통과해도 바로 활성이 아니라 섀도
    v1 = S._get(st, "v1")
    assert v1["weights"]["momentum_12m"] > 0.25 and v1["weights"]["momentum_12m"] == max(v1["weights"].values()) and v1["valid_top_pp"] is not None
    assert v1["hash"] == S._version_hash(v1) and "시간순 검증" in v1["reason"]
    assert all(S.W_MIN <= w <= S.W_MAX for w in v1["weights"].values()) and sum(v1["weights"].values()) == pytest.approx(1.0, abs=1e-4)
    new = synth(80, start=datetime.date(2026, 9, 1), seed=11, prefix="n")                      # 섀도 생성 뒤 새 관측에서도 같은 관계(표본이 작으면 우연으로 갈릴 수 있어 넉넉히)
    st2 = S.learn(st, obs + new, "2026-12-01")
    assert st2["active"] == "v1" and st2["shadow"] is None and S._get(st2, "v0")["status"] == "retired"
    cands = {"A": {"momentum_12m": 0.5, "momentum_1m": 0, "drawdown_from_high": -0.1, "range_position": 0.5},
             "B": {"momentum_12m": -0.5, "momentum_1m": 0, "drawdown_from_high": -0.1, "range_position": 0.5}}
    r = S.rank(st2, cands)
    assert r["version"] == "v1" and r["ranking"][0]["ticker"] == "A"
    assert S.rank(S.new_state("claude"), cands) is None                                       # 학습 전에는 순위 보정이 없다
    tl = S.tilt(st2, cands)
    assert tl["A"] > 1 > tl["B"] and all(1 - S.TILT_MAX <= v <= 1 + S.TILT_MAX for v in tl.values())
    ex = S.export_fields(st2)
    assert ex["status"] == "active" and ex["active_version"] == "v1" and ex["updates"] == 1 and ex["weights"] == v1["weights"]


def test_no_signal_means_no_new_version():
    st = S.learn(S.new_state("claude"), synth(60, signal=0.0, seed=3), "2026-06-01")
    assert st["shadow"] is None and st["active"] == "v0" and any(l["event"] == "challenger_rejected" for l in st["log"])


def test_rerun_with_the_same_observations_is_idempotent():
    obs = synth(60)
    a = S.learn(S.new_state("claude"), obs, "2026-06-01")
    b = S.learn(a, obs, "2026-06-02")
    assert a == b                                                                              # 새 관측이 없으면 아무것도 안 바뀐다(로그도 안 늘어남)


def test_shadow_that_fails_on_new_data_is_rejected_not_promoted():
    obs = synth(90)
    st = S.learn(S.new_state("claude"), obs, "2026-08-01")
    bad = synth(S.SHADOW_MIN + 10, start=datetime.date(2026, 9, 1), signal=-20.0, seed=9, prefix="b")   # 관계가 뒤집힌 새 관측
    st2 = S.learn(st, obs + bad, "2026-12-01")
    assert st2["active"] == "v0" and st2["shadow"] is None and S._get(st2, "v1")["status"] == "rejected"


def test_bad_active_version_is_rolled_back_after_enough_new_observations():
    obs = synth(90)
    st = S.learn(S.new_state("claude"), obs, "2026-08-01")
    allobs = obs + synth(80, start=datetime.date(2026, 9, 1), seed=11, prefix="n")
    st = S.learn(st, allobs, "2026-12-01")
    assert st["active"] == "v1"
    few = synth(S.SHADOW_MIN - 1, start=datetime.date(2026, 12, 10), signal=-20.0, seed=11, prefix="r")
    assert S.learn(st, allobs + few, "2027-02-01")["active"] == "v1"                           # 새 관측이 모자라면 짧은 부진으로 롤백하지 않는다
    bad = synth(30, start=datetime.date(2026, 12, 10), signal=-20.0, seed=11, prefix="r")
    st2 = S.learn(st, allobs + bad, "2027-02-01")
    assert st2["active"] == "v0" and st2["rolled_back"] and S._get(st2, "v1")["status"] == "rolled_back"
    assert S.export_fields(st2)["status"] == "rollback" and S.tilt(st2, {"A": {"momentum_12m": 1, "momentum_1m": 0}, "B": {"momentum_12m": -1, "momentum_1m": 0}}) == {}


def pack(root, day, ticker, items):
    d = root / "evidence" / day
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{ticker}.json"
    old = json.load(open(path))["items"] if path.exists() else []
    json.dump({"ticker": ticker, "items": old + items}, open(path, "w"))


def mitem(ticker, sid, day, close, **extra):
    data = {"last_date": day, "last_close": close, "partial_bar_dropped": False}
    data.update(extra)
    return {"source_id": sid, "kind": "market", "ticker": ticker, "fetched_at": day + "T10:00:00+00:00", "published_at": day, "data": data}


def entry(eid, acct, kind, ticker, made, sid_t, close_t, sid_b, close_b, **kw):
    e = {"entry_id": eid, "account_id": acct, "author": acct, "kind": kind, "ticker": ticker, "made_at": made,
         "baseline": {"ticker": ticker, "date": made, "close": close_t, "source_id": sid_t}, "benchmark": {"ticker": "VOO", "date": made, "close": close_b, "source_id": sid_b},
         "statement": "판정 가능한 문장으로 15자 이상 적는다", "reason": "제외한 이유를 충분히 길게 적는다"}
    e.update(kw)
    return e


def build_world(tmp_path):
    data, ai = tmp_path / "data", tmp_path / "ai"
    # 판단 시점(11-01)의 시세 증거에는 모멘텀 0.4가 들어 있고, 만기 이후(12-05)에 같은 티커 종가가 올라 있다
    pack(data, "2026-11-01", "AAA", [mitem("AAA", "s-a1", "2026-11-01", 100.0, ret_12m=0.4, ret_1m=0.05, high52=120.0, low52=60.0)])
    pack(data, "2026-11-01", "VOO", [mitem("VOO", "s-v1", "2026-11-01", 500.0)])
    pack(data, "2026-12-05", "AAA", [mitem("AAA", "s-a2", "2026-12-05", 120.0, ret_12m=9.9, ret_1m=9.9, high52=999.0, low52=1.0)])    # 미래 증거: 특징에 섞이면 안 된다
    pack(data, "2026-12-05", "VOO", [mitem("VOO", "s-v2", "2026-12-05", 510.0)])
    (ai / "journal" / "claude").mkdir(parents=True)
    (ai / "journal" / "gpt").mkdir(parents=True)
    h = entry("h1", "claude", "hypothesis", "AAA", "2026-11-01", "s-a1", 100.0, "s-v1", 500.0, expects="outperform", horizon_days=30)
    p = entry("p1", "claude", "passed", "AAA", "2026-11-01", "s-a1", 100.0, "s-v1", 500.0)
    other = entry("g1", "gpt", "hypothesis", "AAA", "2026-11-01", "s-a1", 100.0, "s-v1", 500.0, expects="outperform", horizon_days=30)
    for f, e in (("h1", h), ("p1", p)):
        json.dump(e, open(ai / "journal" / "claude" / f"{f}.json", "w"))
    json.dump(dict(h), open(ai / "journal" / "claude" / "h1-dup.json", "w"))                   # 같은 entry_id 중복 파일
    json.dump(other, open(ai / "journal" / "gpt" / "g1.json", "w"))
    return str(ai), str(data)


def test_observations_are_scored_once_net_of_cost_with_features_from_the_decision_time(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "PASSED_HORIZON_DAYS", 30)
    ai, data = build_world(tmp_path)
    known = E.known_ids(data)
    obs, skipped = S.observations(ai, data, "claude", date(2026, 12, 20), known)
    assert sorted(o["id"] for o in obs) == ["h1"]                                       # 중복 파일은 한 번만 센다. 안 산 종목(passed)도 기준 기간이 지나면 가상 성과로 학습에 쓴다
    h = next(o for o in obs if o["id"] == "h1")
    assert h["excess_pp"] == pytest.approx((120 / 100 - 1) * 100 - (510 / 500 - 1) * 100)
    assert h["net_pp"] == pytest.approx(h["excess_pp"] - S.COST_PP)                           # 비용 차감
    assert h["features"]["momentum_12m"] == 0.4 and "range_position" in h["features"]          # 판단 시점 증거에서만(미래 증거의 9.9는 안 섞임)
    g, _ = S.observations(ai, data, "gpt", date(2026, 12, 20), known)
    assert [o["id"] for o in g] == ["g1"]                                                     # 계좌별 격리: claude는 gpt 일지를 못 읽는다
    early, _ = S.observations(ai, data, "claude", date(2026, 11, 20), known)
    assert early == []                                                                        # 만기 전에는 관측이 아니다(결과 누출 없음)


def test_run_keeps_accounts_isolated_and_writes_state(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "PASSED_HORIZON_DAYS", 30)
    ai, data = build_world(tmp_path)
    out = S.run(ai, data, ["gpt", "claude", "joint"], date(2026, 12, 20))
    assert out["claude"]["samples"] == 1 and out["gpt"]["samples"] == 1 and out["joint"]["samples"] == 0
    assert os.path.exists(S.path(data, "claude")) and S.load(data, "claude")["account"] == "claude"
    assert S.load(data, "gpt")["samples"] == 1


def test_tilt_shifts_the_daily_split_but_never_the_total_or_the_remaining_target():
    seed = 10_000_000.0
    ledger = {"seed_krw": seed, "cash_krw": seed, "positions": {}, "fills": [], "receivables": []}
    plan = [{"decision_id": f"claude-a-{t.lower()}-buy", "ticker": t, "market": "KR", "currency": "KRW", "action": "buy", "order_type": "next_open", "observed_at": NOW.isoformat(), "expires_at": (NOW.replace(day=4)).isoformat(),
             "rationale": "r", "source_ids": [], "state": "proposed", "target_weight": w, "account_id": "claude", "author": "claude", "model_id": "m", "strategy_version": "a", "thesis_id": "a"}
            for t, w in (("AAA", 0.05), ("BBB", 0.05))]
    base, e1 = R.stage_entries(plan, ledger, NOW)
    tilted, e2 = R.stage_entries(plan, ledger, NOW, tilt={"AAA": 1.3, "BBB": 0.7})
    assert e1 == [] and e2 == []
    amt = lambda ds: {d["ticker"]: d["target_amount"] for d in ds}
    assert amt(base)["AAA"] == amt(base)["BBB"]                                               # 보정 없으면 같은 속도
    assert amt(tilted)["AAA"] > amt(tilted)["BBB"]                                            # 배분만 기울어짐
    assert sum(amt(tilted).values()) <= S_BUDGET(seed) and abs(sum(amt(tilted).values()) - sum(amt(base).values())) <= 2    # 하루 총량 불변
    extreme = R.stage_entries(plan, ledger, NOW, tilt={"AAA": 50.0, "BBB": 0.0})[0]            # 범위 밖 배수는 0.7~1.3으로 잘림
    assert amt(extreme)["BBB"] > 0 and amt(extreme)["AAA"] / amt(extreme)["BBB"] == pytest.approx(1.3 / 0.7, rel=0.02)


def S_BUDGET(seed):
    return R.ENTRY_DAILY_FRAC * seed


def test_learning_never_touches_safety_limits_or_ledger_modules():
    src = open(os.path.join(os.path.dirname(__file__), "..", "moatradar", "aiinvest", "strategy.py"), encoding="utf-8").read()
    assert "AUTONOMY" not in src.split('"""', 2)[2] and "save_ledger" not in src and "sign" not in src.lower().replace("significant", "")   # 안전 한도, 장부, 서명은 학습 대상이 아니다
    assert S.TILT_MAX <= 0.3 and S.MIN_SAMPLES >= 30


def test_version_hash_is_stable_across_status_changes():
    st = S.learn(S.new_state("claude"), synth(90), "2026-08-01")
    v1 = S._get(st, "v1")
    h = v1["hash"]
    v1["status"] = "active"; v1["activated_at"] = "2026-09-01"
    assert S._version_hash(v1) == h


def test_same_ticker_same_day_counts_once_and_currency_mismatch_is_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "PASSED_HORIZON_DAYS", 30)
    ai, data = build_world(tmp_path)
    obs, _ = S.observations(ai, data, "claude", date(2026, 12, 20), E.known_ids(data))
    assert [o["id"] for o in obs] == ["h1"]                       # h1(가설)과 p1(제외)은 같은 종목 같은 날: 가설 하나만
    assert S._ccy("005930.KS") == "KRW" and S._ccy("VOO") == "USD"
    e = json.load(open(os.path.join(ai, "journal", "claude", "h1.json")))
    e["entry_id"] = "h9"; e["ticker"] = "BBB.KS"; e["baseline"]["ticker"] = "BBB.KS"
    json.dump(e, open(os.path.join(ai, "journal", "claude", "h9.json"), "w"))
    obs2, sk = S.observations(ai, data, "claude", date(2026, 12, 20), E.known_ids(data))
    assert [o["id"] for o in obs2] == ["h1"] and sk >= 1          # 원화 종목 vs 달러 기준은 학습에서 제외


def test_overlapping_windows_of_the_same_ticker_count_once(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "PASSED_HORIZON_DAYS", 30)
    data, ai = tmp_path / "data", tmp_path / "ai"
    (ai / "journal" / "claude").mkdir(parents=True)
    days = ["2026-11-01", "2026-11-02", "2026-11-03", "2026-12-05", "2026-12-06", "2026-12-07", "2027-01-10"]
    for i, d in enumerate(days):
        pack(data, d, "AAA", [mitem("AAA", f"a{i}", d, 100.0 + i, ret_12m=0.4, ret_1m=0.05, high52=120.0, low52=60.0)])
        pack(data, d, "VOO", [mitem("VOO", f"v{i}", d, 500.0)])
    for i in (0, 1, 2, 3):                                                                      # 11월 1, 2, 3일은 같은 기간을 거의 그대로 겹쳐 보는 반복 제외, 12/5는 새 기간
        e = entry(f"p{i}", "claude", "passed", "AAA", days[i], f"a{i}", 100.0 + i, f"v{i}", 500.0)
        json.dump(e, open(ai / "journal" / "claude" / f"p{i}.json", "w"))
    obs, skipped = S.observations(str(ai), str(data), "claude", date(2027, 1, 15), E.known_ids(str(data)))
    assert [o["id"] for o in obs] == ["p0", "p3"] and skipped == 2
    early, _ = S.observations(str(ai), str(data), "claude", date(2026, 12, 6), E.known_ids(str(data)))
    assert [o["id"] for o in early] == ["p0"]                                                   # 나중에 만기가 늘어도 이미 센 관측은 바뀌지 않는다


def fin_sec(ticker, period_end, filed, fetched, rev=1000.0, op=200.0, cfo=300.0, capex=50.0, liab=400.0, eq=200.0, mixed=False, sid="f1"):
    return {"source_id": sid, "kind": "financial", "ticker": ticker, "fetched_at": fetched, "published_at": period_end,
            "data": {"revenue": rev, "operating_income": op, "cfo": cfo, "capex": capex, "liabilities": liab, "equity": eq, "period_end": period_end, "mixed_periods": mixed,
                     "provenance": {"revenue": {"filed": filed, "form": "10-K"}}}}


def test_financial_features_are_point_in_time_and_never_guess():
    known = {"f1": fin_sec("AAA", "2025-12-31", "2026-02-20", "2026-03-01T00:00:00+00:00")}
    f, src = S.financial_features(known, "AAA", "2026-06-01")
    assert f == {"op_margin": 0.2, "fcf_margin": 0.25, "liabilities_to_equity": 2.0} and src == ["f1"]
    assert S.financial_features(known, "AAA", "2026-02-10") == ({}, [])           # 제출일 전에는 못 쓴다
    assert S.financial_features(known, "AAA", "2026-02-25") == ({}, [])           # 수집일(fetched_at) 전에는 못 쓴다
    assert S.financial_features({"f1": fin_sec("AAA", "2025-12-31", "2026-02-20", "2026-03-01T00:00:00+00:00", mixed=True)}, "AAA", "2026-06-01") == ({}, [])
    assert S.financial_features(known, "BBB", "2026-06-01") == ({}, [])
    f2, _ = S.financial_features({"f1": fin_sec("AAA", "2025-12-31", "2026-02-20", "2026-03-01T00:00:00+00:00", eq=-5.0, capex=None)}, "AAA", "2026-06-01")
    assert f2 == {"op_margin": 0.2}                                               # 자본 음수, 설비투자 결측이면 그 특징만 뺀다
    dart = {"d1": {"source_id": "d1", "kind": "financial", "ticker": "005930.KS", "fetched_at": "2026-03-20T00:00:00+00:00",
                   "data": {"currency": "KRW", "last_year": 2025, "period_end": "2025-12-31", "years": {"2025": {"rev": 100.0, "op": 10.0, "cfo": 30.0, "capex": 20.0, "debt": 5.0, "equity": 50.0}}}}}
    fd, _ = S.financial_features(dart, "005930.KS", "2026-06-01")
    assert fd == {"op_margin": 0.1, "fcf_margin": 0.1}                            # DART는 부채 정의가 달라 부채/자본을 만들지 않는다


def test_old_state_without_new_features_scores_and_exports_without_error():
    st = S.new_state("claude")
    old = S.learn(st, synth(90), "2026-08-01")
    v = S._get(old, "v1")
    assert set(v["weights"]) == set(S.PRICE_FEATURES)                              # 재무 특징은 표본 없이는 가중치에 안 들어간다
    feats = {"momentum_12m": 0.2, "momentum_1m": 0.0, "op_margin": 0.9, "fcf_margin": 0.9, "liabilities_to_equity": 9.0}
    assert S.score(v, feats, v["norm"]) == S.score(v, {k: x for k, x in feats.items() if k in S.PRICE_FEATURES}, v["norm"])   # 새 특징은 점수에 영향 없음, KeyError 없음
    ex = S.export_fields(old)
    byid = {f["id"]: f for f in ex["features"]}
    assert byid["op_margin"]["weight"] == 0.0 and byid["momentum_12m"]["weight"] > 0 and ex["schema_version"] == 1


def synth_fin(n, signal_f, seed=5):
    out = synth(n, seed=seed)
    rnd = random.Random(seed + 1)
    for o in out:
        o["features"]["op_margin"] = rnd.gauss(0.15, 0.05)
        o["excess_pp"] += signal_f * (o["features"]["op_margin"] - 0.15) * 100
        o["net_pp"] = o["excess_pp"] - S.COST_PP
    return out


def test_new_financial_feature_needs_enough_samples_then_can_enter_a_new_version():
    few = synth_fin(S.MIN_SAMPLES + 5, 0.0)
    for o in few[:20]:
        del o["features"]["op_margin"]                                           # 표본이 모자란 특징
    cnt = sum(1 for o in few[: int(len(few) * S.TRAIN_FRAC)] if "op_margin" in o["features"])
    w, d, nm = S.fit(few[: int(len(few) * S.TRAIN_FRAC)], S.new_state("claude")["versions"][0])
    assert cnt < S.MIN_SAMPLES and "op_margin" not in w
    full = synth_fin(100, 0.4)
    w2, d2, _ = S.fit(full[:60], S.new_state("claude")["versions"][0])
    assert "op_margin" in w2 and w2["op_margin"] > 0 and sum(w2.values()) == pytest.approx(1.0, abs=1e-4)


def jentry(author, ticker="AAA", **kw):
    e = entry(f"j-{author}", "joint", "hypothesis", ticker, "2026-11-01", "s-a1", 100.0, "s-v1", 500.0, expects="outperform", horizon_days=30)
    e["author"] = author
    e.update(kw)
    return e


def test_joint_observation_requires_both_ais_and_agreement_and_rejects_fake_author(tmp_path, monkeypatch):
    ai, data = build_world(tmp_path)
    d = os.path.join(ai, "journal", "joint")
    os.makedirs(d)
    known = E.known_ids(data)
    json.dump(jentry("claude"), open(os.path.join(d, "a.json"), "w"))
    assert S.observations(ai, data, "joint", date(2026, 12, 20), known)[0] == []              # 한쪽만 쓰면 합의가 아니다
    json.dump(jentry("gpt"), open(os.path.join(d, "b.json"), "w"))
    obs, _ = S.observations(ai, data, "joint", date(2026, 12, 20), known)
    assert [o["id"] for o in obs] == ["joint-AAA-2026-11-01-hypothesis"]
    assert obs[0]["excess_pp"] == pytest.approx((120 / 100 - 1) * 100 - (510 / 500 - 1) * 100)
    json.dump(jentry("gpt", expects="underperform"), open(os.path.join(d, "b.json"), "w"))
    assert S.observations(ai, data, "joint", date(2026, 12, 20), known)[0] == []              # 서로 방향이 다르면 제외
    json.dump(jentry("joint"), open(os.path.join(d, "c.json"), "w"))
    assert S.observations(ai, data, "joint", date(2026, 12, 20), known)[0] == []              # author=joint 같은 가짜 신원은 안 센다


def test_baseline_must_match_real_evidence_and_dates_must_be_same_period(tmp_path):
    ai, data = build_world(tmp_path)
    known = E.known_ids(data)
    p = os.path.join(ai, "journal", "claude", "h1.json")
    e = json.load(open(p))
    e["baseline"]["close"] = 90.0                                                             # 증거의 실제 종가(100)와 다르다
    json.dump(e, open(p, "w"))
    os.remove(os.path.join(ai, "journal", "claude", "h1-dup.json"))
    os.remove(os.path.join(ai, "journal", "claude", "p1.json"))
    assert S.observations(ai, data, "claude", date(2026, 12, 20), known)[0] == []
    e["baseline"]["close"] = 100.0
    json.dump(e, open(p, "w"))
    assert len(S.observations(ai, data, "claude", date(2026, 12, 20), known)[0]) == 1
    pack(tmp_path / "data", "2026-12-06", "AAA", [mitem("AAA", "s-a3", "2026-12-06", 125.0)])   # 종목만 12-05 이후 새 종가가 있어도
    os.remove(os.path.join(data, "evidence", "2026-12-05", "VOO.json"))                       # 기준은 같은 날 종가가 없으면
    assert S.observations(ai, data, "claude", date(2026, 12, 20), known)[0] == []            # 같은 기간 비교가 아니므로 제외
