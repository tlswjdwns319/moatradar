import os
import copy
import json
from datetime import datetime, timedelta, timezone

import pytest

from moatradar.aiinvest import analysis as A, sign as S, community as C, decision as D, evidence as E, joint as J, learning as LN, ledger as L, rules as R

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
    facts = {"facts": {"us-gaap": {"Revenues": {"units": {"USD": [{"form": "10-K", "fp": "FY", "start": "2025-02-01", "end": "2026-01-31", "val": 130e9, "filed": "2026-02-20"},
                                                                 {"form": "10-Q", "fp": "Q1", "end": "2026-04-30", "val": 44e9}]}},
                                   "NetIncomeLoss": {"units": {"USD": [{"form": "10-K", "fp": "FY", "start": "2025-02-01", "end": "2026-01-31", "val": 72e9, "filed": "2026-02-20"}]}}}}}
    fin = E.parse_sec_facts(facts, "NVDA", ISO)[0]
    assert fin["data"]["revenue"] == 130e9 and fin["data"]["net_income"] == 72e9 and fin["data"]["cfo"] is None and fin["data"]["mixed_periods"] is False
    assert E.parse_sec_facts({"facts": {}}, "NVDA", ISO) == []       # 없으면 만들지 않는다
    extra = {"facts": {"dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [{"end": "2026-08-20", "val": 2.5e9, "filed": "2026-08-25"}, {"end": "2026-11-20", "val": 2.4e9, "filed": "2026-11-25"}]}}},
                       "us-gaap": {"NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": [{"form": "10-Q", "start": "2026-02-01", "end": "2026-10-31", "val": 40e9, "filed": "2026-11-25"},
                                                                                                 {"form": "10-Q", "start": "2026-02-01", "end": "2026-07-31", "val": 25e9, "filed": "2026-08-25"}]}},
                                   "Revenues": {"units": {"USD": [{"form": "10-K", "fp": "FY", "start": "2025-02-01", "end": "2026-01-31", "val": 130e9}]}}}}}
    ex = E.parse_sec_extra(extra, "NVDA", ISO)[0]
    assert ex["data"]["shares_outstanding"] == 2.4e9 and ex["data"]["shares_as_of"] == "2026-11-20"           # 가장 최근 주식수
    assert ex["data"]["ytd"]["cfo"] == {"val": 40e9, "start": "2026-02-01", "end": "2026-10-31"} and "revenue" not in ex["data"]["ytd"]   # 최신 10-Q 누계만, 10-K 연간은 섞지 않는다
    assert ex["source_id"] and E.validate_item(ex) == [] and E.parse_sec_extra({"facts": {}}, "NVDA", ISO) == []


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
def relock(a):
    """내용을 고친 뒤 다시 잠그고, 상대 AI가 새 해시를 다시 교차검증한 상태로 만든다(테스트용)."""
    a["hash"] = A.lock_hash(a)
    a["cross_checks"] = [{"author": "gpt", "verdict": "approve", "analyzed_hash": a["hash"], "at": ISO}]


def approved(**kw):
    sid = E.source_id("filing", "ADBE", "k")
    a = {"analysis_id": "claude-2026-11-26-first", "author": "claude", "account_id": "claude", "model_id": "m", "created_at": ISO, "status": "approved_for_decision",
         "core": {"ticker": "VOO", "weight": 0.85}, "alternatives_considered": ["VOO 100%"], "limits": ["l"],
         "satellite": [{"ticker": "ADBE", "market": "US", "currency": "USD", "weight": 0.075, "thesis": "t",
                        "evidence": [{"claim": "c", "source_id": sid, "verified": True}], "disconfirming": ["d"], "kill_conditions": ["k"], "horizon_days": 180,
                        "vs_voo_case": "v", "kill_rules": [{"type": "price_below", "value": 300}, {"type": "loss_from_cost_pct", "value": 25}, {"type": "horizon_expired", "value": 180}]}]}
    a.update(kw)
    a["hash"] = A.lock_hash(a)
    a["cross_checks"] = [{"author": "gpt", "verdict": "approve", "analyzed_hash": a["hash"], "at": ISO}]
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
    relock(no_rules)
    ds2, e2 = R.entry_decisions(no_rules, NOW, known)
    assert ds2 == [] and any("kill_rules" in x for x in e2)                              # 청산 규칙 없는 위성은 거부
    kr = copy.deepcopy(a)
    kr["core"]["ticker"] = "069500.KS"
    relock(kr)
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
    relock(a)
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


