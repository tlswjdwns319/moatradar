import copy
import json
from datetime import datetime, timedelta, timezone

import pytest

from moatradar.aiinvest import analysis as A, community as C, decision as D, evidence as E, joint as J, learning as LN, ledger as L, rules as R

NOW = datetime(2026, 11, 26, 3, 0, tzinfo=timezone.utc)
ISO = NOW.isoformat()

RSS = """<?xml version="1.0"?><rss><channel>
<item><title>NVDA earnings beat</title><link>https://example.com/a</link><pubDate>Wed, 25 Nov 2026 13:00:00 GMT</pubDate></item>
<item><title>bad link</title><link>http://insecure/x</link></item>
<item><title>Second</title><link>https://example.com/b</link><pubDate>Tue, 24 Nov 2026 13:00:00 GMT</pubDate></item></channel></rss>"""


# ---------- 증거 ----------
def test_news_parser_keeps_title_and_link_only_and_drops_insecure():
    items = E.parse_news_rss(RSS, "NVDA", ISO)
    assert [i["title"] for i in items] == ["NVDA earnings beat", "Second"]
    assert all(E.validate_item(i) == [] and i["verified"] is False and i["data"] == {} for i in items)
    bad = dict(items[0], data={"body": "복제된 본문"})
    assert E.validate_item(bad)                                    # 뉴스 본문 저장 금지
    assert E.validate_item(dict(items[0], url="http://x"))           # https만


def test_sec_and_dart_filings_and_facts_parsers():
    sec = {"cik": "0001045810", "filings": {"recent": {"form": ["10-K", "4", "8-K"], "filingDate": ["2026-02-20", "2026-03-01", "2026-05-01"],
           "accessionNumber": ["0001-26-000001", "0001-26-000002", "0001-26-000003"], "primaryDocument": ["a.htm", "b.xml", "c.htm"]}}}
    f = E.parse_sec_filings(sec, "NVDA", ISO)
    assert [x["data"]["form"] for x in f] == ["10-K", "8-K"] and f[0]["url"].startswith("https://www.sec.gov/Archives/edgar/data/1045810/000126000001/")
    dart = {"status": "000", "list": [{"rcept_no": "20261120000123", "report_nm": " 분기보고서 (2026.09) ", "rcept_dt": "20261120"}]}
    d = E.parse_dart_filings(dart, "005930.KS", ISO)
    assert d[0]["published_at"] == "2026-11-20" and d[0]["url"].endswith("rcpNo=20261120000123")
    assert E.parse_dart_filings({"status": "013"}, "005930.KS", ISO) == []
    facts = {"facts": {"us-gaap": {"Revenues": {"units": {"USD": [{"form": "10-K", "fp": "FY", "end": "2026-01-31", "val": 130e9, "filed": "2026-02-20"},
                                                                 {"form": "10-Q", "fp": "Q1", "end": "2026-04-30", "val": 44e9}]}},
                                   "NetIncomeLoss": {"units": {"USD": [{"form": "10-K", "fp": "FY", "end": "2026-01-31", "val": 72e9, "filed": "2026-02-20"}]}}}}}
    fin = E.parse_sec_facts(facts, "NVDA", ISO)[0]
    assert fin["data"]["revenue"] == 130e9 and fin["data"]["net_income"] == 72e9 and fin["data"]["cfo"] is None and fin["data"]["mixed_periods"] is False
    assert E.parse_sec_facts({"facts": {}}, "NVDA", ISO) == []       # 없으면 만들지 않는다


def test_collect_survives_one_failed_source_and_reports_it(tmp_path):
    def boom(t):
        raise TimeoutError("x")
    pack, errs = E.collect("NVDA", "US", {"news": lambda t: RSS, "filings": boom, "summary": lambda t: {"last_date": "2026-11-25", "last_close": 100.0}}, NOW)
    assert errs == ["NVDA filings TimeoutError"] and {i["kind"] for i in pack["items"]} == {"news", "market"}
    assert E.validate_pack(pack) == []
    E.save_pack(str(tmp_path), "2026-11-26", pack)
    known = E.known_ids(str(tmp_path))
    assert set(known) == {i["source_id"] for i in pack["items"]}
    assert E.missing_sources(["src-nope", next(iter(known))], known) == ["src-nope"]
    assert E.validate_pack(dict(pack, items=pack["items"] + [pack["items"][0]]))      # 중복 source_id


