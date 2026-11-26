import copy
import inspect
import json
from datetime import datetime, timedelta, timezone

from test_aiinvest_execute import NOW as ENOW, asobs, dec as edec, fake, noev, put

from moatradar.aiinvest import autonomy as AU, execute as E, ledger as L, learning as LN, review as RV, run as RUN

NOW = datetime(2026, 11, 26, 3, 0, tzinfo=timezone.utc)
ISO = NOW.isoformat()


def cfg(**kw):
    c = {"approved_by": "user", "approved_at": "2026-12-01T00:00:00+09:00", "kill_switch": False,
         "accounts": {"gpt": {"autonomous": True, "limits": {"max_order_weight": 0.1, "max_orders_per_day": 2, "markets": ["US"]}}, "claude": {"autonomous": False}}}
    c.update(kw)
    return c


def test_default_is_draft_only_and_config_must_be_user_approved_with_sane_limits(tmp_path):
    assert AU.mode(None, "gpt") == "draft_only" and AU.mode({}, "gpt") == "draft_only"
    assert AU.validate_config(cfg()) == [] and AU.mode(cfg(), "gpt") == "autonomous" and AU.mode(cfg(), "claude") == "draft_only"
    assert AU.mode(cfg(kill_switch=True), "gpt") == "draft_only"                       # 비상 정지
    assert AU.mode(cfg(approved_by="gpt"), "gpt") == "draft_only"                      # 승인 주체는 사용자만
    big = cfg()
    big["accounts"]["gpt"]["limits"]["max_order_weight"] = 0.9
    assert AU.validate_config(big) and AU.mode(big, "gpt") == "draft_only"             # 한도가 터무니없으면 통째로 무효
    nolim = cfg()
    del nolim["accounts"]["gpt"]["limits"]
    assert AU.validate_config(nolim)
    j = cfg()
    j["accounts"]["joint"] = {"autonomous": True, "limits": {"max_order_weight": 0.05, "max_orders_per_day": 1, "markets": ["US"]}}
    assert AU.mode(j, "joint", str(tmp_path / "none")) == "draft_only"                 # 서명 인증(키 등록과 사용자 보관 확인) 전에는 파일에 적혀도 자율 아님


def test_gate_caps_weight_market_and_daily_orders_and_skips_everything_in_draft_only():
    led = L.new_ledger("gpt")
    ds = [edec(decision_id=f"gpt-x-{i}", account_id="gpt", author="gpt", ticker="AAPL") for i in range(3)]
    ok, skipped = AU.make_gate(None)("gpt", ds, led, NOW)
    assert ok == [] and len(skipped) == 3 and "초안 전용" in skipped[0]["reason"]
    gate = AU.make_gate(cfg())
    small = [dict(d, target_weight=0.03, ticker=t) for d, t in zip(ds, ("AAPL", "MSFT", "NVDA"))]
    ok, sk = gate("gpt", small, led, NOW)
    assert [d["decision_id"] for d in ok] == ["gpt-x-0", "gpt-x-1"] and "하루 주문 한도" in sk[0]["reason"]
    split = [dict(d, target_weight=0.05) for d in ds]                                  # 같은 종목을 결정 id만 바꿔 쪼개면 종목별 하루 누적 한도에 걸린다
    ok, sk = gate("gpt", split, led, NOW)
    assert [d["decision_id"] for d in ok] == ["gpt-x-0", "gpt-x-1"] and "누적" in sk[0]["reason"]
    ok, sk = gate("gpt", [{k: v for k, v in dict(ds[0]).items() if k != "target_weight"}], led, NOW)
    assert ok == [] and "크기" in sk[0]["reason"]                                      # 크기 없는 매수는 한도 계산이 불가능하니 보류
    led["fills"] = [{"recorded_at": ISO, "side": "buy", "ticker": "AAPL", "amount_krw": 900000.0}]
    assert gate("gpt", [dict(ds[0], target_weight=0.05)], led, NOW)[0] == []             # 오늘 이미 체결된 매수도 누적에 포함
    led["fills"] = []
    ok, sk = gate("gpt", [dict(ds[0], target_weight=0.2)], led, NOW)
    assert ok == [] and "비중 한도" in sk[0]["reason"]
    ok, sk = gate("gpt", [dict(ds[0], market="KR", currency="KRW", target_weight=0.05)], led, NOW)
    assert ok == [] and "시장" in sk[0]["reason"]
    led["fills"] = [{"recorded_at": ISO}, {"recorded_at": ISO}]                       # 오늘 이미 2건 체결
    assert gate("gpt", [dict(ds[0], target_weight=0.05)], led, NOW)[0] == []
    led["received"] = {"gpt-x-0": {"at": ISO, "hash": "h"}}                           # 이미 접수된 결정은 한도 재심사로 막지 않는다
    assert [d["decision_id"] for d in gate("gpt", [dict(ds[0], target_weight=0.05)], led, NOW)[0]] == ["gpt-x-0"]