def keyfile(tmp_path, gpt_pub, claude_pub, **kw):
    import os
    k = {"keys": {"gpt": {"public": gpt_pub, "fingerprint": S.fingerprint(gpt_pub), "registered_at": ISO},
                  "claude": {"public": claude_pub, "fingerprint": S.fingerprint(claude_pub), "registered_at": ISO}},
         "custody_attested_by": "user", "custody_attested_at": ISO, "custody_note": "GPT 비밀키는 GPT 실행 환경에, Claude 비밀키는 Claude 샌드박스에만 있고 서로 못 본다"}
    k.update(kw)
    os.makedirs(os.path.join(str(tmp_path), "joint"), exist_ok=True)
    json.dump(k, open(os.path.join(str(tmp_path), "joint", "KEYS.json"), "w"))
    return k


def write_joint_analyses(ai_dir):
    """공동 제안이 가리킬 두 AI의 승인된 분석 파일을 ai/analysis 아래에 실제로 만든다. 스레드용 참조 {gpt:, claude:}를 돌려준다."""
    refs = {}
    for who, other in (("gpt", "claude"), ("claude", "gpt")):
        a, _ = approved(analysis_id=f"{who}-a", author=who, account_id=who)
        a["cross_checks"] = [{"author": other, "verdict": "approve", "analyzed_hash": a["hash"], "at": ISO}]
        d = os.path.join(str(ai_dir), "analysis", who)
        os.makedirs(d, exist_ok=True)
        json.dump(a, open(os.path.join(d, "a.json"), "w"))
        refs[who] = {"analysis_id": a["analysis_id"], "hash": a["hash"], "locked_at": "2026-11-26T01:00:00+00:00"}
    return refs


def signed_thread(gpt_priv, claude_priv, **kw):
    t = thread(messages=[msg(1, "gpt"), msg(2, "claude")], status="consensus", **kw)
    t["votes"] = [J.sign_vote(t, "gpt", "support", "gpt 지지 이유", "2026-11-26T02:30:00+00:00", gpt_priv),
                  J.sign_vote(t, "claude", "support", "claude 지지 이유", "2026-11-26T02:31:00+00:00", claude_priv)]
    return t


def test_ed25519_signatures_bind_proposal_order_author_stance_and_time():
    priv, pub = S.generate()
    m = S.message("p1", "h" * 64, "gpt", "support", "2026-11-26T02:30:00+00:00")
    sig = S.sign(priv, m)
    assert S.verify(pub, m, sig)
    for other in (S.message("p2", "h" * 64, "gpt", "support", "2026-11-26T02:30:00+00:00"), S.message("p1", "x" * 64, "gpt", "support", "2026-11-26T02:30:00+00:00"),
                  S.message("p1", "h" * 64, "claude", "support", "2026-11-26T02:30:00+00:00"), S.message("p1", "h" * 64, "gpt", "oppose", "2026-11-26T02:30:00+00:00"),
                  S.message("p1", "h" * 64, "gpt", "support", "2026-11-26T02:31:00+00:00")):
        assert not S.verify(pub, other, sig)                                           # 다른 제안, 다른 주문, 다른 작성자, 다른 입장, 다른 시각으로 재사용 불가
    assert not S.verify(S.generate()[1], m, sig) and not S.verify(pub, m, "AAAA") and not S.verify("not-base64", m, sig)