# ---------- 규칙: 결정 생성과 청산 ----------
def approved(**kw):
    sid = E.source_id("filing", "ADBE", "k")
    a = {"analysis_id": "claude-2026-11-26-first", "author": "claude", "account_id": "claude", "model_id": "m", "created_at": ISO, "status": "approved_for_decision",
         "core": {"ticker": "VOO", "weight": 0.85}, "alternatives_considered": ["VOO 100%"], "limits": ["l"],
         "satellite": [{"ticker": "ADBE", "market": "US", "currency": "USD", "weight": 0.075, "thesis": "t",
                        "evidence": [{"claim": "c", "source_id": sid, "verified": True}], "disconfirming": ["d"], "kill_conditions": ["k"], "horizon_days": 180,
                        "vs_voo_case": "v", "kill_rules": [{"type": "price_below", "value": 300}, {"type": "loss_from_cost_pct", "value": 25}, {"type": "horizon_expired", "value": 180}]}]}
    a.update(kw)
    a["hash"] = A.lock_hash(a)
    return a, {sid: {"source_id": sid, "kind": "filing"}}


def test_entry_decisions_are_valid_deterministic_and_gated():
    a, known = approved()
    ds, err = R.entry_decisions(a, NOW, known)
    assert err == [] and [d["ticker"] for d in ds] == ["VOO", "ADBE"] and all(D.validate_decision(d, NOW) == [] for d in ds)
    assert ds[0]["market"] == "US" and ds[0]["target_weight"] == 0.85 and ds[1]["source_ids"] == list(known)
    assert R.entry_decisions(a, NOW, known)[0] == ds                                   # 같은 입력은 같은 결정(멱등)
    for bad in (dict(a, status="cross_checked"), dict(a, hash="0" * 64)):
        assert R.entry_decisions(bad, NOW, known)[0] == []
    assert R.entry_decisions(a, NOW, {})[0] == []                                         # 증거 팩에 없는 근거
    no_rules = copy.deepcopy(a)
    del no_rules["satellite"][0]["kill_rules"]
    no_rules["hash"] = A.lock_hash(no_rules)
    ds2, e2 = R.entry_decisions(no_rules, NOW, known)
    assert ds2 == [] and any("kill_rules" in x for x in e2)                              # 청산 규칙 없는 위성은 거부
    kr = copy.deepcopy(a)
    kr["core"]["ticker"] = "069500.KS"
    kr["hash"] = A.lock_hash(kr)
    d = R.entry_decisions(kr, NOW, known)[0][0]
    assert d["market"] == "KR" and d["currency"] == "KRW" and d["decision_id"].startswith("claude-")


def test_news_title_alone_cannot_justify_a_satellite():
    a, known = approved()
    sid = a["satellite"][0]["evidence"][0]["source_id"]
    news_only = {sid: {"source_id": sid, "kind": "news"}}
    ds, err = R.entry_decisions(a, NOW, news_only)
    assert ds == [] and any("뉴스 제목만으로는" in e for e in err)                       # 뉴스는 링크 확인 대상이지 근거가 아니다
    both = dict(news_only, **{"src-fin": {"source_id": "src-fin", "kind": "financial"}})
    a["satellite"][0]["evidence"].append({"claim": "c2", "source_id": "src-fin", "verified": True})
    a["hash"] = A.lock_hash(a)
    assert R.entry_decisions(a, NOW, both)[1] == []


def test_adopted_lesson_rule_must_be_consulted_before_new_entries():
    a, known = approved()
    lessons = [{"lesson_id": "l1", "proposed_rule": {"rule_id": "r1", "text": "실적 발표 3일 전 진입 금지", "state": "adopted"}, "cause": "thesis_wrong", "trade": {"outcome": "loss"}}]
    assert any("r1" in e for e in R.entry_decisions(a, NOW, known, lessons)[1])
    a2, _ = approved(lessons_consulted=["r1"])
    assert R.entry_decisions(a2, NOW, known, lessons)[1] == []