def test_benchmark_core_is_exempt_from_per_order_cap_but_still_counts_as_an_order_and_needs_a_size():
    led = L.new_ledger("gpt")
    gate = AU.make_gate(cfg())
    big = edec(decision_id="gpt-core-1", account_id="gpt", author="gpt", ticker="VOO", target_weight=0.08)
    assert [d["decision_id"] for d in gate("gpt", [big], led, NOW)[0]] == ["gpt-core-1"]                       # 시장 자체를 사는 건 주문당 한도 없이 허용(하루 총량 안에서)
    huge = dict(big, decision_id="gpt-core-huge", target_weight=0.85)
    ok, sk = gate("gpt", [huge], led, NOW)
    assert ok == [] and "하루 총 매수" in sk[0]["reason"]                                                  # 첫날 85퍼센트를 한 번에 사는 결정은 벤치마크여도 막힌다(분할 진입으로만 채운다)
    stock = dict(big, decision_id="gpt-core-2", ticker="AAPL", target_weight=0.85)
    assert gate("gpt", [stock], led, NOW)[0] == []                                                          # 개별 종목 85퍼센트는 불가
    nosize = {k: v for k, v in big.items() if k != "target_weight"}
    assert "크기" in gate("gpt", [nosize], led, NOW)[1][0]["reason"]
    three = [dict(big, decision_id=f"gpt-core-{i}", target_weight=0.03) for i in range(3)]
    assert len(gate("gpt", three, led, NOW)[0]) == 2                                                        # 하루 주문 건수 한도(2)는 벤치마크에도 적용
    assert "VOO" in AU.BENCHMARK_TICKERS and "AAPL" not in AU.BENCHMARK_TICKERS


def test_engine_run_executes_nothing_without_approval_and_does_after(tmp_path):
    root = str(tmp_path)
    put(root, edec(account_id="claude", author="claude", decision_id="claude-gate-01", target_weight=0.05))
    summ, fills = E.run(root, ["claude"], ENOW, fetch=fake, fetch_events=noev, received_at=asobs, gate=AU.make_gate(None))
    assert fills == [] and summ["accounts"]["claude"]["fills"] == 0
    assert summ["accounts"]["claude"]["skipped_decisions"][0]["decision_id"] == "claude-gate-01"        # UI가 초안 상태를 볼 수 있다
    assert "claude-gate-01" not in json.load(open(tmp_path / "ledgers" / "claude.json"))["received"]       # 접수 기록도 없음(승인 전에는 접수 시각이 안 박힌다)
    ok = cfg()
    ok["accounts"] = {"claude": {"autonomous": True, "limits": {"max_order_weight": 0.1, "max_orders_per_day": 3, "markets": ["US"]}}}
    summ, fills = E.run(root, ["claude"], ENOW, fetch=fake, fetch_events=noev, received_at=asobs, gate=AU.make_gate(ok))
    assert len(fills) == 1 and summ["accounts"]["claude"]["skipped_decisions"] == []


