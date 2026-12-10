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
    assert sorted(f["ticker"] for f in fills) == ["ADBE", "VOO"]                  # 시장 코어 VOO는 한도 예외, 위성 ADBE 7.5퍼센트는 한도 안
    assert summ["accounts"]["claude"]["skipped_decisions"] == []
    _, fills2 = E.run(str(data), ["claude"], now, fetch=bars, fetch_events=lambda s: ({}, {}), received_at=lambda d: d["observed_at"], gate=gate)
    assert fills2 == []                                                           # 중복 체결 없음
    out = C.write_community(str(data), now, EV.known_ids(str(data)), {"claude": S.load_ledger(str(data), "claude")}, str(ai))
    assert [x["analysis_id"] for x in out["analyses"]] == ["claude-2026-11-26-first"] and out["rejected_files"] == []


def test_tampered_analysis_produces_no_decision_but_missing_cross_check_does_not_block_independent(tmp_path, monkeypatch):
    data, ai = setup(tmp_path, monkeypatch, autonomous=True)
    p = ai / "analysis" / "claude" / "a.json"
    a = json.load(open(p))
    a["satellite"][0]["thesis"] = "승인 뒤 몰래 바꾼 논리"
    json.dump(a, open(p, "w"))
    RUN.decide_main()
    assert not (data / "decisions").exists()
    a2, _ = approved()
    a2["cross_checks"] = []                                  # 독립 계좌는 교차검증이 없어도 정상 분석이면 결정이 나온다(사용자 지시 2026-11-26)
    json.dump(a2, open(p, "w"))
    RUN.decide_main()
    assert (data / "decisions").exists()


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


def hold_adbe(tmp_path, monkeypatch):
    data, ai = setup(tmp_path, monkeypatch, autonomous=True)
    RUN.decide_main()
    gate = AU.make_gate(AU.load(str(ai / "AUTONOMY.json")), str(ai))
    E.run(str(data), ["claude"], datetime.now(timezone.utc) + timedelta(days=2), fetch=bars, fetch_events=lambda s: ({}, {}), received_at=lambda d: d["observed_at"], gate=gate)
    return data, ai


crash = lambda sym: {"2026-11-26": (1380.0, 1385.0)} if sym == "KRW=X" else {"2026-11-26": (250.0, 250.0)}


def exits(data):
    d = data / "decisions" / "claude"
    return [f for f in os.listdir(d) if "exit" in f]


def test_tampered_analysis_cannot_generate_exits_and_independent_needs_no_cross_check(tmp_path, monkeypatch):
    data, ai = hold_adbe(tmp_path, monkeypatch)
    p = ai / "analysis" / "claude" / "a.json"
    good = json.load(open(p))
    bad = json.loads(json.dumps(good))
    bad["satellite"][0]["kill_rules"][0]["value"] = 9999                                # 청산선을 몰래 올려 매도를 유발하려는 변조
    json.dump(bad, open(p, "w"))
    RUN.decide_main(fetch=crash)
    assert exits(data) == []
    nocheck = json.loads(json.dumps(good))
    nocheck["cross_checks"] = []                                                        # 독립 계좌는 상대 AI 교차검증이 없어도 청산이 나간다(사용자 지시 2026-11-26)
    json.dump(nocheck, open(p, "w"))
    RUN.decide_main(fetch=crash)
    assert len(exits(data)) == 1
    json.dump(good, open(p, "w"))
    RUN.decide_main(fetch=crash)
    assert len(exits(data)) == 1                                                        # 정상 분석이면 같은 입력에서 청산이 나간다(위 두 경우가 우연히 비어 있던 게 아님)