def test_exit_rules_fire_on_price_loss_and_horizon_and_never_on_missing_data():
    a, known = approved()
    led = L.new_ledger("claude")
    led["positions"]["ADBE"] = {"shares": 10.0, "avg_cost_krw": 100000.0, "market": "US", "currency": "USD", "opened": "2026-06-01"}
    hits = R.triggered_exits(a, led, {"ADBE": 290.0}, {"ADBE": 700000.0}, "2026-11-26")
    assert {h[1]["type"] for h in hits} == {"price_below", "loss_from_cost_pct"}               # 290 < 300, 손실 30퍼센트. 보유 178일이라 180일 규칙은 아직
    led["positions"]["ADBE"]["opened"] = "2026-05-01"
    assert "horizon_expired" in {h[1]["type"] for h in R.triggered_exits(a, led, {"ADBE": 400.0}, {"ADBE": 1_200_000.0}, "2026-11-26")}
    assert R.triggered_exits(a, led, {"ADBE": 400.0}, {"ADBE": 1_200_000.0}, "2026-06-10") == []   # 아무 규칙도 안 걸리면 아무것도 안 한다
    blind = R.triggered_exits(a, led, {}, {}, "2026-06-10")                                          # 시세가 없으면 판단 불가를 기록, 매도 결정은 안 만든다
    assert blind and all("판단 불가" in h[2] for h in blind) and R.exit_decisions(a, blind, NOW) == []
    sells = R.exit_decisions(a, hits, NOW)
    assert len(sells) == 1 and sells[0]["action"] == "sell" and D.validate_decision(sells[0], NOW) == []     # 같은 종목은 한 번만
    assert R.validate_kill_rules([{"type": "loss_from_cost_pct", "value": 120}]) and R.validate_kill_rules([]) and R.validate_kill_rules([{"type": "magic", "value": 1}])


def test_generated_entry_then_exit_runs_through_the_engine():
    a, known = approved()
    ds, _ = R.entry_decisions(a, NOW, known)
    led = L.new_ledger("claude")
    adbe = [d for d in ds if d["ticker"] == "ADBE"][0]
    assert L.execute(led, adbe, {"date": "2026-11-27", "open": 400.0}, 1400.0, 10_000_000, NOW)
    later = NOW + timedelta(days=30)
    hits = R.triggered_exits(a, led, {"ADBE": 250.0}, {"ADBE": 1.0}, "2026-12-26")
    sell = R.exit_decisions(a, hits, later)[0]
    rec = L.execute(led, sell, {"date": "2026-12-28", "open": 250.0}, 1400.0, 10_000_000, later)
    assert rec and rec["realized_krw"] < 0 and "ADBE" not in led["positions"]


# ---------- 공동투자 ----------
def lock(who):
    return {"analysis_id": f"{who}-a1", "hash": "h" * 64, "locked_at": "2026-11-26T01:00:00+00:00"}


def thread(**kw):
    t = {"proposal_id": "p-nvda-01", "proposer": "claude", "created_at": "2026-11-26T02:00:00+00:00",
         "order": {"ticker": "NVDA", "market": "US", "currency": "USD", "action": "buy", "target_weight": 0.05, "order_type": "next_open",
                   "expires_at": "2026-11-28T02:00:00+00:00", "strategy_version": "joint-v0"},
         "analyses": {"gpt": lock("gpt"), "claude": lock("claude")}, "messages": [], "votes": [], "status": "open"}
    t.update(kw)
    return t


def msg(n, who, kind="rebuttal", at="2026-11-26T02:10:00+00:00"):
    return {"n": n, "author": who, "kind": kind, "at": at, "text": f"{who} 반박: 근거 3번이 약하다"}


def vote(who, stance="support", t=None, at="2026-11-26T02:30:00+00:00"):
    h = D.decision_hash(J.order_decision(t or thread(), NOW))
    return {"author": who, "stance": stance, "at": at, "decision_hash": h, "reason": f"{who} {stance} 이유"}