def test_production_exec_always_passes_the_gate():
    src = inspect.getsource(RUN.exec_main)
    assert "autonomy.make_gate" in src and "gate=gate" in src and "ai/AUTONOMY.json" in src


# ---------- 일일 판단 기록 ----------
def review(**kw):
    r = {"review_id": "claude-2026-11-26", "account_id": "claude", "author": "claude", "created_at": ISO, "as_of": "2026-11-26",
         "decision": "no_action_cash", "holdings": [],
         "new_items_checked": [{"source_id": "src-1", "relevance": "low", "note": "분기 공시, 가이던스 변화 없음"}],
         "candidates_considered": [{"ticker": "ADBE", "market": "US", "verdict": "pass", "reason": "구독 성장 둔화 신호가 공시에 있고 VOO 대비 우위 근거가 약함", "source_ids": ["src-1"]}],
         "cash_rationale": "살 만한 종목이 없다. 후보 하나는 근거가 약했고 나머지는 VOO보다 나은 이유를 못 댔다.", "vs_voo_note": "VOO보다 나을 근거를 못 찾았으니 지수 비중 외에 추가하지 않는다"}
    r.update(kw)
    r["hash"] = RV.lock_hash(r)
    return r


KN = {"src-1": {"kind": "filing"}, "src-n": {"kind": "news"}}


def holding(**kw):
    h = {"ticker": "ADBE", "market": "US", "verdict": "keep", "reason": "구독 매출 성장이 유지되고 종료 규칙이 걸리지 않았다", "source_ids": ["src-1"], "thesis_intact": True, "rule_status": "none_triggered"}
    h.update(kw)
    return h


def test_holding_cash_is_a_valid_judgment_only_when_reasoned():
    assert RV.validate_review(review(), KN) == []                                      # 아무것도 안 사는 것도 판단이다
    assert RV.validate_review(review(cash_rationale="없음"), KN)                          # 이유 없는 현금은 판단이 아니라 방치
    assert RV.validate_review(review(candidates_considered=[]), KN)                       # 후보를 어떻게 찾았는지도 없으면 불가
    assert RV.validate_review(review(candidates_considered=[], no_candidates_reason="스크린 상위 20개를 증거 팩으로 확인했으나 근거가 부족"), KN) == []
    assert RV.validate_review(review(new_items_checked=[]), KN)
    assert RV.validate_review(review(new_items_checked=[], no_new_items_reason="마지막 확인 이후 새 공시와 뉴스 없음"), KN) == []
    assert RV.validate_review(review(vs_voo_note="짧음"), KN)
    assert RV.validate_review(review(account_id="gpt"), KN)                               # 남의 계좌 판단 대필 불가
    buy = [{"ticker": "NVDA", "market": "US", "verdict": "buy", "reason": "데이터센터 매출 성장과 공시된 수주가 VOO 대비 우위를 설명한다", "source_ids": ["src-1"]}]
    assert RV.validate_review(review(candidates_considered=buy), KN)                      # buy 후보가 있는데 현금 보유는 모순
    assert RV.validate_review(review(decision="propose_entry", candidates_considered=buy), KN) == []
    assert RV.validate_review(review(decision="propose_entry"), KN)                       # buy 후보 없는 매수 제안 불가