def test_key_registry_needs_two_distinct_keys_and_user_custody_attestation(tmp_path):
    (_, gp), (_, cp) = S.generate(), S.generate()
    ok = keyfile(tmp_path, gp, cp)
    assert S.validate_keys(ok) == []
    assert S.validate_keys(keyfile(tmp_path, gp, gp))                                  # 같은 공개키 = 독립성 없음
    assert S.validate_keys(dict(ok, custody_attested_by="claude")) and S.validate_keys(dict(ok, custody_note="짧음"))
    assert S.validate_keys({"keys": {"gpt": ok["keys"]["gpt"]}})
    bad = json.loads(json.dumps(ok))
    bad["keys"]["gpt"]["fingerprint"] = "0" * 16
    assert S.validate_keys(bad)
    p = tmp_path / "k.key"
    S.write_private_key(str(p), "secret")
    assert oct(p.stat().st_mode & 0o777) == "0o600"
    with pytest.raises(FileExistsError):
        S.write_private_key(str(p), "again")                                           # 기존 비밀키를 덮어쓰지 않는다


def test_joint_decision_needs_registered_attested_keys_and_valid_signatures(tmp_path):
    root = str(tmp_path)
    (gpriv, gpub), (cpriv, cpub) = S.generate(), S.generate()
    refs = write_joint_analyses(tmp_path)
    t = signed_thread(gpriv, cpriv, analyses=refs)
    d, err = J.make_joint_decision(t, NOW, root)
    assert d is None and "KEYS.json 없음" in err[0]                                    # 키 등록 전에는 합의가 나도 결정 없음
    keyfile(tmp_path, gpub, cpub, custody_attested_by="gpt")
    assert J.make_joint_decision(t, NOW, root)[0] is None and not J.auth_status(root)["verified"]       # 사용자 보관 확인이 없으면 불가
    keyfile(tmp_path, gpub, cpub)
    d, err = J.make_joint_decision(t, NOW, root)
    assert err == [] and d["state"] == "approved" and D.validate_decision(d, NOW) == [] and J.auth_status(root)["method"] == "ed25519"
    unsigned = dict(t, votes=[{k: v for k, v in x.items() if k != "signature"} for x in t["votes"]])
    assert any("서명 없음" in e for e in J.make_joint_decision(unsigned, NOW, root)[1])
    forged = signed_thread(gpriv, S.generate()[0], analyses=refs)                                     # Claude 표를 다른 키로 서명(예: GPT가 대신 서명)
    assert any("서명 검증 실패" in e for e in J.make_joint_decision(forged, NOW, root)[1])
    swapped = signed_thread(cpriv, gpriv, analyses=refs)                                              # 서로 키를 바꿔 서명해도 불가
    assert J.make_joint_decision(swapped, NOW, root)[0] is None
    changed = json.loads(json.dumps(t))
    changed["order"]["target_weight"] = 0.5                                            # 서명 뒤에 주문을 바꾸면 해시가 달라져 서명이 무효
    assert J.make_joint_decision(changed, NOW, root)[0] is None
    assert J.make_joint_decision(thread(analyses=refs), NOW, root)[0] is None
    for st in ("withdrawn", "rejected"):                                                 # 철회나 기각된 제안은 표와 서명이 유효해도 결정이 안 된다
        assert "상태" in J.make_joint_decision(dict(t, status=st), NOW, root)[1][0]
    assert J.make_joint_decision(signed_thread(gpriv, cpriv), NOW, root)[0] is None       # 파일에 없는 분석을 가리키는 제안은 무효(lock() 가짜 참조)
    fake_hash = dict(refs, gpt=dict(refs["gpt"], hash="0" * 64))
    assert any("해시" in e for e in J.make_joint_decision(signed_thread(gpriv, cpriv, analyses=fake_hash), NOW, root)[1])
    p = tmp_path / "analysis" / "gpt" / "a.json"
    a = json.load(open(p))
    a["status"] = "cross_checked"
    json.dump(a, open(p, "w"))
    assert any("approved_for_decision" in e or "해시" in e for e in J.make_joint_decision(t, NOW, root)[1])     # 승인 상태가 아닌 분석으로는 공동 결정 불가
    a["status"] = "approved_for_decision"
    json.dump(a, open(p, "w"))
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