def test_joint_requires_both_locked_analyses_rebuttals_and_same_hash(tmp_path):
    t = thread()
    assert J.validate_thread(t, NOW) == []
    early = thread(messages=[msg(1, "gpt", at="2026-11-26T00:30:00+00:00")])
    assert any("잠기기 전" in e for e in J.validate_thread(early, NOW))                  # 독립 분석이 잠기기 전 토론 금지
    solo = thread(analyses={"gpt": lock("gpt")})
    assert J.validate_thread(solo, NOW)
    nov = thread(messages=[msg(1, "gpt")], votes=[vote("gpt"), vote("claude")])
    assert any("반박" in e for e in J.validate_thread(nov, NOW))                         # 한쪽만 반박했으면 투표 불가
    ok = thread(messages=[msg(1, "gpt"), msg(2, "claude")], votes=[vote("gpt"), vote("claude")], status="consensus")
    assert J.validate_thread(ok, NOW) == [] and J.consensus(ok, NOW)
    wrong = thread(messages=[msg(1, "gpt"), msg(2, "claude")], votes=[vote("gpt"), dict(vote("claude"), decision_hash="0" * 64)], status="consensus")
    assert J.validate_thread(wrong, NOW) and not J.consensus(wrong, NOW)               # 해시가 다른 지지는 합의가 아님
    opp = thread(messages=[msg(1, "gpt"), msg(2, "claude")], votes=[vote("gpt"), vote("claude", "oppose")], status="rejected")
    assert J.validate_thread(opp, NOW) == [] and not J.consensus(opp, NOW) and J.dissent_summary(opp)[0]["author"] == "claude"
    assert J.validate_thread(thread(messages=[msg(1, "gpt"), msg(2, "claude")], votes=[dict(vote("gpt"), reason="")]), NOW)


def test_joint_decision_is_blocked_until_independent_auth_is_verified(tmp_path, monkeypatch):
    import os
    root = str(tmp_path)
    ok = thread(messages=[msg(1, "gpt"), msg(2, "claude")], votes=[vote("gpt"), vote("claude")], status="consensus")
    d, err = J.make_joint_decision(ok, NOW, root)
    assert d is None and "독립 인증" in err[0]
    os.makedirs(os.path.join(root, "joint"))
    json.dump({"verified": True, "method": "자체 선언", "verified_at": ISO}, open(os.path.join(root, "joint", "AUTH.json"), "w"))
    d, err = J.make_joint_decision(ok, NOW, root)
    assert d is None and not J.auth_status(root)["verified"]                           # 같은 계정이 쓸 수 있는 파일 플래그로는 절대 안 열린다
    monkeypatch.setattr(J, "INDEPENDENT_AUTH_IMPLEMENTED", True)                       # 구현됐다고 가정한 하류 경로만 시험
    for bad in ({"verified": "true"}, {"verified": True}, {"verified": True, "method": "x"}):
        json.dump(bad, open(os.path.join(root, "joint", "AUTH.json"), "w"))
        assert not J.auth_status(root)["verified"]
    json.dump({"verified": True, "method": "test", "verified_at": ISO}, open(os.path.join(root, "joint", "AUTH.json"), "w"))
    d, err = J.make_joint_decision(ok, NOW, root)
    assert err == [] and d["state"] == "approved" and D.validate_decision(d, NOW) == [] and {a["author"] for a in d["approvals"]} == {"gpt", "claude"}
    assert J.make_joint_decision(thread(), NOW, root)[0] is None
    old = thread(messages=[msg(1, "gpt")])
    assert J.append_only_errors(old, dict(old, messages=[dict(msg(1, "gpt"), text="바꿈")]))
    assert J.append_only_errors(old, dict(old, messages=old["messages"] + [msg(2, "claude")])) == []
    assert J.append_only_errors(old, dict(old, order=dict(old["order"], target_weight=0.5)))


# ---------- 학습 ----------
def ledger_with_loss():
    led = L.new_ledger("claude")
    L.execute(led, dict(R._base_decision(approved()[0], "ADBE", "buy", "buy", NOW, "r", []), target_weight=0.1), {"date": "2026-11-27", "open": 400.0}, 1400.0, 10_000_000, NOW)
    later = NOW + timedelta(days=30)
    sell = R._base_decision(approved()[0], "ADBE", "sell", "exit", later, "r", [])
    L.execute(led, sell, {"date": "2026-12-28", "open": 300.0}, 1400.0, 10_000_000, later)
    return led