def test_holdings_must_be_consistent_with_rules_thesis_and_decision():
    assert RV.validate_review(review(decision="hold_all", holdings=[holding()]), KN) == []
    assert RV.validate_review(review(decision="hold_all", holdings=[holding(rule_status="triggered")]), KN)       # 청산 규칙을 무시한 keep
    assert RV.validate_review(review(decision="hold_all", holdings=[holding(thesis_intact=False)]), KN)           # 근거가 깨졌는데 keep
    assert RV.validate_review(review(decision="hold_all", holdings=[holding(verdict="exit", rule_status="triggered", thesis_intact=False)]), KN)   # exit 판단인데 매매 없음
    assert RV.validate_review(review(decision="propose_exit", holdings=[holding(verdict="exit", rule_status="triggered", thesis_intact=False)]), KN) == []
    assert RV.validate_review(review(decision="propose_trim", holdings=[holding()]), KN)
    assert RV.validate_review(review(decision="hold_all", holdings=[holding(source_ids=["src-n"])]), KN)         # 뉴스 제목만으로 보유 근거 불가
    assert RV.validate_review(review(decision="hold_all", holdings=[holding(source_ids=["src-zzz"])]), KN)
    r = review()
    r["vs_voo_note"] = "내용을 몰래 바꿔서 해시가 안 맞는 경우를 시험한다 충분히 길게"
    assert any("해시" in e for e in RV.validate_review(r, KN))


def test_coverage_requires_every_real_holding_and_pending_postmortems():
    led = L.new_ledger("claude")
    led["positions"]["ADBE"] = {"shares": 1.0, "avg_cost_krw": 1.0, "market": "US", "currency": "USD", "opened": "2026-11-01"}
    assert any("ADBE" in e for e in RV.coverage_errors(review(), led))                    # 보유 종목 재평가 누락
    assert RV.coverage_errors(review(decision="hold_all", holdings=[holding()]), led) == []
    led2 = L.new_ledger("claude")
    led2["fills"] = [{"fill_id": "f1", "ticker": "X", "side": "buy", "date": "2026-11-01", "amount_krw": 100.0, "fee_krw": 0.1},
                     {"fill_id": "f2", "ticker": "X", "side": "sell", "date": "2026-11-20", "amount_krw": 80.0, "fee_krw": 0.1}]
    assert any("복기 미작성" in e for e in RV.coverage_errors(review(), led2))            # 청산한 거래의 복기가 밀림
    assert RV.coverage_errors(review(postmortem_deferred_reason="GPT 교차검증 답을 기다리는 중이라 내일 작성"), led2) == []


def test_export_and_evidence_read_authored_files_from_the_separate_ai_folder(tmp_path):
    from moatradar.aiinvest import community as C
    data, authored = tmp_path / "data_ai", tmp_path / "ai"
    (authored / "analysis" / "claude").mkdir(parents=True)
    (authored / "reviews" / "claude").mkdir(parents=True)
    data.mkdir()
    a = {"analysis_id": "claude-t", "author": "claude", "account_id": "claude", "model_id": "m", "created_at": ISO, "status": "draft_unverified",
         "core": {"ticker": "VOO", "weight": 0.9}, "alternatives_considered": ["VOO 100%"], "limits": ["l"], "satellite": []}
    json.dump(a, open(authored / "analysis" / "claude" / "a.json", "w"))
    json.dump(review(), open(authored / "reviews" / "claude" / "r.json", "w"))
    out = C.build_community(str(data), NOW, KN, {"claude": L.new_ledger("claude")}, authored=str(authored))
    assert [x["analysis_id"] for x in out["analyses"]] == ["claude-t"] and [r["review_id"] for r in out["reviews"]] == ["claude-2026-11-26"] and out["rejected_files"] == []
    assert C.build_community(str(data), NOW, KN)["analyses"] == []                              # authored를 안 주면 data 쪽만 본다(경로가 섞이면 조용히 비는 버그 방지)
    assert RUN._watch_tickers(str(data), str(authored)) == ["VOO"]
    bad = review(decision="hold_all", holdings=[holding(rule_status="triggered")])
    json.dump(bad, open(authored / "reviews" / "claude" / "bad.json", "w"))
    out = C.build_community(str(data), NOW, KN, {"claude": L.new_ledger("claude")}, authored=str(authored))
    assert len(out["reviews"]) == 1 and out["rejected_files"][0]["file"].endswith("bad.json")   # 깨진 판단 기록은 UI에 안 실리고 사유가 남는다