def test_expired_unreceived_exit_is_reissued_but_received_one_is_not(tmp_path, monkeypatch):
    data, ai = hold_adbe(tmp_path, monkeypatch)
    RUN.decide_main(fetch=crash)
    f = data / "decisions" / "claude" / exits(data)[0]
    d = json.load(open(f))
    d["expires_at"] = "2026-01-01T00:00:00+00:00"                                       # 시장이 닫혀 있어 못 체결되고 만료
    json.dump(d, open(f, "w"))
    RUN.decide_main(fetch=crash)
    assert json.load(open(f))["expires_at"] > datetime.now(timezone.utc).isoformat()    # 같은 id로 새 만료 시각
    led = S.load_ledger(str(data), "claude")
    led["received"][d["decision_id"]] = {"at": "2026-11-26T00:00:00+00:00", "hash": "h"}
    S.save_ledger(str(data), led)
    old = json.load(open(f))
    old["expires_at"] = "2026-01-01T00:00:00+00:00"
    json.dump(old, open(f, "w"))
    RUN.decide_main(fetch=crash)
    assert json.load(open(f))["expires_at"] == "2026-01-01T00:00:00+00:00"            # 이미 접수된 결정은 다시 쓰지 않는다(해시 변조 방지)


def test_joint_decision_is_written_only_with_consensus_signatures_and_autonomy(tmp_path, monkeypatch):
    from test_aiinvest_pipeline import write_joint_analyses, msg, thread
    from moatradar.aiinvest import joint as J, sign as SG
    data, ai = setup(tmp_path, monkeypatch, autonomous=True)
    cfg = json.load(open(ai / "AUTONOMY.json"))
    cfg["accounts"]["joint"] = {"autonomous": True, "limits": {"max_order_weight": 0.1, "max_orders_per_day": 2, "markets": ["US"]}}
    json.dump(cfg, open(ai / "AUTONOMY.json", "w"))
    refs = write_joint_analyses(ai)
    (ai / "joint").mkdir(exist_ok=True)
    (gp, gpub), (cp, cpub) = SG.generate(), SG.generate()
    json.dump({"keys": {"gpt": {"public": gpub, "fingerprint": SG.fingerprint(gpub)}, "claude": {"public": cpub, "fingerprint": SG.fingerprint(cpub)}},
               "custody_attested_by": "user", "custody_attested_at": "2026-11-26T00:00:00+00:00", "custody_note": "GPT 비밀키는 GPT 환경에만, Claude 비밀키는 Claude 환경에만 있다고 사용자가 확인함"}, open(ai / "joint" / "KEYS.json", "w"))
    refs = {w: dict(r, locked_at="2026-11-25T01:00:00+00:00") for w, r in refs.items()}
    now = datetime.now(timezone.utc)
    created = now - timedelta(hours=1)
    t = thread(analyses=refs, created_at=created.isoformat(), status="consensus",
               messages=[msg(1, "gpt", at=(created + timedelta(minutes=10)).isoformat()),
                         msg(2, "claude", at=(created + timedelta(minutes=11)).isoformat())])
    t["order"]["expires_at"] = (now + timedelta(days=2)).isoformat()
    t["votes"] = [J.sign_vote(t, "gpt", "support", "gpt 지지", (created + timedelta(minutes=30)).isoformat(), gp),
                  J.sign_vote(t, "claude", "support", "claude 지지", (created + timedelta(minutes=31)).isoformat(), cp)]
    json.dump(t, open(ai / "joint" / "p-nvda-01.json", "w"))
    RUN.decide_main()
    fs = os.listdir(data / "decisions" / "joint")
    assert len(fs) == 1 and json.load(open(data / "decisions" / "joint" / fs[0]))["state"] == "approved"
    RUN.decide_main()
    assert os.listdir(data / "decisions" / "joint") == fs                               # 다시 돌려도 그대로
    t["status"] = "withdrawn"
    json.dump(t, open(ai / "joint" / "p-nvda-01.json", "w"))
    os.remove(data / "decisions" / "joint" / fs[0])
    RUN.decide_main()
    assert os.listdir(data / "decisions" / "joint") == []                               # 철회된 제안은 결정이 안 된다