def lesson_for(led, **kw):
    t = LN.closed_trades(led)[0]
    l = {"lesson_id": LN.lesson_id("claude", t), "account_id": "claude", "author": "claude", "trade": t, "cause": "thesis_wrong",
         "explanation": "성장 둔화 신호를 증거 팩의 분기 공시에서 놓쳤다", "what_would_change": "진입 전 최근 분기 공시 확인", "created_at": ISO}
    l.update(kw)
    return l


def test_closed_trade_is_computed_from_ledger_and_lesson_cannot_rewrite_outcome():
    led = ledger_with_loss()
    t = LN.closed_trades(led, lambda a, b: 2.0)[0]
    assert t["outcome"] == "loss" and t["pnl_krw"] < 0 and t["hold_days"] == 31 and abs(t["vs_voo_pp"] - (t["pnl_pct"] - 2.0)) < 1e-6
    assert LN.closed_trades(led)[0]["vs_voo_pp"] is None                                   # VOO 값이 없으면 비워둔다
    assert LN.validate_lesson(lesson_for(led), led) == []
    forged = lesson_for(led)
    forged["trade"] = dict(forged["trade"], outcome="win", pnl_krw=99999.0)
    assert any("장부 계산과 다름" in e for e in LN.validate_lesson(forged, led))
    assert LN.validate_lesson(lesson_for(led, cause="thesis_right_luck_helped"), led)         # 손실인데 운이 도왔다고 쓸 수 없음
    assert LN.validate_lesson(lesson_for(led, cause="made_up"), led)
    assert LN.validate_lesson(lesson_for(led, explanation="짧음"), led)
    fake = lesson_for(led)
    fake["trade"] = dict(fake["trade"], sell_fill_id="fill-nope")
    assert any("장부에 없는" in e for e in LN.validate_lesson(fake, led))
    assert [t["ticker"] for t in LN.pending_reviews(led, [])] == ["ADBE"] and LN.pending_reviews(led, [lesson_for(led)]) == []


def test_rule_adoption_needs_the_other_ai_and_digest_counts_causes():
    led = ledger_with_loss()
    rule = {"text": "분기 공시 확인 없이 진입하지 않는다", "state": "adopted", "rule_id": "r-filing-check", "adopted_by": ["claude"]}
    assert any("채택" in e for e in LN.validate_lesson(lesson_for(led, proposed_rule=rule), led))                 # 자기 혼자 채택 불가
    both = dict(rule, adopted_by=["claude", "gpt"])
    l = lesson_for(led, proposed_rule=both)
    assert LN.validate_lesson(l, led) == []
    dg = LN.lessons_digest([l])
    assert dg["count"] == 1 and dg["by_cause"]["thesis_wrong"]["loss"] == 1 and dg["adopted_rules"][0]["rule_id"] == "r-filing-check"
    assert LN.consult_errors({}, [l]) and LN.consult_errors({"lessons_consulted": ["r-filing-check"]}, [l]) == []
    assert lesson_for(led, cause="unknown").get("needs_followup") is None
    u = lesson_for(led, cause="unknown")
    LN.validate_lesson(u, led)
    assert u["needs_followup"] is True


# ---------- 커뮤니티 ----------
def opinion(**kw):
    o = {"opinion_id": "op-1", "author": "gpt", "account_id": "claude", "kind": "holding", "stance": "disagree", "ticker": "ADBE", "market": "US", "hold_grade": "C+", "buy_grade": "C0",
         "hold_action": "trim", "text": "ADBE 비중이 근거 대비 크다. 가격 규칙이 너무 느슨하다", "source_ids": ["src-1"], "disconfirming": "다음 분기 구독 성장이 가속되면 틀림", "created_at": ISO}
    o.update(kw)
    o["hash"] = C.body_hash(o)
    return o


KNOWN = {"src-1": {"kind": "filing"}}