def test_joint_account_needs_verified_keys_and_engine_rechecks_both_signatures(tmp_path):
    import os
    from moatradar.aiinvest import decision as D, joint as J, sign as S
    ai = tmp_path / "ai"
    (ai / "joint").mkdir(parents=True)
    j = cfg()
    j["accounts"]["joint"] = {"autonomous": True, "limits": {"max_order_weight": 0.1, "max_orders_per_day": 2, "markets": ["US"]}}
    assert AU.mode(j, "joint", str(ai)) == "draft_only"
    (gpriv, gpub), (cpriv, cpub) = S.generate(), S.generate()
    keys = {"keys": {"gpt": {"public": gpub, "fingerprint": S.fingerprint(gpub)}, "claude": {"public": cpub, "fingerprint": S.fingerprint(cpub)}},
            "custody_attested_by": "user", "custody_attested_at": ISO, "custody_note": "GPT 비밀키는 GPT 환경에, Claude 비밀키는 Claude 환경에만 있다고 확인함"}
    json.dump(keys, open(ai / "joint" / "KEYS.json", "w"))
    assert AU.mode(j, "joint", str(ai)) == "autonomous"
    from test_aiinvest_pipeline import write_joint_analyses
    refs = write_joint_analyses(tmp_path / "ai")
    t = {"proposal_id": "p-1", "proposer": "claude", "created_at": "2026-11-26T02:00:00+00:00",
         "order": {"ticker": "NVDA", "market": "US", "currency": "USD", "action": "buy", "target_weight": 0.05, "order_type": "next_open", "expires_at": "2026-11-28T02:00:00+00:00", "strategy_version": "joint-v0"},
         "analyses": refs,
         "messages": [{"n": 1, "author": "gpt", "kind": "rebuttal", "at": "2026-11-26T02:10:00+00:00", "text": "gpt 반박: 근거가 약하다"},
                      {"n": 2, "author": "claude", "kind": "rebuttal", "at": "2026-11-26T02:11:00+00:00", "text": "claude 반박: 밸류에이션이 높다"}], "votes": [], "status": "consensus"}
    t["votes"] = [J.sign_vote(t, "gpt", "support", "지지 이유 gpt", "2026-11-26T02:30:00+00:00", gpriv), J.sign_vote(t, "claude", "support", "지지 이유 claude", "2026-11-26T02:31:00+00:00", cpriv)]
    d, err = J.make_joint_decision(t, NOW, str(ai))
    assert err == []
    led = L.new_ledger("joint")
    ok, sk = AU.make_gate(j, str(ai))("joint", [d], led, NOW)
    assert ok == [d] and sk == []
    forged = json.loads(json.dumps(d))
    forged["approvals"][1]["signature"] = d["approvals"][0]["signature"]               # 손으로 만든 결정 파일: 서명을 베껴 붙임
    ok, sk = AU.make_gate(j, str(ai))("joint", [forged], led, NOW)
    assert ok == [] and "서명 검증 실패" in sk[0]["reason"]
    nosig = json.loads(json.dumps(d))
    for a in nosig["approvals"]:
        del a["signature"]
    assert AU.make_gate(j, str(ai))("joint", [nosig], led, NOW)[0] == []
    assert 'joint.auth_status("ai")["verified"]' in inspect.getsource(RUN.exec_main)       # 인증 전에는 공동 장부 자체가 만들어지지 않는다