def test_export_does_not_show_joint_thread_pointing_at_missing_or_altered_analysis(tmp_path):
    from test_aiinvest_pipeline import write_joint_analyses, msg, thread
    ai, data = tmp_path / "ai", tmp_path / "data"
    (ai / "joint").mkdir(parents=True)
    data.mkdir()
    refs = {w: dict(r, locked_at="2026-11-25T01:00:00+00:00") for w, r in write_joint_analyses(ai).items()}
    now = datetime.now(timezone.utc)
    def mk(**kw):
        th = thread(**{"analyses": refs, "created_at": (now - timedelta(hours=1)).isoformat(), **kw})
        th["order"] = dict(th["order"], expires_at=(now + timedelta(days=2)).isoformat())
        return th
    json.dump(mk(), open(ai / "joint" / "ok.json", "w"))
    json.dump(mk(analyses=dict(refs, gpt=dict(refs["gpt"], hash="0" * 64)), proposal_id="p-fake"), open(ai / "joint" / "fake.json", "w"))
    out = C.build_community(str(data), now, {}, {}, authored=str(ai))
    assert [t["proposal_id"] for t in out["joint"]["threads"]] == ["p-nvda-01"]
    assert out["rejected_files"][0]["file"] == "joint/fake.json" and "해시" in out["rejected_files"][0]["errors"][0]


def test_key_registry_is_not_reported_as_a_rejected_thread(tmp_path):
    ai, data = tmp_path / "ai", tmp_path / "data"
    (ai / "joint").mkdir(parents=True)
    data.mkdir()
    json.dump({"keys": {}}, open(ai / "joint" / "KEYS.json", "w"))
    out = C.build_community(str(data), datetime.now(timezone.utc), {}, {}, authored=str(ai))
    assert out["rejected_files"] == [] and out["joint"]["threads"] == []


def sweeps(data):
    d = data / "decisions" / "claude"
    return sorted(f for f in os.listdir(d) if "sweep" in f)


def test_surplus_cash_from_dividends_or_sales_is_reinvested_in_core_but_planned_cash_and_dust_are_not(tmp_path, monkeypatch):
    data, ai = hold_adbe(tmp_path, monkeypatch)
    RUN.decide_main(fetch=bars)
    assert sweeps(data) == []                                                           # 계획된 현금(7.5퍼센트)은 건드리지 않는다
    led = S.load_ledger(str(data), "claude")
    led["cash_krw"] += 50000                                                             # 잔돈 수준
    S.save_ledger(str(data), led)
    RUN.decide_main(fetch=bars)
    assert sweeps(data) == []
    led["cash_krw"] += 1500000                                                           # 배당이나 매도 대금으로 생긴 여분
    S.save_ledger(str(data), led)
    RUN.decide_main(fetch=bars)
    fs = sweeps(data)
    d = json.load(open(data / "decisions" / "claude" / fs[0]))
    assert len(fs) == 1 and d["ticker"] == "VOO" and d["action"] == "buy" and 0.04 < d["target_weight"] <= 0.05      # 큰 여분(15퍼센트)도 하루 재투자 상한(5퍼센트)만큼만
    RUN.decide_main(fetch=bars)
    assert sweeps(data) == fs                                                            # 같은 날 중복 없음