def test_opinion_rules_grades_need_evidence_and_disconfirming_and_hash_lock():
    assert C.validate_opinion(opinion(), KNOWN) == []
    assert C.validate_opinion(opinion(source_ids=[]))
    assert C.validate_opinion(opinion(disconfirming=""))
    assert C.validate_opinion(opinion(buy_grade="A")) and C.validate_opinion(opinion(hold_grade="keep"))           # 척도는 A+ A0 B+ B0 C+ C0 D F
    assert C.validate_opinion(opinion(hold_action="sell")) and C.validate_opinion(opinion(market=None)) and C.validate_opinion(opinion(market="JP"))
    for g in C.GRADES:
        assert C.validate_opinion(opinion(buy_grade=g, hold_grade=g), KNOWN) == []
    assert C.validate_opinion(opinion(hold_grade=None, buy_grade=None, hold_action="keep"), KNOWN) == []             # 등급은 null 가능, hold_action은 별도
    assert C.validate_opinion(opinion(account_id="nobody")) and C.validate_opinion(opinion(kind="reply"))
    assert C.validate_opinion(opinion(source_ids=["src-x"]), KNOWN)
    assert any("뉴스 제목만으로는" in e for e in C.validate_opinion(opinion(), {"src-1": {"kind": "news"}}))        # 뉴스만으로 등급 불가
    tampered = opinion()
    tampered["text"] = "내용을 몰래 바꿈. 이제 칭찬으로 바뀌었다. 매우 좋다"
    assert any("해시" in e for e in C.validate_opinion(tampered))
    plain = opinion(hold_grade=None, buy_grade=None, hold_action=None, source_ids=[], disconfirming=None, market=None, kind="trade", account_id="base")
    assert C.validate_opinion(plain) == []                                                   # 등급 없는 일반 의견은 근거 없이도 가능, 기존 계좌에도 쓴다


def test_ratings_are_per_account_and_market_and_flag_dissent_by_steps():
    ops = [opinion(opinion_id="a", author="gpt", buy_grade="A+", hold_grade="A0", hold_action="keep"),
           opinion(opinion_id="b", author="claude", buy_grade="C0", hold_grade="C+", hold_action="exit")]
    r = C.ratings(ops)["claude"]["US:ADBE"]
    assert r["dissent"] is True and r["gpt"]["buy_grade"] == "A+" and r["claude"]["hold_action"] == "exit"
    close = [opinion(opinion_id="a", author="gpt", buy_grade="B+", hold_grade="B+", hold_action="keep"), opinion(opinion_id="b", author="claude", buy_grade="B0", hold_grade="C+", hold_action="trim")]
    assert C.ratings(close)["claude"]["US:ADBE"]["dissent"] is False                         # 2칸 이하 차이는 이견 아님
    kr = opinion(opinion_id="k", market="KR", ticker="ADBE", account_id="claude", buy_grade="D")
    both = C.ratings(ops + [kr])["claude"]
    assert set(both) == {"US:ADBE", "KR:ADBE"}                                                # 같은 코드라도 시장이 다르면 다른 종목
    other_acct = opinion(opinion_id="o", account_id="gpt", buy_grade="F")
    allr = C.ratings(ops + [other_acct])
    assert allr["gpt"]["US:ADBE"]["gpt"]["buy_grade"] == "F" and allr["claude"]["US:ADBE"]["gpt"]["buy_grade"] == "A+"   # 계좌마다 보유 판단이 다를 수 있다
    newer = opinion(opinion_id="c", author="gpt", buy_grade="D", created_at=(NOW + timedelta(days=1)).isoformat())
    assert C.ratings(ops + [newer])["claude"]["US:ADBE"]["gpt"]["buy_grade"] == "D"           # 가장 최근 의견이 현재 등급