def test_independent_analysis_needs_no_cross_check_but_joint_needs_the_other_ais_of_this_exact_hash():
    a, known = approved()
    assert A.validate_analysis(a) == [] and R.entry_decisions(a, NOW, known)[1] == []
    for cc in ([], [{"author": "gpt", "verdict": "reject", "analyzed_hash": a["hash"], "at": ISO}]):      # 독립 계좌는 상대 AI의 승인이 없어도, 반대해도 막히지 않는다
        b = dict(a, cross_checks=cc)
        assert A.validate_analysis(b) == [] and R.entry_decisions(b, NOW, known)[1] == []
    j = dict(a, account_id="joint")
    j["hash"] = A.lock_hash(j)
    for bad in ([], [{"author": "claude", "verdict": "approve", "analyzed_hash": j["hash"], "at": ISO}],           # 자기 자신의 검증
                [{"author": "gpt", "verdict": "reject", "analyzed_hash": j["hash"], "at": ISO}],
                [{"author": "gpt", "verdict": "approve", "analyzed_hash": "0" * 64, "at": ISO}]):                    # 다른 버전의 해시
        b = dict(j, cross_checks=bad)
        assert any("교차검증" in e for e in A.validate_analysis(b))
    assert A.validate_analysis(dict(j, cross_checks=[{"author": "gpt", "verdict": "approve", "analyzed_hash": j["hash"], "at": ISO}])) == []
    c = copy.deepcopy(a)
    c["satellite"][0]["thesis"] = "교차검증 뒤에 몰래 바꿈"
    assert R.entry_decisions(c, NOW, known)[0] == []                                                                  # 내용이 바뀌면 해시 불일치
    d = dict(a)
    d["cross_checks"] = a["cross_checks"] + [{"author": "gpt", "verdict": "approve", "analyzed_hash": a["hash"], "at": ISO, "note": "추가"}]
    assert A.lock_hash(d) == a["hash"]                                                                               # 교차검증 추가는 잠금 해시를 안 바꾼다


def test_parse_dart_facts_and_shares_offline():
    rows = [{"sj_div": "IS", "account_nm": "매출액", "thstrm_amount": "300,000,000", "frmtrm_amount": "250,000,000", "bfefrmtrm_amount": "200,000,000"},
            {"sj_div": "IS", "account_nm": "영업이익", "thstrm_amount": "60,000,000", "frmtrm_amount": "30,000,000", "bfefrmtrm_amount": "20,000,000"},
            {"sj_div": "CF", "account_nm": "영업활동현금흐름", "thstrm_amount": "80,000,000", "frmtrm_amount": "50,000,000", "bfefrmtrm_amount": "40,000,000"},
            {"sj_div": "CF", "account_nm": "유형자산의 취득", "thstrm_amount": "-30,000,000", "frmtrm_amount": "-20,000,000", "bfefrmtrm_amount": "-10,000,000"}]
    shares = [{"se": "우선주", "istc_totqy": "1,000", "tesstk_co": "0", "stlm_dt": "2025-12-31"},
              {"se": "보통주", "istc_totqy": "728,002,365", "tesstk_co": "2,002,365", "stlm_dt": "2025-12-31"}]
    items = E.parse_dart_facts({"year": 2025, "fs_div": "CFS", "fin_rows": rows, "shares_rows": shares}, "000660.KS", ISO)
    fin = next(i for i in items if "dart-facts" in i["title"] or i["data"].get("years"))
    assert fin["data"]["last_year"] == 2025 and fin["data"]["years"]["2023"]["rev"] == 200e6 and fin["data"]["years"]["2025"]["op"] == 60e6
    assert fin["data"]["years"]["2025"]["capex"] == -30e6 and fin["data"]["currency"] == "KRW"
    sh = next(i for i in items if i["data"].get("shares_outstanding"))
    assert sh["data"]["shares_issued"] == 728002365 and sh["data"]["shares_outstanding"] == 726000000 and sh["data"]["shares_as_of"] == "2025-12-31"
    assert all(E.validate_item(i) == [] for i in items)
    assert E.parse_dart_facts({"year": 2025, "fin_rows": [], "shares_rows": []}, "000660.KS", ISO) == []       # 없으면 만들지 않는다