def test_sweep_needs_a_held_core_valid_analysis_and_quotes(tmp_path, monkeypatch):
    from moatradar.aiinvest import ledger as LG, rules as RL
    monkeypatch.setattr(RL, "SWEEP_DAILY_FRAC", 1.0)                                      # 이 테스트는 여분 계산 자체를 본다(하루 상한은 아래와 별도 테스트에서 검증)
    a, _ = approved()
    now = datetime.now(timezone.utc)
    led = LG.new_ledger("claude")
    led["cash_krw"] = 10000000.0
    assert RL.sweep_decisions(a, led, {}, now) == ([], ["코어 미보유(첫 진입 전)"])        # 첫 진입 전에 현금 전부를 재투자하면 진입 결정과 겹친다
    led["positions"]["VOO"] = {"shares": 10.0, "avg_cost_krw": 700000.0, "market": "US", "currency": "USD", "opened": "2026-11-20"}
    led["positions"]["ADBE"] = {"shares": 5.0, "avg_cost_krw": 300000.0, "market": "US", "currency": "USD", "opened": "2026-11-20"}
    assert RL.sweep_decisions(a, led, {"VOO": 7000000.0}, now)[0] == []               # 평가액을 모르는 보유 종목이 있으면 판단 보류
    bad = dict(a, hash="0" * 64)
    assert RL.sweep_decisions(bad, led, {"VOO": 7e6, "ADBE": 1.5e6}, now)[0] == []
    ds, err = RL.sweep_decisions(a, led, {"VOO": 7e6, "ADBE": 1.5e6}, now)
    d = ds[0]
    assert err == [] and len(ds) == 1 and d["ticker"] == "VOO"
    led["positions"]["ADBE"]["shares"] = 0.0                                             # 위성을 청산했고 매도 기록이 있으면 그 몫도 재투자 대상
    led["fills"] = [{"side": "sell", "ticker": "ADBE"}]
    full = RL.sweep_decisions(a, led, {"VOO": 7e6, "ADBE": 1.5e6}, now)[0][0]["target_weight"]
    less = RL.sweep_decisions(a, led, {"VOO": 7e6, "ADBE": 1.5e6}, now, committed_weight=0.1)[0][0]["target_weight"]
    assert abs((full - less) - 0.1) < 0.001                                              # 이미 약속된 재투자 비중은 다시 쓰지 않는다
    assert RL.sweep_decisions(a, led, {"VOO": 7e6, "ADBE": 1.5e6}, now, exclude=("VOO",))[0] == []
    d2 = RL.sweep_decisions(a, led, {"VOO": 7e6}, now)[0][0]
    assert d2["target_weight"] > 0.05

    from moatradar.aiinvest import analysis as AN
    led["positions"]["ADBE"]["shares"] = 5.0
    led["fills"] = []
    def pol(**r):
        b = dict(a, reinvest=r)
        b.pop("hash"); b["hash"] = AN.lock_hash(b)
        b["cross_checks"] = [{"author": "gpt", "verdict": "approve", "analyzed_hash": b["hash"], "at": "2026-11-26T00:00:00+00:00"}]
        return b
    val = {"VOO": 7e6, "ADBE": 1.5e6}
    assert RL.sweep_decisions(pol(mode="hold_cash", reason="현금을 유지하는 판단"), led, val, now) == ([], [])      # 현금 유지도 정책
    sp = RL.sweep_decisions(pol(mode="split", reason="수익은 보유 종목에도 나눈다", targets=[{"ticker": "VOO", "share": 0.5}, {"ticker": "ADBE", "share": 0.3}]), led, val, now)[0]
    assert sorted(x["ticker"] for x in sp) == ["ADBE", "VOO"] and abs(sum(x["target_weight"] for x in sp) - 0.8 * d["target_weight"]) < 0.002   # 나머지 20퍼센트는 현금으로 남는다
    led["positions"]["ADBE"]["shares"] = 0.0
    assert [x["ticker"] for x in RL.sweep_decisions(pol(mode="split", reason="수익은 보유 종목에도 나눈다", targets=[{"ticker": "VOO", "share": 0.5}, {"ticker": "ADBE", "share": 0.5}]), led, {"VOO": 7e6}, now)[0]] == ["VOO"]   # 안 가진 위성에는 새 진입 안 함
    for bad_pol in (dict(mode="split", reason="r" * 12, targets=[{"ticker": "TSLA", "share": 1}]), dict(mode="split", reason="r" * 12, targets=[{"ticker": "VOO", "share": 0.8}, {"ticker": "ADBE", "share": 0.5}]),
                    dict(mode="yolo", reason="r" * 12), dict(mode="core", reason="짧")):
        assert AN.validate_analysis(dict(a, reinvest=bad_pol))                                                   # 분석에 없는 종목, 합 초과, 모르는 모드, 이유 없음 거부


def put_analysis(ai, name, **kw):
    a, _ = approved(**kw)
    json.dump(a, open(ai / "analysis" / "claude" / name, "w"))
    return a


def fund_surplus(data):
    led = S.load_ledger(str(data), "claude")
    led["cash_krw"] += 1500000
    S.save_ledger(str(data), led)