def test_daily_total_buy_cap_counts_every_ticker_and_todays_fills_and_received_decisions_pass():
    led = L.new_ledger("gpt")
    gate = AU.make_gate(cfg())
    mk = lambda i, t, w: edec(decision_id=f"gpt-cap-{i}", account_id="gpt", author="gpt", ticker=t, target_weight=w)
    ok, sk = gate("gpt", [mk(1, "VOO", 0.06), mk(2, "AAPL", 0.05)], led, NOW)
    assert [d["decision_id"] for d in ok] == ["gpt-cap-1"] and "하루 총 매수" in sk[0]["reason"]          # 종목이 달라도 합계가 0.10을 넘으면 막힌다
    led["fills"] = [{"recorded_at": ISO, "side": "buy", "ticker": "MSFT", "amount_krw": 800000.0}]
    ok, sk = gate("gpt", [mk(3, "VOO", 0.03)], led, NOW)
    assert ok == [] and "하루 총 매수" in sk[0]["reason"]                                                   # 오늘 이미 체결된 매수도 합계에 들어간다
    assert [d["decision_id"] for d in gate("gpt", [mk(4, "VOO", 0.02)], led, NOW)[0]] == ["gpt-cap-4"]
    led["received"] = {"gpt-cap-3": {"at": ISO, "hash": "h"}}
    assert [d["decision_id"] for d in gate("gpt", [mk(3, "VOO", 0.03)], led, NOW)[0]] == ["gpt-cap-3"]   # 이미 접수된 결정은 재심사하지 않는다
    amt = edec(decision_id="gpt-cap-5", account_id="gpt", author="gpt", ticker="VOO", target_weight=None, target_amount=1500000.0)
    assert "하루 총 매수" in gate("gpt", [amt], L.new_ledger("gpt"), NOW)[1][0]["reason"]                   # 금액 기준 주문도 같은 총량으로 환산한다


def test_pending_received_buys_count_toward_todays_cap_so_a_new_order_cannot_push_fills_past_it():
    """재현: 접수만 되고 아직 체결 안 된 6퍼센트와 4퍼센트가 오늘 체결되는 날 새 6퍼센트가 통과해 하루 15.9퍼센트가 체결되던 오류."""
    gate = AU.make_gate(cfg())
    mk = lambda i, t, w: edec(decision_id=f"gpt-pend-{i}", account_id="gpt", author="gpt", ticker=t, target_weight=w)
    led = L.new_ledger("gpt")
    led["received"] = {"gpt-pend-1": {"at": ISO, "hash": "h"}, "gpt-pend-2": {"at": ISO, "hash": "h"}}
    pend = [mk(1, "AAPL", 0.06), mk(2, "MSFT", 0.04)]
    new = mk(3, "NVDA", 0.06)
    ok, sk = gate("gpt", pend + [new], led, NOW)
    assert [d["decision_id"] for d in ok] == ["gpt-pend-1", "gpt-pend-2"]                 # 이미 접수된 둘은 그대로 진행
    assert [s["decision_id"] for s in sk] == ["gpt-pend-3"] and "하루 총 매수" in sk[0]["reason"]
    same = mk(4, "AAPL", 0.05)
    assert "하루" in gate("gpt", pend + [same], led, NOW)[1][0]["reason"]                  # 같은 종목도 막힌다
    small = mk(5, "NVDA", 0.0)
    led2 = L.new_ledger("gpt")
    led2["received"] = {"gpt-pend-1": {"at": ISO, "hash": "h"}}
    assert [d["decision_id"] for d in gate("gpt", [pend[0], mk(6, "NVDA", 0.04)], led2, NOW)[0]] == ["gpt-pend-1", "gpt-pend-6"]    # 합계가 10퍼센트 이내면 통과
    led3 = L.new_ledger("gpt")
    led3["received"] = {"gpt-pend-1": {"at": ISO, "hash": "h"}}
    led3["fills"] = [{"decision_id": "gpt-pend-1", "recorded_at": ISO, "side": "buy", "ticker": "AAPL", "amount_krw": 600000.0}]
    ok, _ = gate("gpt", [pend[0], mk(7, "NVDA", 0.04)], led3, NOW)
    assert "gpt-pend-7" in [d["decision_id"] for d in ok]                                  # 이미 체결된 건 fills로만 한 번 센다(이중 계산 없음)