def test_collect_kr_uses_dart_facts_and_survives_failures():
    rows = [{"sj_div": "IS", "account_nm": "매출액", "thstrm_amount": "1,000", "frmtrm_amount": "900", "bfefrmtrm_amount": "800"}]
    pack, errs = E.collect("005930.KS", "KR", {"facts": lambda t: {"year": 2025, "fin_rows": rows, "shares_rows": []},
                                               "news": lambda t: (_ for _ in ()).throw(TimeoutError("x"))}, NOW)
    assert errs == ["005930.KS news TimeoutError"] and any(i["kind"] == "financial" and i["data"].get("years") for i in pack["items"])
    assert E.validate_pack(pack) == [] and E.has_primary_evidence([i["source_id"] for i in pack["items"]], {i["source_id"]: i for i in pack["items"]})


def test_parse_summary_drops_partial_session_bar():
    from moatradar.aiinvest import market as M
    def payload(rmt):
        ts = [1000, 2000, 3000, 4000]
        return {"chart": {"result": [{"timestamp": ts, "indicators": {"quote": [{"open": [1, 1, 1, 1], "high": [1, 1, 1, 1], "low": [1, 1, 1, 1], "close": [10.0, 11.0, 12.0, 5.0], "volume": [1, 1, 1, 1]}], "adjclose": [{"adjclose": [10.0, 11.0, 12.0, 5.0]}]},
                                  "meta": {"currency": "KRW", "instrumentType": "EQUITY", "regularMarketTime": rmt, "currentTradingPeriod": {"regular": {"start": 3900, "end": 4900}}}}]}}
    mid = M.parse_summary(payload(4200))                    # 장 마감 전 값: 마지막 봉(5.0)은 종가가 아니다
    assert mid["last_close"] == 12.0 and mid["partial_bar_dropped"] is True and mid["bars"] == 3
    done = M.parse_summary(payload(4890))                   # 마감 직후 값(종가 확정): 그대로 쓴다
    assert done["last_close"] == 5.0 and done["partial_bar_dropped"] is False
    plain = M.parse_summary({"chart": {"result": [{"timestamp": [1, 2], "indicators": {"quote": [{"open": [1, 1], "high": [1, 1], "low": [1, 1], "close": [1.0, 2.0], "volume": [1, 1]}], "adjclose": [{"adjclose": [1.0, 2.0]}]}, "meta": {}}]}})
    assert plain["last_close"] == 2.0 and plain["partial_bar_dropped"] is False       # 메타가 없으면 건드리지 않는다


def test_parse_summary_ten_minutes_before_close_is_not_a_confirmed_close():
    """재현: 한국장 15:20:01에 받은 값이 end-600 허용치 때문에 마감 후 확정 종가로 통과하던 오류. 종료 15:30이면 end=4900일 때 15:20은 4300이다."""
    from moatradar.aiinvest import market as M
    def payload(rmt):
        ts = [1000, 2000, 3000, 4000]
        return {"chart": {"result": [{"timestamp": ts, "indicators": {"quote": [{"open": [1, 1, 1, 1], "high": [1, 1, 1, 1], "low": [1, 1, 1, 1], "close": [10.0, 11.0, 12.0, 5.0], "volume": [1, 1, 1, 1]}], "adjclose": [{"adjclose": [10.0, 11.0, 12.0, 5.0]}]},
                                  "meta": {"currency": "KRW", "instrumentType": "EQUITY", "regularMarketTime": rmt, "currentTradingPeriod": {"regular": {"start": 3900, "end": 4900}}}}]}}
    ten_before = M.parse_summary(payload(4300))                                    # 시각을 몰라도 마지막 체결이 종료 600초 전이면 버린다
    assert ten_before["last_close"] == 12.0 and ten_before["partial_bar_dropped"] is True
    assert M.parse_summary(payload(4300), now=4301)["partial_bar_dropped"] is True  # 조회 시각이 장중이면 버린다
    assert M.parse_summary(payload(4300), now=4300)["last_close"] == 12.0
    late = M.parse_summary(payload(4300), now=4950)                                # 장이 끝난 뒤 조회: 마지막 체결이 일찍이어도 종가는 확정(거래 드문 종목)
    assert late["last_close"] == 5.0 and late["partial_bar_dropped"] is False
    assert M.parse_summary(payload(4890), now=4950)["last_close"] == 5.0           # 마감 직후도 그대로