def test_only_the_latest_approved_analysis_reinvests_and_older_ones_cannot_double_allocate(tmp_path, monkeypatch):
    data, ai = hold_adbe(tmp_path, monkeypatch)
    put_analysis(ai, "b.json", analysis_id="claude-2026-11-27-second", created_at="2026-11-27T00:00:00+00:00")
    fund_surplus(data)
    RUN.decide_main(fetch=bars)
    fs = sweeps(data)
    assert len(fs) == 1 and "second" in fs[0]                                           # 같은 현금에 분석마다 sweep이 따로 붙지 않는다
    RUN.decide_main(fetch=bars)
    assert sweeps(data) == fs


def test_latest_analysis_hold_cash_policy_wins_over_an_older_core_policy(tmp_path, monkeypatch):
    data, ai = hold_adbe(tmp_path, monkeypatch)
    put_analysis(ai, "b.json", analysis_id="claude-2026-11-27-second", created_at="2026-11-27T00:00:00+00:00", reinvest={"mode": "hold_cash", "reason": "당분간 현금을 유지한다"})
    fund_surplus(data)
    RUN.decide_main(fetch=bars)
    assert sweeps(data) == []


def test_no_reinvest_into_a_ticker_with_a_live_pending_order_and_pending_sweeps_count_as_committed(tmp_path, monkeypatch):
    data, ai = hold_adbe(tmp_path, monkeypatch)
    fund_surplus(data)
    now = datetime.now(timezone.utc)
    pend = {"decision_id": "claude-pending-voo-0001", "account_id": "claude", "author": "claude", "model_id": "m", "strategy_version": "v", "ticker": "VOO", "market": "US", "currency": "USD",
            "action": "buy", "target_weight": 0.05, "order_type": "next_open", "observed_at": now.isoformat(), "expires_at": (now + timedelta(days=2)).isoformat(), "rationale": "r", "source_ids": [], "state": "proposed"}
    json.dump(pend, open(data / "decisions" / "claude" / "claude-pending-voo-0001.json", "w"))
    RUN.decide_main(fetch=bars)
    assert sweeps(data) == []                                                           # VOO에 접수 전 매수가 살아 있으면 재투자를 얹지 않는다
    os.remove(data / "decisions" / "claude" / "claude-pending-voo-0001.json")
    RUN.decide_main(fetch=bars)
    assert len(sweeps(data)) == 1
    led = S.load_ledger(str(data), "claude")
    assert AU.BENCHMARK_TICKERS and AU.make_gate(AU.load(str(ai / "AUTONOMY.json")), str(ai))("claude", [dict(pend, ticker="VOO", currency="KRW", target_weight=0.85, decision_id="x1")], led, now)[0] == []     # 시장은 US인데 통화가 KRW면 벤치마크 VOO가 아니므로 예외 없음


def test_joint_labelled_analysis_stops_still_sell_in_the_independent_account(tmp_path, monkeypatch):
    """계좌 폴더에 account_id=joint 분석만 있는 보유 종목: 손절 결정이 이 계좌 명의로 나가 체결돼야 하고, 그 분석으로 새 매수는 안 한다."""
    data, ai = hold_adbe(tmp_path, monkeypatch)
    before = set(os.listdir(data / "decisions" / "claude"))
    a, _ = approved(account_id="joint", analysis_id="claude-joint-adbe")
    json.dump(a, open(ai / "analysis" / "claude" / "a.json", "w"))
    RUN.decide_main(fetch=crash)
    new = [json.load(open(data / "decisions" / "claude" / f)) for f in set(os.listdir(data / "decisions" / "claude")) - before]
    assert [(d["account_id"], d["action"], d["ticker"]) for d in new] == [("claude", "sell", "ADBE")]
    gate = AU.make_gate(AU.load(str(ai / "AUTONOMY.json")), str(ai))
    E.run(str(data), ["claude"], datetime.now(timezone.utc) + timedelta(days=2), fetch=bars, fetch_events=lambda s: ({}, {}), received_at=lambda d: d["observed_at"], gate=gate)
    assert "ADBE" not in S.load_ledger(str(data), "claude")["positions"]