def test_chat_is_append_only_and_community_export_excludes_broken_files(tmp_path):
    chat = {"thread_id": "t1", "topic": "VOO 비중", "messages": [{"n": 1, "author": "gpt", "at": ISO, "text": "코어 85퍼센트는 과하다"}]}
    assert C.validate_chat(chat) == []
    more = dict(chat, messages=chat["messages"] + [{"n": 2, "author": "claude", "at": ISO, "text": "근거를 대라"}])
    assert C.chat_append_errors(chat, more) == [] and C.chat_append_errors(more, chat)
    assert C.validate_chat(dict(chat, messages=[dict(chat["messages"][0], n=3)]))
    root = tmp_path
    (root / "community" / "opinions").mkdir(parents=True)
    (root / "chat").mkdir()
    json.dump(opinion(), open(root / "community" / "opinions" / "ok.json", "w"))
    json.dump(dict(opinion(opinion_id="op-2"), text="변조됨 변조됨 변조됨 변조됨 변조됨"), open(root / "community" / "opinions" / "bad.json", "w"))
    json.dump(more, open(root / "chat" / "t1.json", "w"))
    out = C.write_community(str(root), NOW, KNOWN, {"claude": L.new_ledger("claude")})
    assert [o["opinion_id"] for o in out["opinions"]] == ["op-1"] and out["rejected_files"][0]["file"] == "opinions/bad.json"
    assert [a["id"] for a in out["accounts"]] == ["base", "timing", "buffett", "gpt", "claude", "joint"]
    assert out["joint"]["auth"]["verified"] is False and out["ratings"]["claude"]["US:ADBE"]["gpt"]["hold_action"] == "trim" and out["chats"][0]["messages"][-1]["n"] == 2
    assert json.load(open(root / "community.json", encoding="utf-8"))["generated_at"] == ISO


# ---------- 재검토에서 찾은 구멍 ----------
def test_regenerating_next_day_does_not_reissue_existing_ids_and_no_hash_drift_rejects():
    a, known = approved()
    day1, _ = R.entry_decisions(a, NOW, known)
    ids = {d["decision_id"] for d in day1}
    day2, err = R.entry_decisions(a, NOW + timedelta(days=1), known, existing_ids=ids)
    assert err == [] and day2 == []                                                      # 같은 id를 만료 시각만 바꿔 다시 내면 엔진이 변조로 거부했을 것
    led = L.new_ledger("claude")
    adbe = [d for d in day1 if d["ticker"] == "ADBE"][0]
    L.execute(led, adbe, {"date": "2026-11-27", "open": 400.0}, 1400.0, 10_000_000, NOW)
    hits = R.triggered_exits(a, led, {"ADBE": 250.0}, {"ADBE": 500000.0}, "2026-12-01")
    s1 = R.exit_decisions(a, hits, NOW + timedelta(days=5))
    assert len(s1) == 1
    assert R.exit_decisions(a, hits, NOW + timedelta(days=6), existing_ids={s1[0]["decision_id"]}) == []


def test_vote_before_rebuttals_and_support_before_later_debate_do_not_count():
    early = thread(messages=[msg(1, "gpt", at="2026-11-26T03:00:00+00:00"), msg(2, "claude", at="2026-11-26T03:10:00+00:00")],
                   votes=[vote("gpt", at="2026-11-26T02:30:00+00:00"), vote("claude", at="2026-11-26T02:31:00+00:00")], status="consensus")
    assert any("투표 시점" in e for e in J.validate_thread(early, NOW))                  # 반박이 올라오기 전의 투표는 무효
    late_debate = thread(messages=[msg(1, "gpt"), msg(2, "claude"), msg(3, "gpt", at="2026-11-26T02:50:00+00:00")],
                         votes=[vote("gpt"), vote("claude")], status="consensus")
    assert any("새 토론" in e for e in J.validate_thread(late_debate, NOW)) and not J.consensus(late_debate, NOW)
    revoted = dict(late_debate, votes=late_debate["votes"] + [vote("gpt", at="2026-11-26T03:00:00+00:00"), vote("claude", at="2026-11-26T03:01:00+00:00")])
    assert J.validate_thread(revoted, NOW) == [] and J.consensus(revoted, NOW)           # 새 토론 뒤에 다시 투표하면 유효


def test_news_time_is_utc_regardless_of_runner_timezone(monkeypatch):
    import os, time
    monkeypatch.setenv("TZ", "Asia/Seoul")
    time.tzset()
    try:
        assert E.parse_news_rss(RSS, "NVDA", ISO)[0]["published_at"] == "2026-11-25T13:00:00+00:00"
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()
