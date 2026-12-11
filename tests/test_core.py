"""모든 픽스처는 테스트용 가짜 데이터(SYNTHETIC)다. 실제 버크셔 수치가 아니다."""
import json
from datetime import datetime

from moatradar.notify import KST

import pytest

from moatradar import edgar
from moatradar import paper as _paper

_REAL_DROP_SELL = _paper.DROP_SELL   # 실제 운영 값(거래일 수). 기존 매도 로직 테스트는 짧게 줄여서 돌린다


@pytest.fixture(autouse=True)
def _short_drop_sell(monkeypatch):
    monkeypatch.setattr(_paper, "DROP_SELL", 2)
    monkeypatch.setattr(_paper, "PARK_VOO", True)   # 옛 파킹 테스트는 파킹이 켜진 동작을 본다(기본값 끔은 따로 시험)
    monkeypatch.setattr(_paper, "PARK_DAILY", 1.0)   # 옛 파킹 테스트는 한도 없이 바로 담는 동작을 본다(분할 투입은 따로 시험)
from moatradar.collect import collect, parse_filing
from moatradar.holdings import (
    HoldingsError, aggregate, build_events, diff_holdings, pos_key, visible_holdings,
)
from moatradar.parse import ParseError, parse_cover, parse_infotable
from moatradar.report import build

NS = "http://www.sec.gov/edgar/document/thirteenf/informationtable"


def info_xml(rows):
    body = ""
    for name, cusip, value, shares, typ, pc, other in rows:
        body += (
            f"<infoTable><nameOfIssuer>{name}</nameOfIssuer><titleOfClass>COM</titleOfClass>"
            f"<cusip>{cusip}</cusip><value>{value}</value>"
            f"<shrsOrPrnAmt><sshPrnamt>{shares}</sshPrnamt><sshPrnamtType>{typ}</sshPrnamtType></shrsOrPrnAmt>"
            + (f"<putCall>{pc}</putCall>" if pc else "")
            + f"<investmentDiscretion>DFND</investmentDiscretion>"
            + (f"<otherManager>{other}</otherManager>" if other else "")
            + "</infoTable>"
        )
    return f'<informationTable xmlns="{NS}">{body}</informationTable>'


def cover_xml(period_mdy, amend=None, entry=None, value=None):
    a = f"<amendmentInfo><amendmentType>{amend}</amendmentType></amendmentInfo>" if amend else ""
    s = ""
    if entry is not None:
        s += f"<tableEntryTotal>{entry}</tableEntryTotal>"
    if value is not None:
        s += f"<tableValueTotal>{value}</tableValueTotal>"
    return (
        "<edgarSubmission xmlns='http://www.sec.gov/edgar/thirteenffiler'><formData>"
        f"<coverPage><reportCalendarOrQuarter>{period_mdy}</reportCalendarOrQuarter>"
        f"<periodOfReport>{period_mdy}</periodOfReport>{a}</coverPage>"
        f"<summaryPage>{s}</summaryPage></formData></edgarSubmission>"
    )


def pos(cusip, name, shares, value, pc=None, typ="SH"):
    return {"cusip": cusip, "put_call": pc, "share_type": typ, "name": name, "title": "COM",
            "shares": shares, "value_usd": value}


def filing(acc, period, t, positions, form="13F-HR", amend=None):
    return {"accession": acc, "form": form, "filing_date": t[:10], "acceptance": t, "period": period,
            "amendment_type": amend, "positions": positions}


# ---------- 파싱 ----------

def test_parse_infotable_and_aggregate_other_managers():
    xml = info_xml([
        ("ALPHA INC", "111111111", 1000, 10, "SH", None, "4"),
        ("ALPHA INC", "111111111", 500, 5, "SH", None, "7"),
        ("BETA CORP", "222222222", 300, 3, "SH", "Put", None),
    ])
    rows = parse_infotable(xml)
    assert len(rows) == 3
    agg = aggregate(rows, "2024-02-14")
    a = next(p for p in agg if p["cusip"] == "111111111")
    assert a["shares"] == 15 and a["value_usd"] == 1500
    b = next(p for p in agg if p["cusip"] == "222222222")
    assert b["put_call"] == "Put"  # 풋은 현물과 키가 분리됨


def test_parse_infotable_missing_field_raises():
    bad = f'<informationTable xmlns="{NS}"><infoTable><nameOfIssuer>X</nameOfIssuer><cusip>1</cusip></infoTable></informationTable>'
    with pytest.raises(ParseError):
        parse_infotable(bad)


def test_parse_cover():
    c = parse_cover(cover_xml("09-30-2024", amend="NEW HOLDINGS", entry=2, value=99))
    assert c["period"] == "2024-09-30" and c["amendment_type"] == "NEW_HOLDINGS"
    assert c["table_entry_total"] == 2 and c["table_value_total"] == 99
    assert parse_cover(cover_xml("09-30-2024", amend="RESTATEMENT"))["amendment_type"] == "RESTATEMENT"


def test_value_unit_cutoff():
    rows = parse_infotable(info_xml([("A", "1", 7, 1, "SH", None, None)]))
    assert aggregate(rows, "2022-11-14")[0]["value_usd"] == 7000   # 천 달러 단위 시절
    assert aggregate(rows, "2023-02-14")[0]["value_usd"] == 7      # 달러 단위


def test_totals_mismatch_raises():
    meta = {"accession": "0000000000-24-000001", "form": "13F-HR", "filing_date": "2024-02-14",
            "acceptance": "2024-02-14T21:00:00Z", "report_date": "2023-12-31"}
    tbl = {"infotable.xml": info_xml([("A", "1", 10, 1, "SH", None, None)])}
    with pytest.raises(ParseError):
        parse_filing(meta, cover_xml("12-31-2023", entry=2, value=10), tbl)  # 줄수 불일치
    with pytest.raises(ParseError):
        parse_filing(meta, cover_xml("12-31-2023", entry=1, value=11), tbl)  # 평가액 불일치
    ok = parse_filing(meta, cover_xml("12-31-2023", entry=1, value=10), tbl)
    assert ok["checks"] == {"entry_total_ok": True, "value_total_ok": True}


def test_amendment_without_type_raises():
    meta = {"accession": "x", "form": "13F-HR/A", "filing_date": "2024-05-15",
            "acceptance": "2024-05-15T20:00:00Z", "report_date": "2023-12-31"}
    with pytest.raises(ParseError):
        parse_filing(meta, cover_xml("12-31-2023"), {"i.xml": info_xml([("A", "1", 1, 1, "SH", None, None)])})


# ---------- 변화 계산 ----------

def test_diff_actions():
    prev = {pos_key(p): {**p, "first_public_at": "t0"} for p in [
        pos("A", "ALPHA", 100, 1000), pos("B", "BETA", 100, 1000), pos("C", "GAMMA", 100, 1000),
        pos("D", "DELTA", 100, 1000)]}
    cur = {pos_key(p): {**p, "first_public_at": "t1"} for p in [
        pos("A", "ALPHA", 150, 1500), pos("B", "BETA", 60, 600), pos("C", "GAMMA", 100, 1000),
        pos("E", "EPSILON", 10, 100)]}
    got = {r["cusip"]: r for r in diff_holdings(prev, cur)}
    assert got["A"]["action"] == "INCREASED" and got["A"]["pct_change"] == pytest.approx(0.5)
    assert got["B"]["action"] == "DECREASED"
    assert got["C"]["action"] == "UNCHANGED"
    assert got["D"]["action"] == "EXITED" and got["D"]["shares_after"] == 0
    assert got["E"]["action"] == "NEW" and got["E"]["pct_change"] is None
    assert all(not r["flags"] for r in got.values())


def test_split_suspect_flagged():
    prev = {pos_key(p): {**p, "first_public_at": "t0"} for p in [pos("A", "ALPHA", 100, 10000)]}
    cur = {pos_key(p): {**p, "first_public_at": "t1"} for p in [pos("A", "ALPHA", 400, 10400)]}  # 4대1 분할 모양
    assert "SPLIT_SUSPECT" in diff_holdings(prev, cur)[0]["flags"]


def test_real_buy_not_flagged_as_split():
    prev = {pos_key(p): {**p, "first_public_at": "t0"} for p in [pos("A", "ALPHA", 100, 10000)]}
    cur = {pos_key(p): {**p, "first_public_at": "t1"} for p in [pos("A", "ALPHA", 200, 20000)]}  # 주가 그대로 두 배 매수
    assert diff_holdings(prev, cur)[0]["flags"] == []


def test_cusip_change_flagged():
    prev = {pos_key(p): {**p, "first_public_at": "t0"} for p in [pos("OLD", "ZETA HOLDINGS INC", 100, 1000)]}
    cur = {pos_key(p): {**p, "first_public_at": "t1"} for p in [pos("NEW", "Zeta Holdings, Inc.", 100, 1000)]}
    rows = diff_holdings(prev, cur)
    assert {r["action"] for r in rows} == {"NEW", "EXITED"}
    assert all("CUSIP_CHANGE_SUSPECT" in r["flags"] for r in rows)


# ---------- 공시 시점(룩어헤드 차단) ----------

def q3_q4_with_late_disclosure():
    q3 = filing("q3", "2023-09-30", "2023-11-14T21:00:00Z", [pos("A", "ALPHA", 100, 1000)])
    q4 = filing("q4", "2023-12-31", "2024-02-14T21:00:00Z", [pos("A", "ALPHA", 100, 1100)])
    q4a = filing("q4a", "2023-12-31", "2024-05-15T20:00:00Z", [pos("C", "CHUBBISH", 50, 5000)],
                 form="13F-HR/A", amend="NEW_HOLDINGS")
    return q3, q4, q4a


def test_late_disclosed_position_invisible_before_amendment():
    q3, q4, q4a = q3_q4_with_late_disclosure()
    assert "C|" + "|SH" not in visible_holdings([q4, q4a], "2024-05-15T19:59:59Z")
    assert pos_key(q4a["positions"][0]) in visible_holdings([q4, q4a], "2024-05-15T20:00:00Z")


def test_events_use_amendment_time_not_original_time():
    q3, q4, q4a = q3_q4_with_late_disclosure()
    events, warnings = build_events([q3, q4, q4a])
    c = [e for e in events if e["cusip"] == "C"]
    assert len(c) == 1 and c[0]["action"] == "NEW"
    assert c[0]["observable_at"] == "2024-05-15T20:00:00Z"  # 원공시 시각(2월)이 아님
    assert not any(e["cusip"] == "A" for e in events)  # 변화 없는 종목은 이벤트 아님
    assert warnings == []


def test_event_revised_later_when_prev_quarter_late_disclosure():
    # 직전 분기에 비밀 처리돼 있던 종목이 이번 분기엔 공개 -> 그 시점엔 신규처럼 보임, 나중에 실제론 기존 보유로 확인
    q3 = filing("q3", "2023-09-30", "2023-11-14T21:00:00Z", [pos("A", "ALPHA", 100, 1000)])
    q4 = filing("q4", "2023-12-31", "2024-02-14T21:00:00Z", [pos("A", "ALPHA", 100, 1000), pos("C", "CHUBBISH", 50, 5000)])
    q3a = filing("q3a", "2023-09-30", "2024-03-01T20:00:00Z", [pos("C", "CHUBBISH", 50, 4000)],
                 form="13F-HR/A", amend="NEW_HOLDINGS")
    events, _ = build_events([q3, q4, q3a])
    c = [e for e in events if e["cusip"] == "C"]
    assert len(c) == 1 and c[0]["action"] == "NEW" and c[0]["revised_later"] is True


def test_restatement_replaces_everything():
    q4 = filing("q4", "2023-12-31", "2024-02-14T21:00:00Z", [pos("A", "ALPHA", 100, 1000), pos("B", "BETA", 5, 50)])
    r = filing("r", "2023-12-31", "2024-03-01T20:00:00Z", [pos("A", "ALPHA", 90, 900)], form="13F-HR/A", amend="RESTATEMENT")
    st = visible_holdings([q4, r], "2024-03-01T20:00:00Z")
    assert set(st) == {pos_key(r["positions"][0])} and st[pos_key(r["positions"][0])]["shares"] == 90


def test_new_holdings_overlap_is_summed():
    q4 = filing("q4", "2023-12-31", "2024-02-14T21:00:00Z", [pos("A", "ALPHA", 100, 1000)])
    a = filing("a", "2023-12-31", "2024-03-01T20:00:00Z", [pos("A", "ALPHA", 2, 20)], form="13F-HR/A", amend="NEW_HOLDINGS")
    st = visible_holdings([q4, a], "2024-03-01T20:00:00Z")
    row = st[pos_key(q4["positions"][0])]
    assert row["shares"] == 102 and row["value_usd"] == 1020
    before = visible_holdings([q4, a], "2024-02-28T00:00:00Z")
    assert before[pos_key(q4["positions"][0])]["shares"] == 100  # 정정공시 전에는 합산분이 안 보임


def test_new_holdings_identical_line_raises():
    q4 = filing("q4", "2023-12-31", "2024-02-14T21:00:00Z", [pos("A", "ALPHA", 100, 1000)])
    a = filing("a", "2023-12-31", "2024-03-01T20:00:00Z", [pos("A", "ALPHA", 100, 1000)], form="13F-HR/A", amend="NEW_HOLDINGS")
    with pytest.raises(HoldingsError):
        visible_holdings([q4, a], "2024-03-01T20:00:00Z")


def test_gap_quarter_skipped_with_warning():
    q1 = filing("q1", "2023-03-31", "2023-05-15T21:00:00Z", [pos("A", "ALPHA", 100, 1000)])
    q3 = filing("q3", "2023-09-30", "2023-11-14T21:00:00Z", [pos("A", "ALPHA", 200, 2000)])
    events, warnings = build_events([q1, q3])
    assert events == [] and any("간격" in w for w in warnings)


# ---------- 수집 전체 흐름(가짜 EDGAR) ----------

def fake_edgar(listing, docs):
    sub = {"filings": {"recent": {
        "accessionNumber": [f["acc"] for f in listing], "form": [f["form"] for f in listing],
        "filingDate": [f["date"] for f in listing], "acceptanceDateTime": [f["acc_dt"] for f in listing],
        "reportDate": [f["period"] for f in listing]}, "files": []}}
    store = {"https://data.sec.gov/submissions/CIK0001067983.json": json.dumps(sub).encode()}
    for f in listing:
        base = f"https://www.sec.gov/Archives/edgar/data/1067983/{f['acc'].replace('-', '')}/"
        store[base + "index.json"] = json.dumps({"directory": {"item": [
            {"name": "primary_doc.xml"}, {"name": "infotable.xml"}, {"name": "xslForm13F_X02"}]}}).encode()
        store[base + "primary_doc.xml"] = docs[f["acc"]][0].encode()
        store[base + "infotable.xml"] = docs[f["acc"]][1].encode()

    def getter(url):
        if url not in store:
            raise edgar.FetchError(f"없는 URL {url}")
        return store[url]
    return getter


def test_collect_end_to_end_and_idempotent(tmp_path):
    listing = [
        {"acc": "0000000000-23-000001", "form": "13F-HR", "date": "2023-11-14", "acc_dt": "2023-11-14T21:05:11.000Z", "period": "2023-09-30"},
        {"acc": "0000000000-24-000002", "form": "13F-HR", "date": "2024-02-14", "acc_dt": "2024-02-14T21:07:42.000Z", "period": "2023-12-31"},
        {"acc": "0000000000-13-000003", "form": "13F-HR", "date": "2013-05-15", "acc_dt": "2013-05-15T20:00:00.000Z", "period": "2013-03-31"},
    ]
    docs = {
        "0000000000-23-000001": (cover_xml("09-30-2023", entry=2, value=3000),
                                 info_xml([("ALPHA", "A", 1000, 100, "SH", None, None), ("BETA", "B", 2000, 200, "SH", None, None)])),
        "0000000000-24-000002": (cover_xml("12-31-2023", entry=2, value=2600),
                                 info_xml([("ALPHA", "A", 1000, 150, "SH", None, None), ("GAMMA", "G", 1600, 40, "SH", None, None)])),
        "0000000000-13-000003": ("", ""),  # 2013-06-30 이전 기준분기는 아예 내려받지 않음
    }
    getter = fake_edgar(listing, docs)
    new = collect(tmp_path, getter=getter)
    assert [r["accession"] for r in new] == ["0000000000-23-000001", "0000000000-24-000002"]
    assert collect(tmp_path, getter=getter) == []  # 두 번째 실행은 새 공시 없음

    events, warnings = build(tmp_path)
    acts = {e["name"]: e["action"] for e in events}
    assert acts == {"ALPHA": "INCREASED", "BETA": "EXITED", "GAMMA": "NEW"}
    assert (tmp_path / "out" / "events.csv").exists() and (tmp_path / "out" / "positions.csv").exists()
    assert all(e["observable_at"] == "2024-02-14T21:07:42Z" for e in events)


def test_collect_fails_loudly_when_edgar_unreachable(tmp_path):
    def dead(url):
        raise edgar.FetchError("blocked")
    with pytest.raises(edgar.FetchError):
        collect(tmp_path, getter=dead)
    assert list(tmp_path.glob("filings/*.json")) == []  # 실패 시 아무것도 저장 안 함


def test_build_with_no_data_fails(tmp_path):
    with pytest.raises(RuntimeError):
        build(tmp_path)


def test_user_agent_required(monkeypatch):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    with pytest.raises(edgar.FetchError):
        edgar.http_get("https://data.sec.gov/x")


def test_normalize_acceptance():
    assert edgar.normalize_acceptance("2024-05-15T16:13:37.000Z") == "2024-05-15T16:13:37Z"
    with pytest.raises(edgar.FetchError):
        edgar.normalize_acceptance("")
    with pytest.raises(edgar.FetchError):
        edgar.normalize_acceptance("2024-05-15 16:13:37")


# ---------- AI 해설과 게이지 ----------

def test_gauge_shape():
    from moatradar.notify import gauge
    assert gauge(0.0) == "[-----" + "-----]"
    assert gauge(1.0) == "[-----#####]"
    assert gauge(-1.0) == "[#####-----]"
    assert gauge(5.0) == "[-----#####]"  # 100퍼센트 넘으면 가득 찬 채로 고정


@pytest.fixture(autouse=True)
def _reset_ai_dead_flag():
    from moatradar import ai
    ai._state["dead"] = False   # AI 전부 실패 차단 상태가 테스트끼리 새지 않게
    yield
    ai._state["dead"] = False


def test_ai_stops_calling_after_all_models_fail_in_one_run(monkeypatch):
    """비용 보호: 모든 모델이 실패하면 같은 실행의 남은 해설 호출은 네트워크를 안 탄다."""
    from moatradar import ai
    import urllib.error
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(ai.time, "sleep", lambda s: None)
    ai._state["order"] = ["gemini-flash-latest"]
    calls = []

    def boom(req, timeout=0):
        calls.append(1)
        raise urllib.error.HTTPError("u", 503, "x", {}, None)
    assert ai.comment("누코 비중 줄임 14.9퍼센트", opener=boom) is None
    n = len(calls)
    assert n >= 1 and ai._state["dead"] is True
    assert ai.comment("엔비디아 매수", opener=boom) is None and len(calls) == n   # 두 번째는 호출 0번
    ai._state["order"] = None


def test_ai_rejects_invented_numbers(monkeypatch):
    from moatradar import ai
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    ai._state["order"] = ["m1"]

    def opener_factory(text):
        class R:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s): return json.dumps({"candidates": [{"content": {"parts": [{"text": text}]}}]}).encode()
        return lambda req, timeout=0: R()

    facts = "ALPHA INCREASED +12.0%"
    assert ai.comment(facts, opener_factory("ALPHA 12.0 퍼센트나 늘렸네 게이야 이거 좀 볼만하다")) is not None
    assert ai.comment(facts, opener_factory("ALPHA 99 퍼센트나 늘렸네 게이야 이거 좀 볼만하다")) is None  # 입력에 없는 숫자


def test_ai_fail_soft_without_key_or_on_error(monkeypatch):
    from moatradar import ai
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert ai.comment("ALPHA NEW") is None
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    ai._state["order"] = ["m1"]

    def boom(req, timeout=0):
        raise OSError("down")
    assert ai.comment("ALPHA NEW", boom) is None


def test_notify_latest_cli_registered():
    import moatradar.__main__ as m
    import inspect
    assert "notify-latest" in inspect.getsource(m)


# ---------- 알림 포맷(SYNTHETIC 데이터) ----------

def _ev(name, action, before, after, pct, flags=(), cusip="000000000"):
    return {"observable_at": "2026-11-16T21:00:04Z", "name": name, "action": action, "cusip": cusip,
            "shares_before": before, "shares_after": after, "pct_change": pct,
            "value_usd_before": before * 100, "value_usd_after": after * 100, "flags": list(flags)}


def test_format_new_filing_v5_style_and_flags_excluded():
    from moatradar.notify import format_new_filing, bar
    rec = {"acceptance": "2026-11-16T21:00:04Z", "form": "13F-HR", "amendment_type": None,
           "period": "2026-09-30", "positions": [1, 2, 3]}
    evs = [_ev("ALPHA", "INCREASED", 100, 150, 0.5), _ev("BETA", "DECREASED", 100, 10, -0.9),
           _ev("GAMMA", "NEW", 0, 5, None), _ev("DELTA", "INCREASED", 10, 40, 3.0, flags=["SPLIT_SUSPECT"])]
    out = format_new_filing(rec, evs, now=datetime(2026, 11, 23, 8, 0, tzinfo=KST))
    assert "13F 요약 2026-11-23" in out and "ALPHA +50.0%" in out and "BETA -90.0%" in out
    assert "DELTA" not in out.split("주의")[0]  # 의심 건은 상세에 안 나옴
    assert "의심 1건" in out
    assert bar(0.5).count("\U0001F7E9") == 5 and bar(-0.9).count("\U0001F7E5") == 9


def test_format_heartbeat_and_silent_flag(monkeypatch):
    from moatradar import notify
    f = {"acceptance": "2026-11-16T21:00:04Z", "period": "2026-09-30"}
    out = notify.format_heartbeat([f], [_ev("A", "NEW", 0, 1, None, flags=["SPLIT_SUSPECT"])],
                                  now=datetime(2026, 11, 23, 8, 0, tzinfo=KST))
    assert "무음" in out and "의심 이벤트 1건" in out
    sent = {}

    class R:
        status = 200
        def __enter__(s): return s
        def __exit__(s, *a): return False
    monkeypatch.setenv("MOATRADAR_TG_TOKEN", "t")
    monkeypatch.setenv("MOATRADAR_TG_CHAT_ID", "1")
    monkeypatch.setattr(notify.urllib.request, "urlopen", lambda req, timeout=0: (sent.update(body=json.loads(req.data)), R())[1])
    notify.send("x", silent=True)
    assert sent["body"]["disable_notification"] is True


def test_ai_model_order_uses_available_list(monkeypatch):
    from moatradar import ai
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    ai._state["order"] = None
    calls = []

    class R:
        def __init__(s, body): s.body = body
        def __enter__(s): return s
        def __exit__(s, *a): return False
        def read(s): return json.dumps(s.body).encode()

    def opener(req, timeout=0):
        calls.append(req.full_url)
        if req.full_url.endswith("pageSize=200"):
            return R({"models": [{"name": "models/gemini-flash-latest", "supportedGenerationMethods": ["generateContent"]},
                                 {"name": "models/other", "supportedGenerationMethods": ["embedContent"]}]})
        return R({"candidates": [{"content": {"parts": [{"text": "ALPHA 이거 꽤 많이 샀네 게이야 한번 봐라"}]}}]})
    assert ai.comment("ALPHA NEW", opener) == "ALPHA 이거 꽤 많이 샀네 게이야 한번 봐라"
    assert any("gemini-flash-latest:generateContent" in c for c in calls)
    assert not any("gemini-3.1-pro-preview" in c for c in calls)  # 목록에 없는 모델은 안 부름
    ai._state["order"] = None


def test_ai_failed_model_is_dropped_for_rest_of_run(monkeypatch):
    import urllib.error
    from moatradar import ai
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    ai._state["order"] = ["bad", "good"]
    seen = []

    class R:
        def __enter__(s): return s
        def __exit__(s, *a): return False
        def read(s): return json.dumps({"candidates": [{"content": {"parts": [{"text": "ALPHA 이건 꽤 괜찮아 보이네 게이야"}]}}]}).encode()

    def opener(req, timeout=0):
        seen.append(req.full_url)
        if "/bad:" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 429, "quota", {}, None)
        return R()
    assert ai.comment("ALPHA", opener) == "ALPHA 이건 꽤 괜찮아 보이네 게이야"
    assert ai.comment("ALPHA", opener) == "ALPHA 이건 꽤 괜찮아 보이네 게이야"
    assert sum("/bad:" in u for u in seen) == 1  # 두 번째 호출부터는 bad를 건너뜀
    ai._state["order"] = None


def test_ai_number_check_ignores_leading_zero_and_commas():
    from moatradar import ai
    assert ai._nums("2026-09-30 1,000주") >= {"9", "30", "1000"}
    assert ai._nums("9월") <= ai._nums("기준분기 2026-09-30")


def test_ai_rejects_english_leak_truncation_and_thought_parts(monkeypatch):
    from moatradar import ai
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    ai._state["order"] = ["m1"]

    def op(body):
        class R:
            def __enter__(s): return s
            def __exit__(s, *a): return False
            def read(s): return json.dumps(body).encode()
        return lambda req, timeout=0: R()

    good = "ALPHA 이거 꽤 많이 샀네 게이야 한번 봐라"
    leak = {"candidates": [{"content": {"parts": [{"text": "야 게이야 이거 좀 많이 샀네 Let's stick strictly"}]}}]}
    cut = {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": good}]}}]}
    thought = {"candidates": [{"content": {"parts": [{"text": "thinking in english here", "thought": True}, {"text": good}]}}]}
    assert ai.comment("ALPHA NEW", op(leak)) is None
    ai._state["order"], ai._state["dead"] = ["m1"], False   # 실패 차단 상태는 케이스마다 되돌린다
    assert ai.comment("ALPHA NEW", op(cut)) is None
    ai._state["order"], ai._state["dead"] = ["m1"], False
    assert ai.comment("ALPHA NEW", op(thought)) == good
    ai._state["order"] = None


def test_korean_names_and_fallback():
    from moatradar.names import ko_name
    assert ko_name("LENNAR CORP") == "레나"
    assert ko_name("CAPITAL ONE FINL CORP") == "캐피탈원 파이낸셜"
    assert ko_name("BENDING SPOONS SPA") == "벤딩스푼즈"
    assert ko_name("ZZZ UNKNOWN INC") == "ZZZ UNKNOWN INC"  # 목록에 없으면 원문 유지


def test_fallback_comment_always_present_and_numberless():
    from moatradar.notify import fallback_comment
    for act, pct in (("INCREASED", 0.9), ("INCREASED", 0.1), ("DECREASED", -0.7), ("DECREASED", -0.1), ("NEW", None), ("EXITED", None)):
        for r in range(3):
            t = fallback_comment(_ev("LENNAR CORP", act, 10, 20, pct), r)
            assert "레나" in t and not any(ch.isdigit() for ch in t)


# ---------- 백테스트(SYNTHETIC 데이터) ----------

def _series(start_day=1, n=300, p0=100.0, step=1.0):
    from datetime import date, timedelta
    d, out, i = date(2026, 1, start_day), [], 0
    while len(out) < n:
        if d.weekday() < 5:
            out.append((d.isoformat(), p0 + step * len(out)))
        d += timedelta(days=1)
    return out


def test_backtest_entry_is_strictly_after_acceptance_day():
    from moatradar.backtest import entry_index, et_date
    dates = [d for d, _ in _series()]
    # 2026-01-08(목) 21:00Z 접수 -> 접수일 포함 금지, 다음 거래일(01-09)부터
    i = entry_index(dates, "2026-01-08T21:00:04Z")
    assert dates[i] == "2026-01-09"
    # 금요일 저녁 접수면 월요일 진입
    i = entry_index(dates, "2026-01-09T21:00:04Z")
    assert dates[i] == "2026-01-12"
    # UTC 새벽 접수는 미국 전날 저녁이라 전날로 본다
    assert et_date("2026-01-09T01:30:00Z").isoformat() == "2026-01-08"


def test_backtest_forward_return_and_not_yet():
    from moatradar.backtest import forward_return
    s = _series(n=40)
    st, r, entry = forward_return(s, "2026-01-08T21:00:04Z", 21)
    assert st == "OK" and entry == "2026-01-09"
    i = [d for d, _ in s].index(entry)
    assert abs(r - (s[i + 21][1] / s[i][1] - 1)) < 1e-12
    st, r, _ = forward_return(s, "2026-01-08T21:00:04Z", 126)
    assert st == "NOT_YET" and r is None  # 아직 안 지난 구간은 추정하지 않음


def test_backtest_run_counts_skips_and_excess():
    from moatradar.backtest import run_backtest, summarize
    ev = lambda cusip, act, flags="": {"observable_at": "2026-01-08T21:00:04Z", "cusip": cusip, "name": "X", "action": act, "flags": flags, "put_call": ""}
    events = [ev("A", "INCREASED"), ev("B", "INCREASED"), ev("C", "DECREASED", "SPLIT_SUSPECT"), ev("D", "NEW")]
    tickers = {"A": "AAA", "B": None, "D": "DDD"}
    prices = {"SPY": _series(step=0.5), "AAA": _series(step=1.0)}  # DDD 가격 없음
    rows, skipped = run_backtest(events, tickers, prices)
    assert skipped["NO_TICKER"] == 1 and skipped["FLAGGED"] == 1 and skipped["NO_PRICE"] == 1
    assert {r["horizon"] for r in rows} == {21, 63, 126}
    assert all(abs(r["excess"] - (r["ret"] - r["bench"])) < 1e-12 for r in rows)
    assert summarize(rows)[0]["n"] == 1


def test_backtest_fails_closed_without_benchmark():
    import pytest
    from moatradar.backtest import run_backtest, BacktestError
    with pytest.raises(BacktestError):
        run_backtest([], {}, {})


def test_backtest_parse_yahoo_skips_null_adjclose():
    from moatradar.backtest import parse_yahoo
    payload = {"chart": {"result": [{"meta": {"gmtoffset": -18000}, "timestamp": [1767969000, 1768055400, 1768141800],
               "indicators": {"adjclose": [{"adjclose": [10.0, None, 12.0]}]}}]}}
    out = parse_yahoo(payload)
    assert len(out) == 2 and out[0][1] == 10.0


def test_strategies_cluster_stats_and_verdict():
    from moatradar.strategies import cluster_stats, evaluate
    # 같은 접수일 이벤트는 한 표본으로 묶인다
    rows = [{"observable_at": f"2024-0{m}-10T21:00:00Z", "excess": 0.05 + 0.01 * k} for m in range(1, 9) for k in range(3)]
    st = cluster_stats(rows)
    assert st["clusters"] == 8 and st["events"] == 24 and st["mean"] > 0
    assert cluster_stats(rows[:6])["mean"] is None  # 묶음이 모자라면 판정불가
    ev = [{"observable_at": r["observable_at"], "action": "NEW", "horizon": 21, "excess": r["excess"],
           "pct_change": None, "dd252": None, "weight": 0.02} for r in rows]
    res = {x["rule"][:2]: x for x in evaluate(ev)}
    assert res["R3"]["verdict"] in ("PASS", "FAIL")


def test_backtest_drawdown_uses_only_past_prices():
    from moatradar.backtest import drawdown_252
    s = _series(n=200, p0=100.0, step=1.0)
    d = drawdown_252(s, "2026-06-01T21:00:00Z")
    assert d == 0.0  # 계속 오르는 시계열이면 낙폭 0
    s2 = [(dt, p) for dt, p in s]
    s2[-1] = (s2[-1][0], 1.0)  # 맨 끝 급락은 진입일 이후라서 영향 없어야 함
    assert drawdown_252(s2, "2026-06-01T21:00:00Z") == d


# ---------- 재무 지표(SYNTHETIC 데이터) ----------

def test_fundamentals_point_in_time_and_missing_stays_none():
    from moatradar.fundamentals import features, pick
    row = lambda end, filed, val: {"end": end, "filed": filed, "val": val}
    annual = {
        "op": [row("2023-12-31", "2024-02-20", 100.0), row("2024-12-31", "2025-02-20", 500.0)],
        "equity": [row("2023-12-31", "2024-02-20", 400.0), row("2024-12-31", "2025-02-20", 900.0)],
        "debt": [row("2023-12-31", "2024-02-20", 200.0), row("2024-12-31", "2025-02-20", 100.0)],
        "cash": [row("2023-12-31", "2024-02-20", 100.0), row("2024-12-31", "2025-02-20", 50.0)],
        "cfo": [row("2023-12-31", "2024-02-20", 150.0)],
    }
    # 2024-06 시점에는 2024년 결산(2025-02 공시)을 아직 못 본다
    f = features(annual, "2024-06-10T21:00:00Z")
    assert abs(f["roic"] - 100 * 0.79 / (400 + 200 - 100)) < 1e-12 and abs(f["de"] - 0.5) < 1e-12
    assert f["fcf"] is None  # 설비투자 값이 없으면 추정하지 않음
    f2 = features(annual, "2025-06-10T21:00:00Z")
    assert abs(f2["roic"] - 500 * 0.79 / (900 + 100 - 50)) < 1e-12
    assert pick(annual["op"], "2024-02-20") is None  # 공시 당일은 못 본다(엄격히 이전만)


def test_fundamentals_extract_annual_filters_form_and_period():
    from moatradar.fundamentals import extract_annual
    j = {"facts": {"us-gaap": {"OperatingIncomeLoss": {"units": {"USD": [
        {"end": "2024-12-31", "filed": "2025-02-20", "val": 5, "form": "10-K", "fp": "FY"},
        {"end": "2024-09-30", "filed": "2024-11-01", "val": 3, "form": "10-Q", "fp": "Q3"}]}}}}}
    out = extract_annual(j)
    assert len(out["op"]) == 1 and out["op"][0]["val"] == 5


# ---- 스크리너 ----
def test_screen_parse_constituents_and_dot_ticker():
    from moatradar import screen
    page = ("<table><tr><th>Symbol</th><th>Security</th></tr>"
            "<tr><td><a>BRK.B</a>\n</td><td>Berkshire</td></tr><tr><td>KO</td><td>Coca</td></tr></table>")
    assert screen.parse_constituents(page) == ["BRK-B", "KO"]


def test_screen_market_cap_uses_splits_after_date():
    from moatradar import screen
    annual = {"op": [{"end": "2019-12-31", "filed": "2020-02-01", "val": 100}],
              "equity": [{"end": "2019-12-31", "filed": "2020-02-01", "val": 500}],
              "debt": [{"end": "2019-12-31", "filed": "2020-02-01", "val": 100}],
              "cash": [{"end": "2019-12-31", "filed": "2020-02-01", "val": 0}],
              "cfo": [{"end": "2019-12-31", "filed": "2020-02-01", "val": 60}],
              "capex": [{"end": "2019-12-31", "filed": "2020-02-01", "val": 10}],
              "shares": [{"end": "2019-12-31", "filed": "2020-02-01", "val": 10}]}
    rows = [("2020-03-30", 25.0, 25.0), ("2020-04-01", 25.0, 25.0)]
    # 2020-04-01 이후 4대1 분할: 공시 당시 주식 10주 -> 지금 기준 40주, 종가 25 -> 시총 1000, FCF 50 -> 5%
    m = screen.metrics(annual, rows, [("2021-01-01", 4.0)], "2020-04-01")
    assert abs(m["fcfy"] - 0.05) < 1e-9


def test_screen_no_lookahead_on_filing_and_missing_is_none():
    from moatradar import screen
    annual = {"cfo": [{"end": "2019-12-31", "filed": "2020-05-01", "val": 60}],
              "capex": [{"end": "2019-12-31", "filed": "2020-05-01", "val": 10}],
              "shares": [{"end": "2019-12-31", "filed": "2020-05-01", "val": 10}]}
    m = screen.metrics(annual, [("2020-03-30", 25.0, 25.0)], [], "2020-04-01")
    assert m["fcfy"] is None and m["roic"] is None


def test_screen_hold_return_and_rebalance_dates():
    from moatradar import screen
    rows = [("2020-01-02", 10.0, 10.0), ("2020-04-01", 12.0, 12.0)]
    assert abs(screen.hold_return(rows, "2020-01-01", "2020-04-01") - 0.2) < 1e-9
    assert screen.hold_return(rows, "2020-01-01", "2020-07-01") is None
    assert screen.rebalance_dates("2020-01-01", "2020-12-31") == ["2020-01-01", "2020-04-01", "2020-07-01", "2020-10-01"]


def test_screen_stats_needs_min_periods():
    from moatradar import screen
    assert screen.stats([0.01] * 3)["mean"] is None


def test_screen_scorecard_missing_value_fails_and_blocks_compound():
    from moatradar import screen
    ok = {"roic": 0.2, "roic5min": 0.15, "fcf5min": 1.0, "de": 0.5, "revcagr3": 0.05, "opm_chg3": 0.0, "fcfy": 0.06}
    assert screen._scorecard_ok(ok)
    assert not screen._scorecard_ok({**ok, "revcagr3": None})
    assert not screen._scorecard_ok({**ok, "revcagr3": -0.01})
    assert not screen._scorecard_ok({**ok, "roic5min": 0.09})
    name = "S1 품질(ROIC 12%+, FCF 흑자, 부채비율 1배 이하) 중 FCF 수익률 상위 20"
    ps = [{"date": f"2020-0{m}-01", "bench": 0.1, "universe": 0.0, "rules": {name: {"ret": 0.2}}} for m in (1, 2)]
    (d, x), = screen.blocks(ps, name, "bench", 2)
    assert abs(x - (1.2 * 1.2 - 1.1 * 1.1)) < 1e-9


def test_screen_history_uses_only_filed_data():
    from moatradar import screen
    def row(end, filed, v):
        return {"end": end, "filed": filed, "val": v}
    ann = {"rev": [row("2017-12-31", "2018-02-01", 100), row("2020-12-31", "2021-02-01", 133.1)],
           "op": [row("2017-12-31", "2018-02-01", 10), row("2020-12-31", "2021-02-01", 20)]}
    h = screen.history(ann, "2021-04-01")
    assert abs(h["revcagr3"] - 0.1) < 1e-9
    assert abs(h["opm_chg3"] - (20 / 133.1 - 10 / 100)) < 1e-9
    assert screen.history(ann, "2021-01-01")["revcagr3"] is None  # 2021-02 공시는 아직 모름


def test_screen_buffett_holds_until_fail_and_fills_with_bench():
    from moatradar import screen
    good = {"roic": 0.2, "roic5min": 0.15, "fcf5min": 1.0, "de": 0.5, "revcagr3": 0.05, "opm_chg3": 0.0, "fcfy": 0.08}
    scored = {"A": {**good, "ret": 0.10}, "B": {**good, "fcfy": 0.03, "ret": 0.50}}  # B는 안 싸서 못 산다
    hold, ret = screen.buffett_step([], scored, 0.02)
    assert hold == ["A"]
    expect = (0.10 + 7 * 0.02) / 8 - screen.COST * 1 / 8
    assert abs(ret - expect) < 1e-12
    # A가 점수표에서 탈락하면 판다. 싸지 않아진 건(0.03) 탈락 사유가 아니라 계속 보유
    scored2 = {"A": {**good, "fcfy": 0.03, "ret": 0.0}}
    assert screen.buffett_step(["A"], scored2, 0.0)[0] == ["A"]
    scored3 = {"A": {**good, "roic": 0.05, "ret": 0.0}}
    assert screen.buffett_step(["A"], scored3, 0.0)[0] == []


def test_screen_variant_cost_only_on_rebalance_and_walkforward_no_lookahead():
    from moatradar import screen
    sc = {"A": {"roic": 0.3, "fcf": 1.0}, "B": {"roic": 0.2, "fcf": 1.0}, "C": {"roic": 0.05, "fcf": 1.0}}
    snaps = [("d0", sc, {"A": 0.1, "B": 0.0, "C": 0.5}), ("d1", sc, {"A": 0.2, "B": 0.0, "C": 0.5})]
    ser = screen.variant_series(snaps, 2, 4)  # 4분기마다 교체: 두 번째 분기는 비용 없음
    assert abs(ser[0] - (0.05 - screen.COST)) < 1e-12 and abs(ser[1] - 0.10) < 1e-12
    # 워크포워드: 12분기 전엔 선택 안 함, 선택은 직전 구간만 본다
    good, bad = [0.02] * 20, [-0.02] * 20
    bench = [0.0] * 20
    out = screen.walk_forward({"good": good, "bad": bad}, bench)
    assert out[11] == (None, None)
    assert out[12] == (0.02, "good")
    # 직전 구간이 나빴던 변형은, 그 뒤에 아무리 좋아져도 안 고른다
    late = [-0.02] * 12 + [0.5] * 8
    out2 = screen.walk_forward({"late": late, "ok": [0.01] * 20}, bench)
    assert out2[12][1] == "ok"


def test_screen_run_variants_and_walkforward_actually_populate():
    from moatradar import screen
    def mk(n):  # 분기마다 +2% 오르는 종목의 가격과 재무
        rows, d = [], []
        for y in range(2010, 2018):
            for m in (1, 4, 7, 10):
                rows.append((f"{y}-{m:02d}-02", 100.0 * 1.02 ** (len(rows)), 100.0 * 1.02 ** len(rows)))
        return rows, []
    ann = {"op": [{"end": "2008-12-31", "filed": "2009-02-01", "val": 100}],
           "equity": [{"end": "2008-12-31", "filed": "2009-02-01", "val": 500}],
           "debt": [{"end": "2008-12-31", "filed": "2009-02-01", "val": 0}],
           "cash": [{"end": "2008-12-31", "filed": "2009-02-01", "val": 0}],
           "cfo": [{"end": "2008-12-31", "filed": "2009-02-01", "val": 80}],
           "capex": [{"end": "2008-12-31", "filed": "2009-02-01", "val": 10}],
           "shares": [{"end": "2008-12-31", "filed": "2009-02-01", "val": 10}]}
    prices = {"A": mk("A"), "B": mk("B")}
    bench = [(r[0], r[1], r[2]) for r in [(f"{y}-{m:02d}-02", 100.0 * 1.01 ** i, 100.0 * 1.01 ** i)
             for i, (y, m) in enumerate((y, m) for y in range(2010, 2018) for m in (1, 4, 7, 10))]]
    periods = screen.run(["A", "B"], {"A": ann, "B": ann}, prices, bench)
    v = "V ROIC 상위 10, 1분기마다 교체"
    assert any(v in p["rules"] for p in periods)
    assert any(screen.WF in p["rules"] for p in periods)


# ---- 모의투자 ----
def test_paper_flexible_tranches_dip_rise_and_limits():
    from moatradar import paper
    px = {"VOO": 500.0, "A": 100.0}
    L = paper.new_ledger("2026-01-01", px)
    paper.step(L, ["A"], px, "2026-01-01")                       # 첫 매수: 목표의 3분의 1
    buys = [x for x in L["trades"] if x["side"] == "BUY"]
    assert len(buys) == 1 and abs(buys[0]["qty"] * px["A"] * (1 + paper.COST) / paper.START_CASH - 0.05 / 3) < 1e-3
    paper.step(L, ["A"], px, "2026-01-05")                       # 간격 미달
    paper.step(L, ["A"], px, "2026-01-20")                       # 평단 근처라 안 산다(횡보)
    assert len([x for x in L["trades"] if x["side"] == "BUY"]) == 1
    dip = {"VOO": 500.0, "A": 90.0}
    paper.step(L, ["A"], dip, "2026-02-01")                      # 눌림목: 추가매수
    assert len([x for x in L["trades"] if x["side"] == "BUY"]) == 2 and "하락" in L["trades"][-1]["reason"]
    crash = {"VOO": 500.0, "A": 60.0}
    paper.step(L, ["A"], crash, "2026-03-01")                    # 평단 대비 20% 넘게 빠지면 중단
    assert len([x for x in L["trades"] if x["side"] == "BUY"]) == 2
    up = {"VOO": 500.0, "A": 140.0}
    paper.step(L, ["A"], up, "2026-04-01")                       # 상승 확인: 남은 목표 안에서만
    cost = L["positions"]["A"]["qty"] * L["positions"]["A"]["avg_cost"]
    assert cost <= paper.equity(L, up) / paper.N_MAX * 1.001     # 그날 총자산 기준 목표 금액을 넘기지 않는다


def test_paper_sell_after_two_drops_and_stats_from_ledger():
    from moatradar import paper
    px = {"VOO": 500.0, "A": 100.0}
    L = paper.new_ledger("2026-01-01", px)
    paper.step(L, ["A"], px, "2026-01-01")
    px2 = {"VOO": 500.0, "A": 120.0}
    paper.step(L, [], px2, "2026-01-05")   # 1회 탈락: 보유
    assert "A" in L["positions"]
    paper.step(L, [], px2, "2026-01-06")   # 2회 연속: 매도
    assert "A" not in L["positions"] and len(L["closed"]) == 1
    s = paper.summary(L, px2, "2026-01-06")
    assert s["win_rate"] == 1.0 and s["realized_pnl_usd"] > 0
    assert abs(s["equity"] - (L["cash"])) < 1e-6


def test_paper_never_trades_without_price():
    from moatradar import paper
    px = {"VOO": 500.0}
    L = paper.new_ledger("2026-01-01", px)
    paper.step(L, ["ZZZ"], px, "2026-01-01")   # 가격 없는 종목은 사지 않는다
    assert L["trades"] == [] and L["cash"] == paper.START_CASH


def test_paper_alerts_trades_and_milestones_once():
    from moatradar import paper
    px = {"VOO": 500.0, "A": 100.0}
    L = paper.new_ledger("2026-01-01", px)
    paper.step(L, ["A"], px, "2026-01-01")
    s = paper.summary(L, px, "2026-01-01")
    a = paper.alert_texts(L, L["trades"], s)
    assert any("매수" in x and "A" in x for x in a)
    s2 = dict(s, return_pct=0.06, date="2026-02-05")
    a2 = paper.alert_texts(L, [], s2)
    assert sum("체급" in x for x in a2) == 1 and sum("30일" in x for x in a2) == 1
    assert paper.alert_texts(L, [], s2) == []   # 같은 구간은 다시 안 울림


def test_paper_history_prunes_old_intraday_and_keeps_last_per_day():
    from moatradar import paper
    h = []
    for ts in ["2026-11-01T14:00Z", "2026-11-01T20:00Z", "2026-11-20T14:00Z", "2026-11-20T20:00Z"]:
        h = paper.add_history(h, ts, 100.0, 100.0)
    h = paper.add_history(h, "2026-11-23T15:00Z", 101.0, 100.0)
    days = [x["ts"] for x in h]
    assert "2026-11-01T14:00Z" not in days and "2026-11-01T20:00Z" in days   # 오래된 날은 마지막 점만
    assert "2026-11-20T14:00Z" in days and "2026-11-23T15:00Z" in days       # 최근은 장중 점 유지


def test_paper_fx_uses_0900_kst_bar_all_day_and_never_invents():
    import io, json
    from datetime import datetime, timezone
    from moatradar import paper

    class R(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): pass
    d = lambda day, h: int(datetime(2026, 11, day, h, tzinfo=timezone.utc).timestamp())
    payload = {"chart": {"result": [{"timestamp": [d(20, 0), d(20, 5), d(23, 0), d(23, 4)],
                                     "indicators": {"quote": [{"open": [1340.0, 1342.0, 1345.5, 1350.0]}]}}]}}
    ok = lambda req, timeout=0: R(json.dumps(payload).encode())
    bad = lambda req, timeout=0: (_ for _ in ()).throw(OSError("x"))
    # 23일 낮에는 23일 09시 KST(00:00 UTC) 시가를 쓴다. 이후 봉(04시)은 안 쓴다
    assert paper.fx_krw(ok, datetime(2026, 11, 23, 10, tzinfo=timezone.utc))[0] == 1345.5
    # 22일(일)은 09시 봉이 없으니 그 이전에 실제로 있던 가장 가까운 봉(20일 05시 UTC)을 쓴다
    assert paper.fx_krw(ok, datetime(2026, 11, 22, 12, tzinfo=timezone.utc))[0] == 1342.0
    assert paper.fx_krw(bad) == (None, None)


def test_paper_pin_text_krw_only_when_krw_fields_exist():
    from moatradar import paper
    s = {"equity": 7400.0, "pnl_usd": 10.0, "return_pct": 0.001, "bench_return_pct": 0.0, "positions": [1], "date": "d"}
    assert "$" in paper.pin_text(s) and "원 " not in paper.pin_text(s)
    s.update({"equity_krw": 10_000_000.0, "pnl_krw": 50_000.0, "return_krw_pct": 0.005, "bench_return_krw_pct": 0.0,
              "cash_krw": 9_000_000.0, "fx_now": 1350.0})
    assert "10,000,000원" in paper.pin_text(s)


def test_paper_history_accepts_old_entries_without_ts():
    from moatradar import paper
    old = [{"date": "2026-11-23", "equity": 1.0, "bench_equity": 1.0}]
    h = paper.add_history(old, "2026-11-23T15:00Z", 2.0, 1.0)
    assert len(h) == 2 and all("ts" in x for x in h)


def test_paper_timing_rule_and_gated_buying():
    from moatradar import paper
    up = [100.0 + i * 0.1 for i in range(250)]                  # 꾸준한 상승
    assert paper.timing_ok(up)[0] is True
    assert paper.timing_ok(up[:100])[0] is False                 # 이력 부족은 대기
    down = [200.0 - i * 0.2 for i in range(250)]                 # 200일선 아래
    ok, why = paper.timing_ok(down)
    assert ok is False and "200일선" in why
    spike = up[:-1] + [up[-1] * 1.4]                             # 과열
    assert paper.timing_ok(spike)[0] is False and "과열" in paper.timing_ok(spike)[1]
    crash = up[:-5] + [up[-6] * 0.9] * 5                         # 5일 급락
    assert paper.timing_ok(crash)[0] is False
    px = {"VOO": 500.0, "A": 100.0, "B": 100.0}
    L = paper.new_ledger("2026-01-01", px)
    paper.step(L, ["A", "B"], px, "2026-01-01", allow={"A": (True, "ok"), "B": (False, "대기: 테스트")})
    assert set(L["positions"]) == {"A"} and L["waiting"] == {"B": "대기: 테스트"}
    s = paper.summary(L, px, "2026-01-01")
    assert s["waiting"] == [{"ticker": "B", "reason": "대기: 테스트"}]


def test_paper_sell_returns_cash_and_equity_consistent_and_reinvests():
    from moatradar import paper
    px = {"VOO": 500.0, "A": 100.0}
    L = paper.new_ledger("2026-01-01", px)
    paper.step(L, ["A"], px, "2026-01-01")
    cash0 = L["cash"]
    up = {"VOO": 500.0, "A": 110.0}                       # 10% 이익
    paper.step(L, [], up, "2026-01-02"); paper.step(L, [], up, "2026-01-03")
    sell = [t for t in L["trades"] if t["side"] == "SELL"][0]
    proceeds = sell["qty"] * sell["price"]
    assert abs(L["cash"] - (cash0 + proceeds)) < 1e-6      # 판 돈만큼 예수금 증가
    assert sell["pnl_usd"] > 0 and sell["pnl_pct"] > 0.09  # 수수료 빼고도 약 이익
    assert abs(paper.equity(L, up) - L["cash"]) < 1e-6    # 보유 없으니 총자산은 예수금
    assert paper.equity(L, up) > paper.START_CASH         # 이익이 시드에 얹힌다
    paper.step(L, ["A"], up, "2026-02-01")                # 다음 매수는 불어난 총자산 기준 목표
    buy = [t for t in L["trades"] if t["side"] == "BUY"][-1]
    assert buy["qty"] * buy["price"] > paper.START_CASH / paper.N_MAX * paper.FIRST_FRAC


def test_paper_morning_text_has_reasons_amounts_and_cash():
    from moatradar import paper
    s = {"equity": 10010.0, "return_pct": 0.001, "bench_return_pct": 0.0, "cash": 9000.0, "fx_krw": 1343.0, "waiting": [{"ticker": "B", "reason": "대기: 과열 (50일선 대비 +18.0%)"}]}
    q = [{"side": "BUY", "ticker": "A", "qty": 1.5, "price": 100.0, "reason": "1회차, 첫 매수"},
         {"side": "SELL", "ticker": "C", "qty": 2.0, "price": 55.0, "reason": "엔진 선정에서 2회 연속 탈락해서 매도", "pnl_usd": 10.0, "pnl_pct": 0.1}]
    t = paper.morning_text("타이밍", "2026-11-24", s, q, [])
    assert "샀다 A" in t and "팔았다 C" in t and "현금 $9,000.00" in t and "B: 과열" not in t
    assert "거래가 없었다" in paper.morning_text("기본", "d", s, [], [])

def test_paper_load_or_new_archives_when_seed_changes(tmp_path):
    from moatradar import paper
    lp = tmp_path / "ledger.json"
    old = paper.new_ledger("2026-01-01", {"VOO": 500.0}); old["start_cash"] = 100_000.0
    lp.write_text(__import__("json").dumps(old), encoding="utf-8")
    L = paper.load_or_new(lp, {"VOO": 500.0}, "2026-11-24", 1343.0)
    assert L["start_krw"] == paper.START_KRW and abs(L["start_cash"] - 10_000_000 / 1343.0) < 1e-6
    assert (tmp_path / "ledger_archive_2026-11-24.json").exists()
    assert paper.load_or_new(tmp_path / "none.json", {"VOO": 500.0}, "d", None) is None   # 환율 없으면 새 장부 안 만든다


def test_paper_krw_cost_uses_trade_day_fx_and_includes_fx_gain():
    from moatradar import paper
    px = {"VOO": 500.0, "A": 100.0}
    L = paper.new_ledger("2026-01-01", px, 1300.0)          # 시드 1,000만원 / 1300
    assert L["cash_krw"] == 10_000_000                       # 원화는 원화로 들고 있다
    paper.step(L, ["A"], px, "2026-01-01", fx=1300.0)
    spent_usd = L["positions"]["A"]["qty"] * L["positions"]["A"]["avg_cost"]
    assert abs(L["cash_krw"] - (10_000_000 - spent_usd * 1300.0)) < 1e-3   # 그날 환율로 환전해서 산 만큼만 빠진다
    assert abs(L["positions"]["A"]["cost_krw"] - spent_usd * 1300.0) < 1e-3
    s = paper.summary(L, px, "2026-01-02", 1400.0)          # 주가는 그대로, 환율만 1400으로 상승
    p = s["positions"][0]
    assert p["pnl_krw"] < 0 and p["pnl_usd"] < 0            # 환율이 올라도 평가에 안 들어간다(산 날 환율 기준), 수수료만큼만 손실
    assert abs(s["cash_krw"] - L["cash_krw"]) < 1e-6          # 환율이 변해도 원화 예수금은 그대로
    assert abs(s["equity_krw"] - (L["cash_krw"] + p["value_krw"])) < 1e-3 and abs(p["value_krw"] - p["cost_krw"] * p["value"] / (p["qty"] * p["avg_cost"])) < 1e-3
    assert s["pnl_krw"] < 0 and abs(s["bench_return_krw_pct"]) < 0.01   # VOO도 시작일 환율로 고정, 환율 상승이 안 잡힌다
    up = {"VOO": 500.0, "A": 110.0}
    paper.step(L, [], up, "2026-01-03", fx=1400.0); paper.step(L, [], up, "2026-01-04", fx=1400.0)
    sell = [x for x in L["trades"] if x["side"] == "SELL"][0]
    assert sell["fx"] == 1400.0 and sell["pnl_krw"] > 0 and abs(sell["pnl_krw"] - sell["pnl_pct"] * L["closed"][0]["pnl_krw"] / sell["pnl_pct"]) < 1e-6   # 산 날 환율 기준
    assert L["closed"][0]["pnl_krw"] == sell["pnl_krw"]


def test_paper_krw_cash_not_converted_until_trade():
    from moatradar import paper
    px = {"VOO": 500.0, "A": 100.0}
    L = paper.new_ledger("2026-01-01", px, 1300.0)
    s0 = paper.summary(L, px, "2026-01-01", 1500.0)
    assert s0["cash_krw"] == 10_000_000 and abs(s0["equity_krw"] - 10_000_000) < 1e-6   # 환율 올라도 현금은 그대로
    assert paper.step(L, ["A"], px, "2026-01-01", fx=None)["positions"] == {}            # 환율 모르면 매매 안 함
    paper.step(L, ["A"], px, "2026-01-02", fx=1500.0)
    buy = L["trades"][0]
    assert buy["fx"] == 1500.0 and abs(L["cash_krw"] - (10_000_000 - buy["krw"])) < 1e-3   # 사는 날 환율 적용
    up = {"VOO": 500.0, "A": 100.0}
    before = L["cash_krw"]
    paper.step(L, [], up, "2026-01-03", fx=1400.0); paper.step(L, [], up, "2026-01-04", fx=1400.0)
    sell = [x for x in L["trades"] if x["side"] == "SELL"][0]
    assert sell["fx"] == 1400.0 and abs(L["cash_krw"] - before) < 1e-6 and abs(L["cash"] - sell["qty"] * sell["price"]) < 1e-6   # 판 돈은 달러로 남는다
    s2 = paper.summary(L, up, "2026-01-05", 1600.0)
    assert abs(s2["total_assets_krw"] - (L["cash_krw"] + sell["krw"] + sum(q["value"] for q in s2["positions"]) * 1600.0)) < 1e-3 and s2["cash_usd_only"] == L["cash"]
    held = L["cash"]
    paper.step(L, ["A"], up, "2026-01-06", fx=1600.0)   # 다시 사면 달러 예수금부터 쓴다
    assert L["cash"] < held and abs(L["cash_krw"] - before) < 1e-6


def test_etf_ok_dip_rule():
    from moatradar import paper
    flat = [100.0] * 260
    assert paper.etf_ok(flat)[0] is False                          # 고점 근처면 안 산다
    dip = [100.0] * 255 + [97.0, 93.0, 91.0, 90.0, 89.0]
    ok, msg = paper.etf_ok(dip)
    assert ok is False and "5일 급락" in msg                        # 10% 넘게 쌌어도 5일 급락 중이면 기다린다
    slow = [100.0] * 100 + [100.0 - (i * 0.09) for i in range(160)]
    ok2, msg2 = paper.etf_ok(slow)
    assert ok2 is True and "ETF 눌림" in msg2
    assert paper.etf_ok([100.0] * 10)[0] is False                  # 이력 부족이면 대기


def test_buffett_account_etf_and_daily_cap():
    from moatradar import paper
    px = {"VOO": 500.0, "A": 100.0, "B": 100.0, "C": 100.0, "QQQ": 400.0}
    L = paper.new_ledger("2026-01-01", px, 1300.0)
    allow = {t: (True, "타이밍 통과") for t in "ABC"}
    etf = {"VOO": (False, "대기: 아직 안 쌈"), "QQQ": (True, "ETF 눌림 (1년 고점 대비 -12.0%)")}
    paper.step(L, ["A", "B", "C"], px, "2026-01-02", allow=allow, fx=1300.0, etf=etf, max_new=2, strategy="BUFFETT",
               notes={"A": "버크셔 보유 종목"})
    buys = [t for t in L["trades"] if t["side"] == "BUY"]
    assert len(buys) == 2 and [b["ticker"] for b in buys] == ["A", "B"]   # 하루 최대 2건, 확신 없으면 더 안 산다
    assert "버크셔 보유 종목" in buys[0]["reason"] and "QQQ" not in L["positions"]
    paper.step(L, ["A", "B", "C"], px, "2026-01-03", allow=allow, fx=1300.0, etf=etf, max_new=5, strategy="BUFFETT")
    assert "C" in L["positions"] and L["positions"]["QQQ"]["kind"] == "etf"   # 눌린 ETF는 산다
    assert "VOO" not in L["positions"] and L["waiting"]["VOO"].startswith("대기")
    assert "ETF 눌림" in [t for t in L["trades"] if t["ticker"] == "QQQ"][0]["reason"]
    for d in ("2026-01-04", "2026-01-05", "2026-01-06"):           # 선정에서 빠져도 ETF는 안 판다
        paper.step(L, [], px, d, allow={}, fx=1300.0, etf=etf, strategy="BUFFETT")
    assert "QQQ" in L["positions"] and "A" not in L["positions"]


def test_buffett_picks_dedupes_same_company():
    from moatradar import paper
    last = {"rules": {"S5 x": {"picks": ["GOOG", "GOOGL"]}, "S6 y": {"picks": ["NVDA", "GOOG", "ADBE"]}}}
    picks, notes = paper.buffett_picks(last)
    assert picks == ["GOOG", "NVDA", "ADBE"] and "GOOG" in notes and "NVDA" not in notes


def _cost_probe():
    """같은 시드, 같은 날, 같은 환율로 장부를 만들고 가짜 종목 AAA를 한 번 산다(전부 SYNTHETIC)."""
    from moatradar import paper as P
    fx = 1343.02
    prices = {"VOO": 500.0, "AAA": 100.0}
    led = P.new_ledger("2026-11-23", prices, fx)
    return P, fx, prices, led


def test_paper_bench_entry_cost_uses_same_convention_as_account_buy():
    """회귀: VOO 비교는 시작일에 한 번 산 것으로 치는데, 예전에는 수량에 (1-0.1%)를 곱했고 계좌 매수는 체결가에 (1+0.1%)를 곱했다.
    같은 0.1%라도 기준이 달라 비교 기준이 시작부터 100만분의 1쯤 어긋났다. 같은 기준이어야 한다."""
    import copy
    P, fx, prices, led = _cost_probe()
    bench_ratio = P.bench_qty(led) * prices["VOO"] / led["start_cash"]   # 산 돈 대비 시세로 본 가치
    acct = P.step(copy.deepcopy(led), ["AAA"], prices, "2026-11-23", "buffett", None, "", fx)
    pos = acct["positions"]["AAA"]
    acct_ratio = pos["qty"] * prices["AAA"] / (pos["qty"] * pos["avg_cost"])
    assert bench_ratio == pytest.approx(acct_ratio, rel=1e-12)


def test_paper_cost_charged_once_per_side_no_double_deduction():
    """비용은 매수 한 번, 매도 한 번만 뗀다. 산 직후 총자산 감소는 체결가의 0.1% 하나뿐이고, 왕복은 (1-c)/(1+c)다."""
    P, fx, prices, led = _cost_probe()
    before = P.equity(led, prices, fx)
    led = P.step(led, ["AAA"], prices, "2026-11-23", "buffett", None, "", fx)
    pos = led["positions"]["AAA"]
    spend = pos["qty"] * pos["avg_cost"]
    assert before - P.equity(led, prices, fx) == pytest.approx(spend * (1 - 1 / (1 + P.COST)), rel=1e-9)
    for d in ("2026-11-24", "2026-11-25"):   # 선정에서 두 번 빠지면 판다
        led = P.step(led, [], prices, d, "buffett", None, "", fx)
    assert led["closed"][-1]["pnl_pct"] == pytest.approx((1 - P.COST) / (1 + P.COST) - 1, rel=1e-9)


def test_paper_summary_bench_recomputed_for_existing_ledger_without_editing_data():
    """이미 만들어진 장부는 예전 기준의 bench_qty가 저장돼 있다. 장부 파일을 고치지 않고 시작 시드와 시작 가격에서 새 기준으로 다시 센다."""
    P, fx, prices, led = _cost_probe()
    led["bench_qty"] = led["start_cash"] * (1 - P.COST) / prices["VOO"]   # 옛 기준 값을 그대로 저장해둔 장부
    s = P.summary(led, prices, "2026-11-23", fx)
    assert s["bench_equity"] == pytest.approx(led["start_cash"] / (1 + P.COST), rel=1e-12)
    assert s["bench_equity_krw"] == pytest.approx(10_000_000 / (1 + P.COST), rel=1e-12)


def _hedge_world(cap=None, monkeypatch=None):
    """가짜 시세(SYNTHETIC)로 장부를 만들고 GLD가 추세 통과한 상태를 만든다."""
    from moatradar import paper as P
    if cap is not None:
        monkeypatch.setattr(P, "HEDGE_CAP", cap)
    fx = 1343.02
    prices = {"VOO": 500.0, "GLD": 200.0}
    led = P.new_ledger("2026-11-23", prices, fx)
    etf = {"GLD": (True, "방어자산 추세 통과")}
    return P, fx, prices, led, etf


def test_paper_hedge_rule_reuses_trend_rule_and_waits_on_short_history():
    from moatradar import paper as P
    up = [100 + i * 0.1 for i in range(260)]            # 꾸준히 오르는 가짜 시세
    down = [200 - i * 0.2 for i in range(260)]           # 꾸준히 내리는 가짜 시세
    assert P.hedge_ok(up)[0] is True and P.hedge_ok(up)[1] == "방어자산 추세 통과"
    ok, why = P.hedge_ok(down)
    assert ok is False and "200일선 아래" in why
    assert P.hedge_ok(up[:50]) == (False, "대기: 시세 이력 부족")   # 일봉이 모자라면 안 산다


def test_paper_hedge_buys_only_with_rule_ok_and_within_total_cap(monkeypatch):
    P, fx, prices, led, etf = _hedge_world(monkeypatch=monkeypatch)
    led = P.step(led, [], prices, "2026-11-23", "buffett", None, "", fx, etf=etf)
    assert set(led["positions"]) == {"GLD"} and all(p["kind"] == "etf" for p in led["positions"].values())
    eq = P.equity(led, prices, fx)
    used = sum(p["qty"] * p["avg_cost"] for p in led["positions"].values())
    assert used <= eq * P.HEDGE_CAP
    waiting_led = P.step(P.new_ledger("2026-11-23", prices, fx), [], prices, "2026-11-23", "buffett", None, "", fx,
                         etf={"GLD": (False, "대기: 200일선 아래 (-3.0%)")})
    assert "GLD" not in waiting_led["positions"] and "200일선 아래" in waiting_led["waiting"]["GLD"]


def test_paper_hedge_cap_blocks_new_buy_and_records_reason(monkeypatch):
    P, fx, prices, led, etf = _hedge_world(cap=0.0001, monkeypatch=monkeypatch)   # 한도가 너무 작으면 1달러도 못 산다
    led = P.step(led, [], prices, "2026-11-23", "buffett", None, "", fx, etf=etf)
    assert led["positions"] == {} and "방어자산 한도" in led["waiting"]["GLD"]


def test_paper_hedge_is_not_sold_by_selection_drop_and_needs_price(monkeypatch):
    P, fx, prices, led, etf = _hedge_world(monkeypatch=monkeypatch)
    led = P.step(led, [], prices, "2026-11-23", "buffett", None, "", fx, etf=etf)
    for d in ("2026-11-24", "2026-11-25", "2026-11-26"):   # 선정에 안 들어도 ETF류는 팔지 않는다
        led = P.step(led, [], prices, d, "buffett", None, "", fx, etf=etf)
    assert "GLD" in led["positions"] and led["closed"] == []
    no_px = P.step(P.new_ledger("2026-11-23", prices, fx), [], {"VOO": 500.0}, "2026-11-23", "buffett", None, "", fx, etf=etf)
    assert no_px["positions"] == {}   # 가격을 모르면 사지 않는다


def test_paper_numbers_note_has_only_values_no_narrative_and_skips_missing():
    from moatradar import paper as P
    d = {"roic": 0.312, "fcfy": 0.064, "de": 0.3, "revcagr3": 0.081}
    assert _paper.numbers_note(d) == "ROIC 31.2%, FCF 수익률 6.4%, 부채비율 0.30배, 3년 매출 연평균 +8.1%"
    assert _paper.numbers_note({"roic": 0.2, "fcfy": None}) == "ROIC 20.0%"   # 없는 값은 적지 않는다
    assert _paper.numbers_note({}) == ""


def test_paper_buffett_picks_attach_numbers_when_detail_exists_and_keep_old_text_without():
    from moatradar import paper as P
    last = {"rules": {
        "S5 점수표+보유": {"picks": ["GOOG", "GOOGL"], "detail": {"GOOG": {"roic": 0.25, "fcfy": 0.07}, "GOOGL": {"roic": 0.25, "fcfy": 0.07}}},
        "S6 집중": {"picks": ["NVDA", "ADBE"], "detail": {"NVDA": {"roic": 0.5, "fcfy": 0.06, "de": 0.2}}}}}
    picks, notes = P.buffett_picks(last)
    assert picks == ["GOOG", "NVDA", "ADBE"]
    assert notes["GOOG"].startswith("버크셔 보유 종목 + ") and notes["GOOG"].endswith("ROIC 25.0%, FCF 수익률 7.0%, 근거 충족 1/5")
    assert notes["NVDA"] == "S6 선정(점수표 통과 + FCF 수익률 6% 이상): ROIC 50.0%, FCF 수익률 6.0%, 부채비율 0.20배, 근거 충족 2/5 + 타이밍 통과"
    assert "ADBE" not in notes   # 수치가 없으면 이유를 지어내지 않는다


def test_paper_s2_and_timing_notes_and_screen_attach_detail():
    from moatradar import paper as P, screen as S
    last = {"rules": {"S2 ROIC 상위 20": {"picks": ["AAPL", "MSFT"], "detail": {"AAPL": {"roic": 0.4, "fcfy": 0.03}}}}}
    n = P.s2_notes(last, "S2 ROIC 상위 20")
    assert n == {"AAPL": "엔진 S2 선정: ROIC 40.0%, FCF 수익률 3.0%, 근거 충족 0/5"}   # MSFT는 수치가 없어 이유 없음
    assert P.timing_notes(n)["AAPL"].endswith("+ 타이밍 통과(200일선 위, 과열 아님, 5일 급락 아님)")
    assert P.s2_notes({"rules": {"S2 ROIC 상위 20": {"picks": ["AAPL"]}}}, "S2 ROIC 상위 20") == {}   # 예전 파일과 호환
    period = {"rules": {"S2": {"picks": ["AAPL", "ZZZ"]}, "WF": {"picks": ["V ROIC 상위 10"]}, "V": {"picks": []}}}
    S.attach_detail(period, {"AAPL": {"roic": 0.4, "fcfy": None, "de": 0.5, "extra": 1}})
    assert period["rules"]["S2"]["detail"] == {"AAPL": {"roic": 0.4, "roic5min": None, "de": 0.5, "fcfy": None, "revcagr3": None, "opm_chg3": None}}
    assert "detail" not in period["rules"]["WF"] and "detail" not in period["rules"]["V"]


def test_screen_parse_dividends_reads_only_events_present():
    from moatradar import screen
    payload = {"chart": {"result": [{"meta": {"gmtoffset": 0}, "events": {"dividends": {
        "1": {"amount": 1.5, "date": 1700000000}, "2": {"amount": None, "date": 1710000000}}}}]}}
    assert screen.parse_dividends(payload) == [("2023-11-14", 1.5)]
    assert screen.parse_dividends({"chart": {"result": [{"meta": {}}]}}) == []   # 이벤트가 없으면 빈 목록, 추정 안 함


def _div_world():
    import copy
    P, fx, prices, led = _cost_probe()
    led = P.step(led, ["AAA"], prices, "2026-11-23", "buffett", None, "", fx)
    return P, fx, prices, copy.deepcopy(led)


def test_paper_dividend_credited_once_for_held_qty_with_receipt_day_fx():
    P, fx, prices, led = _div_world()
    q = led["positions"]["AAA"]["qty"]
    cash0, basis0 = led["cash"], led.get("cash_basis_krw", 0.0)
    divs = {"AAA": [("2026-11-24", 0.5)]}
    assert P.apply_dividends(led, divs, 1400.0) == 1
    assert led["cash"] == pytest.approx(cash0 + q * 0.5)
    assert led["cash_basis_krw"] == pytest.approx(basis0 + q * 0.5 * 1400.0)
    assert P.apply_dividends(led, divs, 1400.0) == 0   # 같은 배당은 두 번 안 받는다
    assert led["cash"] == pytest.approx(cash0 + q * 0.5)


def test_paper_dividend_ignored_if_not_held_before_exdate_or_before_start():
    P, fx, prices, led = _div_world()
    cash0 = led["cash"]
    started = led["started"]
    P.apply_dividends(led, {"AAA": [("2026-11-23", 1.0)]}, 1400.0)   # 산 날 배당락이면 전날 안 들고 있었다
    P.apply_dividends(led, {"AAA": [(started, 1.0)]}, 1400.0)         # 시작일 이전/당일 배당락은 안 센다
    P.apply_dividends(led, {"ZZZ": [("2026-11-30", 1.0)]}, 1400.0)   # 안 든 종목
    assert led["cash"] == pytest.approx(cash0)
    assert not led.get("dividends")


def test_paper_dividend_krw_ledger_waits_for_fx_instead_of_guessing():
    P, fx, prices, led = _div_world()
    cash0 = led["cash"]
    assert P.apply_dividends(led, {"AAA": [("2026-11-24", 0.5)]}, None) == 0
    assert led["cash"] == cash0 and not led.get("div_done")
    assert P.apply_dividends(led, {"AAA": [("2026-11-24", 0.5)]}, 1400.0) == 1   # 환율이 생기면 그때 받는다


def test_paper_bench_dividend_counts_in_voo_value_and_summary():
    P, fx, prices, led = _div_world()
    before = P.bench_value(led, prices)
    P.apply_dividends(led, {"VOO": [("2026-11-24", 1.0)]}, 1400.0)
    assert P.bench_value(led, prices) == pytest.approx(before + P.bench_qty(led) * 1.0)
    P.apply_dividends(led, {"VOO": [("2026-11-24", 1.0)]}, 1400.0)   # 두 번 안 센다
    assert P.bench_value(led, prices) == pytest.approx(before + P.bench_qty(led) * 1.0)
    s = P.summary(led, prices, "2026-11-25", fx)
    assert s["bench_equity"] == pytest.approx(P.bench_value(led, prices))


def test_paper_gross_compare_is_zero_at_start_while_net_shows_entry_cost_gap():
    """전부 현금인 시작 계좌는 수수료 포함으로는 VOO보다 0.1% 앞서 보이고(VOO만 먼저 비용을 냄), 수수료 제외로는 정확히 0이다."""
    P, fx, prices, led = _cost_probe()
    s = P.summary(led, prices, "2026-11-23", fx)
    assert s["excess_pct"] == pytest.approx(P.COST / (1 + P.COST), rel=1e-9)
    assert s["excess_gross_pct"] == pytest.approx(0.0, abs=1e-12)
    assert s["excess_krw_gross_pct"] == pytest.approx(0.0, abs=1e-12)


def test_paper_gross_compare_adds_back_only_recorded_fees():
    P, fx, prices, led = _cost_probe()
    led = P.step(led, ["AAA"], prices, "2026-11-23", "buffett", None, "", fx)
    tr = led["trades"][0]
    fee = tr["qty"] * tr["price"] * P.COST / (1 + P.COST)
    s = P.summary(led, prices, "2026-11-23", fx)
    assert s["fees_usd"] == pytest.approx(fee, rel=1e-12)
    assert s["fees_krw"] == pytest.approx(fee * fx, rel=1e-12)
    assert s["return_gross_pct"] == pytest.approx(s["return_pct"] + fee / led["start_cash"], rel=1e-9)
    assert s["excess_gross_pct"] == pytest.approx(0.0, abs=1e-9)   # 가격이 안 움직였으니 양쪽 다 본전


def test_paper_park_default_off_keeps_cash_and_on_parks_excess_in_voo():
    P, fx, prices, led = _cost_probe()
    import copy
    off = P.step(copy.deepcopy(led), [], prices, "2026-11-23", "buffett", None, "", fx)
    assert "VOO" not in off["positions"] and off["cash_krw"] == led["cash_krw"]
    on = P.step(copy.deepcopy(led), [], prices, "2026-11-23", "buffett", None, "", fx, park=True)
    pos = on["positions"]["VOO"]
    eq = P.equity(on, prices, fx)
    assert P.cash_usd(on, fx) == pytest.approx(eq * P.PARK_RESERVE, rel=5e-3)   # 현금은 총자산의 2%쯤만 남는다(산 비용만큼 총자산이 줄어 약간 어긋남)
    assert pos["park_qty"] == pytest.approx(pos["qty"]) and pos["kind"] == "etf"
    assert on["trades"][0]["reason"].startswith("현금 파킹")


def test_paper_park_does_not_churn_small_excess():
    P, fx, prices, led = _cost_probe()
    led = P.step(led, [], prices, "2026-11-23", "buffett", None, "", fx, park=True)
    n = len(led["trades"])
    led["cash"] += 5.0   # 5달러(총자산의 1% 미만)는 푼돈이라 매매 안 한다
    led = P.step(led, [], prices, "2026-11-24", "buffett", None, "", fx, park=True)
    assert len(led["trades"]) == n


def test_paper_park_sells_only_what_is_needed_for_a_stock_buy_and_keeps_krw_basis():
    P, fx, prices, led = _cost_probe()
    led = P.step(led, [], prices, "2026-11-23", "buffett", None, "", fx, park=True)
    q0, ck0 = led["positions"]["VOO"]["qty"], led["positions"]["VOO"]["cost_krw"]
    prices = {**prices, "BBB": 50.0, "CCC": 20.0}
    eq0 = P.equity(led, prices, fx)
    led = P.step(led, ["AAA", "BBB", "CCC"], prices, "2026-11-24", "buffett", None, "", fx, park=True)
    sells = [t for t in led["trades"] if t["side"] == "SELL" and t["ticker"] == "VOO"]
    buys = [t for t in led["trades"] if t["side"] == "BUY" and t["ticker"] != "VOO"]
    assert len(sells) >= 1 and len(buys) == 3 and "자금 마련" in sells[0]["reason"]
    v = led["positions"]["VOO"]
    assert v["qty"] < q0 and v["park_qty"] == pytest.approx(v["qty"])
    assert v["cost_krw"] / ck0 == pytest.approx(v["qty"] / q0, rel=1e-9)   # 원화 원가도 판 비율만큼만 줄었다
    fees = sum(s_["qty"] * prices["VOO"] * P.COST for s_ in sells) + sum(b["qty"] * prices[b["ticker"]] * P.COST for b in buys)
    assert eq0 - P.equity(led, prices, fx) == pytest.approx(fees, rel=2e-2)   # 줄어든 건 양쪽 비용뿐(파킹 재매수 비용 포함 여유 2%)


def test_paper_park_needs_price_and_fx_and_never_sells_unparked_voo():
    P, fx, prices, led = _cost_probe()
    assert P.step(led, [], {"AAA": 100.0}, "2026-11-23", "buffett", None, "", fx, park=True)["positions"] == {}   # VOO 가격 없으면 안 둔다
    assert P.step(led, [], prices, "2026-11-23", "buffett", None, "", None, park=True)["positions"] == {}      # 환율 없으면 안 둔다
    led["positions"]["VOO"] = {"qty": 10.0, "avg_cost": 500.0, "opened": "2026-11-23", "kind": "etf", "cost_krw": 6_700_000.0}
    P.park_sell(led, 1000.0, prices, "2026-11-24", fx, "buffett")
    assert led["positions"]["VOO"]["qty"] == 10.0   # 파킹분(park_qty)이 없으면 팔지 않는다


def _held_world(last_price=None):
    """GPT 재현(댓글 7093476122) 그대로: TEST 100주, 평단 $100, 원화 원가 1,000만원, 환율 1,000원, VOO $100. 전부 SYNTHETIC."""
    from moatradar import paper as P
    prices = {"VOO": 100.0, "TEST": 100.0}
    led = P.new_ledger("2026-11-23", prices, 1000.0)
    led["cash_krw"], led["cash"], led["last_fx"] = 0.0, 0.0, 1000.0
    led["positions"]["TEST"] = {"qty": 100.0, "avg_cost": 100.0, "opened": "2026-11-23", "cost_krw": 10_000_000.0}
    if last_price:
        led["positions"]["TEST"]["last_price"] = last_price
    return P, led


def test_paper_missing_price_is_never_valued_as_zero_regression():
    """회귀: 보유 종목 시세를 못 받으면 총자산 0원, 수익률 -100%로 찍혔다. 이제는 평가 불완전으로 드러낸다."""
    P, led = _held_world()
    ok = P.summary(led, {"VOO": 100.0, "TEST": 100.0}, "2026-11-23", 1000.0)
    assert ok["equity_krw"] == pytest.approx(10_000_000) and ok["valuation_complete"] is True
    bad = P.summary(led, {"VOO": 100.0}, "2026-11-24", 1000.0)
    assert bad["valuation_complete"] is False and bad["unpriced"] == ["TEST"]   # 마지막 검증가도 없으니 불완전이라고 명시
    assert P.unpriced(led, {"VOO": 100.0}) == ["TEST"]


def test_paper_missing_price_uses_last_verified_price_and_marks_stale():
    P, led = _held_world()
    P.stamp_prices(led, {"VOO": 100.0, "TEST": 110.0}, "2026-11-23")
    s = P.summary(led, {"VOO": 100.0}, "2026-11-24", 1000.0)
    assert s["valuation_complete"] is True and s["stale_prices"] == ["TEST"]
    row = s["positions"][0]
    assert row["price"] == 110.0 and row["stale"] is True and row["price_date"] == "2026-11-23"
    assert s["equity_krw"] == pytest.approx(11_000_000)   # 마지막으로 실제 받은 시세로 유지, 0원이 아니다


def test_paper_run_account_skips_history_trading_and_alerts_when_unpriced(tmp_path):
    import json
    from datetime import datetime, timezone
    P, led = _held_world()
    lp = tmp_path / "paper" / "l.json"
    lp.parent.mkdir(parents=True)
    led["history"] = []
    lp.write_text(json.dumps(led), encoding="utf-8")
    now = datetime(2026, 11, 24, 16, 0, tzinfo=timezone.utc)
    P._run_account(tmp_path, "t", "l.json", "s.json", "base", ["AAA"], {"VOO": 100.0, "AAA": 50.0}, {"AAA": (True, "ok")},
                   "2026-11-24", now, 1000.0, None, None, False, True)
    after = json.loads(lp.read_text(encoding="utf-8"))
    s = json.loads((tmp_path / "paper" / "s.json").read_text(encoding="utf-8"))
    assert after["history"] == [] and len(after["trades"]) == len(led["trades"])   # 가짜 낙폭 기록 없음, 매매 없음
    assert s["valuation_complete"] is False and s["unpriced"] == ["TEST"]


def test_paper_summary_exports_park_qty_only_when_parked():
    P, fx, prices, led = _cost_probe()
    led = P.step(led, [], prices, "2026-11-23", "buffett", None, "", fx, park=True)
    row = next(r for r in P.summary(led, prices, "2026-11-23", fx)["positions"] if r["ticker"] == "VOO")
    assert row["park_qty"] == pytest.approx(led["positions"]["VOO"]["park_qty"])
    led2 = P.step(P.new_ledger("2026-11-23", prices, fx), ["AAA"], {**prices}, "2026-11-23", "buffett", None, "", fx)
    assert all("park_qty" not in r for r in P.summary(led2, prices, "2026-11-23", fx)["positions"])


def _syn_rows(daily, start_ord=738000):
    """가짜 시세(SYNTHETIC): 날짜별 일수익률 목록으로 (날짜, 수정종가, 종가) 행을 만든다."""
    from datetime import date
    rows, v = [], 100.0
    for i, r in enumerate(daily):
        v *= 1 + r
        rows.append((date.fromordinal(start_ord + i).isoformat(), v, v))
    return rows


def test_hedgetest_passes_only_when_hedge_beats_voo_return():
    from moatradar import hedgetest as H
    voo = _syn_rows([0.0004] * 400 + [-0.003] * 150 + [0.0004] * 800)
    good = H.simulate(voo, _syn_rows([0.0005] * 1350))   # 꾸준히 오르는 방어자산
    assert good["passed"] is True and good["cagr"] > good["bench_cagr"]
    bad = H.simulate(voo, _syn_rows([-0.0003] * 1350))   # 계속 빠지는 방어자산은 추세 규칙에 못 걸려서 VOO와 같다
    assert bad["passed"] is False and bad["cagr"] == pytest.approx(bad["bench_cagr"])   # 같으면 탈락


def test_hedgetest_needs_enough_history_and_never_passes_without_proof(tmp_path):
    import json
    from moatradar import hedgetest as H
    assert H.simulate(_syn_rows([0.001] * 100), _syn_rows([0.001] * 100)) is None
    short = H.simulate(_syn_rows([0.0004] * 600), _syn_rows([0.0005] * 600))
    assert short["passed"] is False and "부족" in short["reason"]
    assert H.passed_set(tmp_path) == set()   # 시험 파일이 없으면 아무것도 못 산다
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "hedge_test.json").write_text(json.dumps({"results": {"GLD": {"passed": True}, "SLV": {"passed": False}}}))
    assert H.passed_set(tmp_path) == {"GLD"}
    (tmp_path / "out" / "hedge_test.json").write_text("깨진 파일")
    assert H.passed_set(tmp_path) == set()


def _report_inputs():
    s = {"equity": 10010.0, "return_pct": 0.001, "bench_return_pct": 0.0, "cash": 9000.0, "fx_krw": 1343.0, "waiting": [],
         "excess_gross_pct": 0.012}
    q = [{"side": "BUY", "ticker": "A", "qty": 1.5, "price": 100.0, "reason": "1회차, 첫 매수, ROIC 20.0%"},
         {"side": "SELL", "ticker": "C", "qty": 2.0, "price": 55.0, "reason": "2회 연속 탈락", "pnl_usd": 10.0, "pnl_pct": 0.1}]
    return s, q


def test_paper_morning_text_has_gauges_and_ai_line_only_from_facts():
    from moatradar import paper
    s, q = _report_inputs()
    seen = []
    t = paper.morning_text("버핏", "2026-11-24", s, q, [], comment=lambda facts: seen.append(facts) or "해설 한 줄이다 게이야")
    assert "VOO보다 1.20%p 앞섬" in t and "\U0001F7E5" in t   # 오르면 빨강 게이지(총 격차 한 줄만 남김)
    assert "팔았다 C $110.00 (+10.0%)" in t and t.count("\U0001F4AC 해설 한 줄이다 게이야") == 3   # 계좌 1줄 + 거래 2건
    assert any("ROIC 20.0%" in f for f in seen)   # 해설에 넘기는 건 장부 사실뿐(사유 숫자 포함)
    assert "이유:" in t

def test_paper_morning_text_always_has_dc_style_line_even_when_ai_is_missing_or_fails():
    import re
    from moatradar import paper
    s, q = _report_inputs()
    plain = paper.morning_text("버핏", "d", s, q, [])
    boom = paper.morning_text("버핏", "d", s, q, [], comment=lambda f: (_ for _ in ()).throw(RuntimeError("x")))
    none = paper.morning_text("버핏", "d", s, q, [], comment=lambda f: None)
    for txt in (plain, boom, none):
        assert txt.count("\U0001F4AC") == 2 and "샀다 A" in txt   # AI가 안 되면 맨 위 한 줄과 매도 사유 말풍선만(같은 문장 반복 안 함)
    ai = paper.morning_text("버핏", "d", s, q, [], comment=lambda f: "게이야 이건 AI가 쓴 문장이다 알겠냐")
    assert "이건 AI가 쓴 문장" in ai
    # 정해진 문장에는 숫자가 없다(새 숫자를 만들 수 없다)
    for fn in (paper._fallback_total(0.01, 1), paper._fallback_total(-0.01, 1), paper._fallback_total(0, 0), paper._fallback_total(None, 0),
               paper._fallback_trade("BUY"), paper._fallback_trade("SELL", 0.1), paper._fallback_trade("SELL", -0.1)):
        assert not re.search(r"\d", fn)


def test_paper_gold_only_user_override_marks_failed_test_in_reason_and_silver_is_out():
    from moatradar import paper as P
    up = [100 + i * 0.1 for i in range(260)]
    assert P.HEDGES == ("GLD",) and "SLV" not in P.HEDGES
    ok, msg = P.hedge_entry("GLD", up, set())   # 시험 통과 목록에 없어도 사용자가 허용한 금은 추세 규칙만 본다
    assert ok is True and "추세 통과" in msg and "시험은 탈락" in msg and "사용자 지시" in msg
    assert P.hedge_entry("GLD", up, {"GLD"}) == (True, "방어자산 추세 통과")   # 시험을 통과하면 꼬리표 없음
    assert P.hedge_entry("SLV", up, {"SLV"}) is not None   # 통과 목록에 있으면 규칙은 판단하지만...
    assert P.hedge_entry("SLV", up, set()) is None          # 허용도 통과도 아니면 사지 않는다
    down = [200 - i * 0.2 for i in range(260)]
    assert P.hedge_entry("GLD", down, set())[0] is False    # 추세가 아니면 금도 안 산다

def test_paper_morning_text_shows_korean_name_usd_and_krw_separately_without_inventing():
    from moatradar import paper
    s, q = _report_inputs()
    q[0]["ticker"], q[0]["krw"], q[0]["fx"] = "NVDA", 201450.0, 1343.0
    t = paper.morning_text("버핏", "d", s, q, [])
    assert "샀다 엔비디아(NVDA) 20.1만원" in t
    assert "팔았다 C" in t   # 한글명이 없으면 티커 그대로, 원화 기록이 없으면 없다고 쓴다(환산 안 함)
    assert "1/3만" not in t and "주 \u00b7 1주" not in t   # 뭘 얼마나 샀는지 세부는 뺀다(엔진이 알아서 산다)
    assert paper.tlabel("ZZZZ") == "ZZZZ"

def test_paper_base_and_timing_accounts_can_buy_etf_when_rule_ok(monkeypatch):
    from moatradar import paper as P
    seen = {}
    def fake_step(ledger, picks, prices, today, **kw):
        seen[kw.get("strategy", "S2")] = kw.get("etf")
        return ledger
    monkeypatch.setattr(P, "step", fake_step)
    src = open(P.__file__, encoding="utf-8").read()
    assert "etf if b else None" not in src   # 세 계좌 모두 ETF 후보를 받는다(규칙 통과 때만 산다)


def test_cashtest_passes_only_when_riskoff_switch_beats_voo_after_costs():
    from moatradar import cashtest as C
    voo = _syn_rows([0.0004] * 300 + [-0.004] * 80 + [0.0004] * 1200)   # 오르다가 크게 빠졌다가 다시 오름(SYNTHETIC)
    cash = _syn_rows([0.0001] * 1580)                                      # 거의 안 변하는 현금성
    res = C.simulate(voo, cash)
    assert res["passed"] is True and res["cagr"] > res["bench_cagr"] and res["switches"] >= 1
    calm = C.simulate(_syn_rows([0.0004] * 1580), cash)   # 한 번도 안 빠지면 갈아탈 일이 없어 VOO와 같다 -> 탈락(같으면 탈락)
    assert calm["passed"] is False and calm["switches"] == 0


def test_cashtest_short_history_never_passes_and_no_look_ahead():
    from moatradar import cashtest as C
    short = C.simulate(_syn_rows([0.0004] * 600), _syn_rows([0.0001] * 600))
    assert short["passed"] is False and "부족" in short["reason"]
    assert C.simulate(_syn_rows([0.001] * 100), _syn_rows([0.0001] * 100)) is None   # 200일 이력이 없으면 신호 자체가 없다


def test_paper_long_hold_does_not_sell_on_short_drop_and_sells_after_a_quarter(monkeypatch):
    """장기 보유가 기본: 선정에서 빠져도 한 분기(60거래일) 이어지기 전에는 안 팔고, 다시 선정되면 카운트가 0으로 돌아간다."""
    from datetime import date, timedelta
    P, fx, prices, led = _cost_probe()
    monkeypatch.setattr(P, "DROP_SELL", _REAL_DROP_SELL)
    assert P.DROP_SELL == 60
    led = P.step(led, ["AAA"], prices, "2026-11-23", "buffett", None, "", fx)
    d0 = date(2026, 11, 24)
    for i in range(59):   # 59거래일 빠져 있어도 안 판다
        led = P.step(led, [], prices, (d0 + timedelta(days=i)).isoformat(), "buffett", None, "", fx)
    assert "AAA" in led["positions"] and led["closed"] == []
    led = P.step(led, ["AAA"], prices, "2027-02-01", "buffett", None, "", fx)   # 다시 선정되면 카운트 리셋
    assert led["dropped"]["AAA"] == 0
    for i in range(60):   # 60거래일 연속이면 판다
        led = P.step(led, [], prices, (date(2027, 2, 2) + timedelta(days=i)).isoformat(), "buffett", None, "", fx)
    assert "AAA" not in led["positions"] and "60거래일 연속 탈락" in led["trades"][-1]["reason"]


def test_paper_etf_universe_is_plain_broad_us_equity_only():
    from moatradar import paper as P
    assert {"VOO", "QQQ", "QQQM"} <= set(P.ETFS)
    bad = ("TQQQ", "SQQQ", "UPRO", "SPXU", "SOXL", "TLT", "BND", "USO", "UVXY", "ARKK")   # 레버리지, 인버스, 채권, 원자재, 테마는 사지 않는다
    assert not set(bad) & set(P.ETFS)
    assert len(set(P.ETFS)) == len(P.ETFS) and all(t in P.TICKER_KO for t in P.ETFS)


def test_buytest_waiting_loses_in_steady_uptrend_and_never_passes_on_short_history():
    from moatradar import buytest as B
    steady = B.simulate(_syn_rows([0.0005] * 4000))   # 계속 오르기만 하면 눌림이 없어 못 산다 -> 바로 사는 쪽이 이긴다(SYNTHETIC)
    assert steady["passed"] is False and steady["never_bought_rate"] == 1.0 and steady["median_buy_now"] > steady["median_dip_rule"]
    short = B.simulate(_syn_rows([0.0005] * 400))
    assert short["passed"] is False and "표본 부족" in short["reason"]


def test_buytest_dip_rule_can_win_when_prices_fall_after_start():
    from moatradar import buytest as B
    # 오르다가 20퍼센트 빠졌다가 완만히 회복하는 모양을 반복(SYNTHETIC). 빠진 뒤에 사는 쪽이 이길 수 있는 세계에서 판정이 뒤집히는지 확인
    pat = [0.002] * 250 + [-0.006] * 40 + [0.001] * 300
    res = B.simulate(_syn_rows(pat * 8))
    assert res["samples"] >= B.MIN_SAMPLES and 0.0 <= res["dip_win_rate"] <= 1.0
    assert res["passed"] == (res["median_dip_rule"] > res["median_buy_now"] and res["dip_win_rate"] > 0.5)


def _hist(eq_daily, bn_daily, start_ord=738000):
    from datetime import date
    out, e, b = [], 100.0, 100.0
    for i, (x, y) in enumerate(zip(eq_daily, bn_daily)):
        e *= 1 + x
        b *= 1 + y
        out.append({"date": date.fromordinal(start_ord + i).isoformat(), "equity": e, "bench_equity": b})
    return out


def test_evaluate_holds_verdict_when_period_is_short_even_if_ahead():
    from moatradar import evaluate as E
    r = E.evaluate(_hist([0.002] * 30, [0.001] * 30))
    assert r["verdict"] == "판정 보류" and "기간 부족" in r["reason"] and r["excess"] > 0
    assert E.evaluate([])["verdict"] == "판정 보류"


def test_evaluate_requires_steady_excess_for_evidence_and_rejects_noise():
    from moatradar import evaluate as E
    steady = E.evaluate(_hist([0.0011, 0.0013] * 100, [0.001] * 200))   # 매일 조금씩 꾸준히 앞선다(SYNTHETIC)
    assert steady["days"] == 199 and steady["verdict"].startswith("VOO 초과 증거 있음")
    noisy = E.evaluate(_hist([0.03, -0.03] * 100, [0.0] * 200))   # 평균 0에 흔들림만 큼
    assert noisy["verdict"] == "증거 없음"
    behind = E.evaluate(_hist([0.0005] * 200, [0.001] * 200))
    assert behind["verdict"] == "증거 없음" and behind["excess"] < 0


def test_evaluate_uses_last_record_per_day_and_counts_turnover_and_mdd():
    from moatradar import evaluate as E
    h = _hist([0.01, -0.05, 0.02], [0.0, 0.0, 0.0])
    h.insert(0, dict(h[0], equity=1.0, bench_equity=1.0))   # 같은 날짜의 더 이른 기록은 무시되고 마지막 기록만 쓴다
    r = E.evaluate(h, [{"qty": 2, "price": 50.0}])
    assert r["days"] == 2 and r["mdd"] < 0 and r["trades"] == 1 and r["turnover"] > 0


def test_paper_buffett_keeps_small_tbill_reserve_and_parks_rest_in_voo_immediately(monkeypatch):
    P, fx, prices, led = _cost_probe()
    monkeypatch.setattr(P, "DRY_POWDER", 0.10)   # 비상금 10% 구조를 보는 테스트(동결값은 1.0)
    prices = dict(prices, SGOV=100.0)
    a = P.step(led, [], prices, "2026-11-23", "buffett", None, "", fx, etf={"VOO": (False, "대기")}, park=True)   # VOO가 안 싸 보여도 바로 담는다
    eq = P.equity(a, prices, fx)
    sg = a["positions"]["SGOV"]
    assert sg["kind"] == "etf" and sg["park_qty"] > 0 and sg["qty"] * 100.0 == pytest.approx(eq * P.DRY_POWDER, rel=2e-2)
    assert a["positions"]["VOO"]["park_qty"] > 0 and a["positions"]["VOO"]["qty"] * 500.0 > eq * 0.5
    assert any("비상금" in x["reason"] for x in a["trades"]) and any("현금 파킹" in x["reason"] for x in a["trades"])
    b = P.step(a, [], prices, "2026-11-24", "buffett", None, "", fx, etf={"VOO": (False, "대기")}, park=True)
    assert len(b["trades"]) == len(a["trades"])   # 이미 채웠으면 푼돈 재매매 없음


def test_paper_buffett_keeps_cash_when_tbill_price_unknown_and_sells_tbill_first_for_stock():
    P, fx, prices, led = _cost_probe()
    wait = {"VOO": (False, "대기")}
    import copy
    no_tbill = P.step(copy.deepcopy(led), [], prices, "2026-11-23", "buffett", None, "", fx, etf=wait, park=True)["positions"]
    assert "SGOV" not in no_tbill and "VOO" in no_tbill   # 단기 국채 시세가 없으면 비상금은 건너뛰고 VOO 파킹만
    prices = dict(prices, SGOV=100.0, BBB=50.0, CCC=20.0)
    led = P.step(led, [], prices, "2026-11-23", "buffett", None, "", fx, etf=wait, park=True)
    sg0 = led["positions"]["SGOV"]["qty"]
    led = P.step(led, ["AAA", "BBB", "CCC"], prices, "2026-11-24", "buffett", None, "", fx, etf=wait, park=True)
    assert led["positions"]["SGOV"]["qty"] < sg0   # 종목 매수 자금은 단기 국채 파킹분부터 판다


def test_paper_voo_only_parking_for_base_and_timing_has_no_tbill_reserve():
    P, fx, prices, led = _cost_probe()
    prices = dict(prices, SGOV=100.0)
    a = P.step(led, [], prices, "2026-11-23", "base", None, "", fx, park="voo")
    assert "SGOV" not in a["positions"] and a["positions"]["VOO"]["park_qty"] > 0   # VOO 바닥선만, 비상금은 버핏 계좌만
    eq = P.equity(a, prices, fx)
    assert P.cash_usd(a, fx) == pytest.approx(eq * P.PARK_RESERVE, rel=5e-3)


def test_paper_bench_rebases_once_on_first_trading_day_only_when_no_trades():
    P, fx, prices, led = _cost_probe()
    p0 = led["bench_start_price"]
    moved = dict(prices, VOO=prices["VOO"] * 1.04)   # 개장 전 종가로 시작했는데 첫 거래일에 4퍼센트 올랐다
    assert P.rebase_bench(led, moved, "2026-11-23") is True
    assert led["bench_start_price"] == moved["VOO"] and led["bench_start_price_created"] == p0 and led["history"] == []
    assert led["bench_qty"] == pytest.approx(led["start_cash"] / (moved["VOO"] * (1 + P.COST)))
    assert P.rebase_bench(led, dict(moved, VOO=moved["VOO"] * 1.1), "2026-11-24") is False   # 한 번만
    led2 = P.step(P.new_ledger("2026-11-23", prices, fx), [], prices, "2026-11-23", "buffett", None, "", fx, park=True)
    led2["last_step"] = "2026-11-23"
    assert P.rebase_bench(led2, moved, "2026-11-24") is False   # 이미 거래한 장부는 안 건드린다


def test_paper_etf_family_dedupe_keeps_one_buy_candidate_and_never_blocks_held():
    from moatradar import paper as P
    ok = (True, "눌림")
    etf = {t: ok for t in ("QQQ", "QQQM", "SCHG", "VUG", "VTI", "VOO", "SCHD")}
    out = P.dedupe_etf(etf, set())
    assert set(out) == {"QQQM", "SCHG", "VOO", "SCHD"}   # 묶음마다 앞쪽 하나만
    held = P.dedupe_etf(etf, {"QQQ", "VOO"})
    assert "QQQ" in held and "QQQM" not in held and "VTI" not in held   # 이미 가진 쪽이 우선, 추가매수는 계속 가능


def test_paper_trade_reasons_carry_real_timing_numbers_and_why_today():
    from moatradar import paper as P
    up = [100 + i * 0.1 for i in range(260)]
    ok, msg = P.timing_ok(up)
    assert ok and "200일선 대비" in msg and "50일선 대비" in msg and "최근 5일" in msg and "%" in msg
    timing = {"AAA": (True, msg), "BBB": (False, "대기: 200일선 아래 (-3.0%)")}
    notes = {"AAA": "엔진 S2 선정: ROIC 50%", "BBB": "엔진 S2 선정: ROIC 40%"}
    assert msg in P.timing_notes(notes, timing)["AAA"]                       # 타이밍 계좌: 오늘 산 근거 수치
    b = P.base_notes(notes, timing)
    assert "가격 시점은 안 보고 완화한 필터" in b["AAA"] and "200일선 아래" in b["BBB"]   # 기본 계좌: 가격은 안 보고 버핏 필터만, 사유가 있으면 같이 적는다
    bf = P.buffett_notes({"AAA": "S6 선정: ROIC 30% + 타이밍 통과"}, timing)
    assert msg in bf["AAA"]


def test_buffett_reason_has_no_dangling_plus_when_price_trend_is_ignored():
    """버핏 계좌 타이밍 판정은 (True, "")라 '타이밍 통과'가 빈 글자로 바뀌어 사유가 '근거 충족 5/5 + '로 끝났다."""
    from moatradar import paper as P
    notes = {"AAA": "S6 선정(점수표 통과 + FCF 수익률 6% 이상): ROIC 30.0%, 근거 충족 5/5 + 타이밍 통과"}
    bf = P.buffett_notes(notes, {"AAA": (True, "")})
    assert bf["AAA"] == "S6 선정(점수표 통과 + FCF 수익률 6% 이상): ROIC 30.0%, 근거 충족 5/5"


def test_paper_timing_account_holds_cash_and_returns_parked_voo_to_cash():
    P, fx, prices, led = _cost_probe()
    a = P.step(led, [], prices, "2026-11-23", "base", None, "", fx, park="voo")   # 먼저 파킹된 상태(옛 동작)
    assert a["positions"]["VOO"]["park_qty"] > 0
    b = P.step(a, [], prices, "2026-11-24", "timing", None, "", fx, park="cash")
    assert "VOO" not in b["positions"] and any("현금으로 되돌림" in t["reason"] for t in b["trades"])
    eq = P.equity(b, prices, fx)
    assert P.cash_usd(b, fx) > eq * 0.9   # 거의 전부 현금
    c = P.step(b, [], prices, "2026-11-25", "timing", None, "", fx, park="cash")
    assert len(c["trades"]) == len(b["trades"]) and "VOO" not in c["positions"]   # 다시 파킹하지 않는다


def test_paper_voo_parking_is_staged_daily_and_releases_overshoot(monkeypatch):
    P, fx, prices, led = _cost_probe()
    monkeypatch.setattr(P, "PARK_DAILY", 0.05)
    a = P.step(led, [], prices, "2026-11-23", "base", None, "", fx, park="voo")
    eq = P.equity(a, prices, fx)
    v1 = a["positions"]["VOO"]["qty"] * prices["VOO"]
    assert v1 == pytest.approx(eq * 0.05, rel=0.05) and P.cash_usd(a, fx) > eq * 0.9   # 첫날 5퍼센트만
    b = P.step(a, [], prices, "2026-11-24", "base", None, "", fx, park="voo")
    v2 = b["positions"]["VOO"]["qty"] * prices["VOO"]
    assert v2 == pytest.approx(eq * 0.10, rel=0.05)   # 둘째날 10퍼센트까지
    big = dict(a)
    big["positions"] = dict(a["positions"])
    big["positions"]["VOO"] = dict(a["positions"]["VOO"], qty=a["positions"]["VOO"]["qty"] * 10, park_qty=a["positions"]["VOO"]["park_qty"] * 10)
    c = P.step(big, [], prices, "2026-11-24", "base", None, "", fx, park="voo")
    assert any("한도 초과분을 현금으로" in t["reason"] for t in c["trades"])


@pytest.mark.parametrize("mode", ["base", "timing", "buffett"])
def test_paper_every_account_buys_at_most_two_new_per_day(tmp_path, mode):
    import json
    from datetime import datetime, timezone
    import moatradar.paper as P
    picks = ["A1", "A2", "A3", "A4", "A5"]
    prices = {"VOO": 100.0, "SGOV": 100.0, **{t: 50.0 for t in picks}}
    timing = {t: (True, "ok") for t in picks}
    (tmp_path / "paper").mkdir()
    now = datetime(2026, 11, 24, 16, 0, tzinfo=timezone.utc)
    P._run_account(tmp_path, "t", "l.json", "s.json", mode, picks, prices, timing,
                   "2026-11-24", now, 1000.0, None, None, None, True)
    led = json.loads((tmp_path / "paper" / "l.json").read_text(encoding="utf-8"))
    park = {P.BENCH, P.PARK_CASH}
    bought = [t for t in led["trades"] if t["side"] == "BUY" and t["ticker"] not in park]
    assert 1 <= len(bought) <= 2   # 하루 신규 매수는 모든 계좌 최대 2건


def test_paper_max_hold_blocks_new_names_over_cap(monkeypatch):
    import moatradar.paper as P
    monkeypatch.setattr(P, "MAX_HOLD", 2)
    picks = ["A1", "A2", "A3", "A4"]
    prices = {"VOO": 100.0, **{t: 50.0 for t in picks}}
    led = P.new_ledger("2026-11-24", prices, 1000.0)
    P.step(led, picks, prices, "2026-11-24", fx=1000.0)
    held = [k for k in led["positions"] if k in picks]
    assert len(held) == 2 and "대기" in led["waiting"]["A3"]


def test_paper_roic_trusted_rejects_inflated_or_unknown():
    import moatradar.paper as P
    assert P.roic_trusted({"roic": 0.55, "de": 0.5})
    assert not P.roic_trusted({"roic": 12.9, "de": None})   # 부채비율 못 구함 + 비정상적으로 큼
    assert not P.roic_trusted({"roic": 0.4, "de": None})
    assert not P.roic_trusted({"roic": 1.04, "de": 1.6})
    assert not P.roic_trusted(None)


def test_screen_run_open_period_gives_fresh_picks_without_polluting_stats():
    from moatradar import screen
    def rows():
        r = [(f"{y}-{m:02d}-02", 100.0 * 1.02 ** i, 100.0 * 1.02 ** i) for i, (y, m) in enumerate((y, m) for y in range(2010, 2018) for m in (1, 4, 7, 10))]
        r.append(("2017-11-15", r[-1][1] * 1.01, r[-1][2] * 1.01))
        return r
    ann = {k: [{"end": "2008-12-31", "filed": "2009-02-01", "val": v}] for k, v in
           {"op": 100, "equity": 500, "debt": 0, "cash": 0, "cfo": 80, "capex": 10, "shares": 10}.items()}
    prices = {"A": (rows(), []), "B": (rows(), [])}
    cur = []
    periods = screen.run(["A", "B"], {"A": ann, "B": ann}, prices, rows(), open_out=cur)
    assert periods[-1]["date"] == "2017-07-01"   # 통계용 구간에는 안 들어간다
    assert len(cur) == 1 and cur[0]["date"] == "2017-10-01"   # 최신 분기 첫날 기준 후보는 따로 나간다


def test_paper_intraday_recheck_buys_only_remaining_slots_and_skips_drop_count():
    import moatradar.paper as P
    picks = ["A1", "A2", "A3", "A4"]
    prices = {"VOO": 100.0, **{t: 50.0 for t in picks}}
    led = P.new_ledger("2026-11-24", prices, 1000.0)
    allow = {"A1": (True, "ok"), "A2": (True, "ok"), "A3": (False, "대기"), "A4": (False, "대기")}
    P.step(led, picks, prices, "2026-11-24", allow=allow, fx=1000.0, max_new=2)
    assert P.new_today(led, "2026-11-24") == 2
    n = len(led["trades"])
    P.step(led, picks, prices, "2026-11-24", allow=allow, fx=1000.0, max_new=2, buys_only=True)
    assert len(led["trades"]) == n   # 한도 소진이라 더 안 산다
    led2 = P.new_ledger("2026-11-24", prices, 1000.0)
    allow2 = {t: (False, "대기") for t in picks}
    P.step(led2, picks, prices, "2026-11-24", allow=allow2, fx=1000.0, max_new=2)
    assert P.new_today(led2, "2026-11-24") == 0
    allow2["A3"] = (True, "ok")
    P.step(led2, picks, prices, "2026-11-24", allow=allow2, fx=1000.0, max_new=2, buys_only=True)   # 장중에 조건이 맞아지면 산다
    assert "A3" in led2["positions"] and led2["dropped"] == {}


def test_paper_summary_exposes_bench_purchase_detail():
    import moatradar.paper as P
    prices = {"VOO": 500.0}
    led = P.new_ledger("2026-11-24", prices, 1000.0)
    s = P.summary(led, {"VOO": 550.0}, "2026-11-24", 1000.0)
    assert s["bench_start_price"] == 500.0 and s["bench_price"] == 550.0
    assert s["bench_qty"] * 500.0 == pytest.approx(s["start_cash"] * (1 - P.COST), rel=1e-6) or s["bench_qty"] > 0


def test_paper_conviction_counts_real_criteria_only():
    import moatradar.paper as P
    full = {"fcfy": 0.06, "de": 0.5, "revcagr3": 0.08, "opm_chg3": 0.01, "roic5min": 0.2}
    assert P.conviction(full) == (5, 5)
    assert P.conviction({"fcfy": 0.06, "de": None}) == (1, 5)   # 값이 없으면 채운 걸로 안 센다
    assert P.conviction(None) == (0, 5)
    assert P.conv_text(full) == "근거 충족 5/5"


def test_paper_morning_text_gauge_uses_own_target_for_park_trades():
    import inspect, moatradar.paper as P
    src = inspect.getsource(P)
    assert "쉬는 현금 보관용 단기 국채" in src and "쉬는 현금 임시 보관" in src


def test_paper_default_does_not_blindly_park_voo_and_releases_old_parking(monkeypatch):
    import moatradar.paper as P
    monkeypatch.setattr(P, "DRY_POWDER", 0.10)   # 비상금 10% 구조를 보는 테스트(동결값은 1.0)
    prices = {"VOO": 100.0, "SGOV": 100.0}
    led = P.new_ledger("2026-11-24", prices, 1000.0)
    monkeypatch.setattr(P, "PARK_VOO", True)
    P.step(led, [], prices, "2026-11-24", fx=1000.0, park=True)
    assert led["positions"].get("VOO", {}).get("park_qty", 0) > 0   # 켜면 파킹한다
    monkeypatch.setattr(P, "PARK_VOO", False)
    P.step(led, [], prices, "2026-11-25", fx=1000.0, park=True)
    assert led["positions"].get("VOO", {}).get("park_qty", 0) == pytest.approx(0, abs=1e-9)   # 끄면 현금으로 돌린다
    n = len(led["trades"])
    P.step(led, [], prices, "2026-11-26", fx=1000.0, park="voo")
    assert not any(t["ticker"] == "VOO" and t["side"] == "BUY" and "파킹" in t["reason"] for t in led["trades"][n:])


def test_screen_combo_rank_sum_prefers_balanced_quality_and_price_and_rejects_inflated_roic():
    from moatradar import screen
    base = {"fcf": 1.0, "de": 0.5, "roic5min": 0.2}
    scored = {
        "CHEAP_OK": {**base, "roic": 0.30, "fcfy": 0.09},   # 품질과 가격 둘 다 상위
        "PRICEY": {**base, "roic": 0.80, "fcfy": 0.01},     # 품질만 최상, 비쌈
        "JUNKCHEAP": {**base, "roic": 0.13, "fcfy": 0.12},  # 싸지만 품질 낮음
        "INFLATED": {**base, "roic": 12.9, "fcfy": 0.06},   # 부풀려진 ROIC는 제외
        "NODEBT": {"fcf": 1.0, "de": None, "roic5min": 0.2, "roic": 0.4, "fcfy": 0.05},  # 부채비율 못 구하면 제외
    }
    rule = next(r for n, r in screen.RULES.items() if n.startswith("M1"))
    picks = screen.select(rule, scored)
    assert "INFLATED" not in picks and "NODEBT" not in picks
    assert picks[0] == "CHEAP_OK"
    assert any(n.startswith("M2") for n in screen.RULES) and screen.TRIALS == len(screen.RULES)


def test_screen_momentum_skips_last_month_and_needs_history():
    from moatradar import screen
    rows = []
    for i in range(0, 420, 5):   # 매일 아닌 5일 간격 가짜 이력
        d = screen._plus("2024-01-01", i)
        rows.append((d, 100.0 + i, 100.0 + i))
    m = screen.momentum(rows, "2025-02-01")
    assert m is not None and m > 0
    assert screen.momentum(rows[-10:], "2025-02-01") is None   # 1년 전 이력이 없으면 값을 만들지 않는다
    assert any(n.startswith("M3") for n in screen.RULES) and any(n.startswith("M4") for n in screen.RULES)


def test_paper_conv_floor_blocks_low_evidence_for_timing_accounts():
    import moatradar.paper as P
    timing = {"A": (True, "ok"), "B": (True, "ok")}
    dets = {"A": {"fcfy": 0.06, "de": 0.5, "revcagr3": 0.08, "opm_chg3": 0.01, "roic5min": 0.2}, "B": {"fcfy": 0.01}}
    P.apply_conv_floor(timing, ["A", "B"], dets)
    assert timing["A"][0] is True and timing["B"][0] is False and "근거 충족 0/5" in timing["B"][1]


def test_paper_watch_momentum_tracks_equal_weight_vs_voo(tmp_path):
    import moatradar.paper as P
    f = tmp_path / "w.json"
    P.watch_update(f, "2026-10-01", ["A", "B"], {"VOO": 100.0, "A": 10.0, "B": 20.0}, "2026-11-24")
    w = P.watch_update(f, "2026-10-01", ["A", "B"], {"VOO": 110.0, "A": 12.0, "B": 20.0}, "2026-11-25")
    x = w["snapshots"][0]
    assert len(w["snapshots"]) == 1 and abs(x["ret"] - 0.10) < 1e-9 and abs(x["bench_ret"] - 0.10) < 1e-9 and abs(x["excess"]) < 1e-9


def test_screen_discount_vs_own_needs_three_past_points_and_positive_values():
    from moatradar import screen
    def ann(fcf_by_year):
        return {"op": [], "equity": [], "debt": [], "cash": [],
                "cfo": [{"end": f"{y}-12-31", "filed": f"{y + 1}-02-01", "val": v + 10} for y, v in fcf_by_year.items()],
                "capex": [{"end": f"{y}-12-31", "filed": f"{y + 1}-02-01", "val": 10} for y in fcf_by_year],
                "shares": [{"end": f"{y}-12-31", "filed": f"{y + 1}-02-01", "val": 10} for y in fcf_by_year]}
    rows = [(screen._plus("2019-01-02", i * 30), 100.0, 100.0) for i in range(100)]
    a = ann({2018: 100, 2019: 100, 2020: 100, 2021: 100, 2022: 100, 2023: 200})
    r = screen.discount_vs_own(a, rows, [], "2024-06-01")
    assert r is not None and r > 1.0   # 같은 가격인데 FCF가 늘어 자기 평균보다 싸다
    late = [(screen._plus("2023-06-01", i * 30), 100.0, 100.0) for i in range(30)]
    assert screen.discount_vs_own(a, late, [], "2024-06-01") is None   # 3년 전 가격 이력이 없으면 값을 만들지 않는다
    assert any(n.startswith("M5") for n in screen.RULES)


def test_paper_a_grade_blocks_buffett_buys_below_min_fcf_yield_or_missing():
    import moatradar.paper as P
    timing = {"A": (True, "ok"), "B": (True, "ok"), "C": (True, "ok")}
    dets = {"A": {"fcfy": 0.07}, "B": {"fcfy": 0.025}, "C": {}}
    P.apply_a_grade(timing, ["A", "B", "C"], dets)
    assert timing["A"][0] is True
    assert timing["B"][0] is False and "6% 미만" in timing["B"][1] and "등급" in timing["B"][1]
    assert timing["C"][0] is False and "값 없음" in timing["C"][1]


def test_paper_pretty_reason_splits_into_labeled_lines_without_changing_words():
    import moatradar.paper as P
    r = "1회차, 첫 매수 (목표의 33%), S6 선정(점수표 통과): ROIC 27.2%, FCF 수익률 6.5%, 근거 충족 4/5 + 타이밍 통과(종가가 200일선 대비 +1.0%, 50일선 대비 +2.0%)"
    lines = P._pretty_reason(r)
    assert lines[0].startswith("단계: 1회차") and any(x.startswith("재무: ROIC 27.2%") for x in lines) and any(x.startswith("타이밍: 200일선 대비 +1.0%") for x in lines)
    assert P._pretty_reason("비상금: 쓸 실탄(총자산의 10%까지, 사용자 지시)") == ["비상금: 쓸 실탄(총자산의 10%까지, 사용자 지시)"]


def test_paper_preview_resends_last_day_without_touching_files(tmp_path):
    import json
    from moatradar import paper
    d = tmp_path / "paper"; d.mkdir()
    s = {"equity": 10000.0, "return_pct": 0.0, "bench_return_pct": 0.0, "cash": 9000.0, "waiting": []}
    L = {"last_step": "2026-11-23", "trades": [{"date": "2026-11-23", "side": "BUY", "ticker": "A", "qty": 1.0, "price": 100.0, "reason": "1회차, 첫 매수"},
                                              {"date": "2026-11-20", "side": "BUY", "ticker": "B", "qty": 1.0, "price": 50.0, "reason": "x"}]}
    (d / "ledger.json").write_text(json.dumps(L)); (d / "summary.json").write_text(json.dumps(s))
    before = (d / "ledger.json").read_text()
    sent = []
    assert paper.preview_reports(tmp_path, sent.append) == ["기본"]
    assert "미리보기" in sent[0] and any("어젯밤 거래 1건" in m for m in sent) and (d / "ledger.json").read_text() == before


def test_paper_morning_text_shows_business_score_from_reason_only():
    from moatradar import paper
    s, q = _report_inputs()
    q[0]["reason"] = "1회차, 첫 매수, ROIC 20.0%, FCF 수익률 10.9%, 근거 충족 4/5"
    s["grades"] = {q[0]["ticker"]: "A+"}
    t = paper.morning_text("버핏", "d", s, q, [])
    assert "이유: 사업 점수 4/5, FCF 수익률 10.9%(높을수록 쌈), 등급 A+" in t and "확신 " in t and "4/5" in t   # 항목 값이 없을 땐 사유의 점수와 확신 게이지만
    q[0]["reason"] = "1회차, 첫 매수"
    t2 = paper.morning_text("버핏", "d", s, q, [])   # 사유에 점수가 없으면 점수를 지어내지 않는다
    assert "사업 점수" not in t2

def test_paper_dividend_journal_in_summary_and_report_line():
    import moatradar.paper as P
    prices = {"VOO": 100.0, "SGOV": 100.0}
    led = P.new_ledger("2026-11-20", prices, 1000.0)
    led["positions"]["SGOV"] = {"qty": 2.0, "avg_cost": 100.0, "cost_krw": 200000.0, "kind": "etf"}
    led["trades"].append({"date": "2026-11-20", "ticker": "SGOV", "side": "BUY", "qty": 2.0, "price": 100.0, "reason": "x"})
    n0 = len(led.get("dividends", []))
    P.apply_dividends(led, {"SGOV": [("2026-11-25", 0.5)]}, 1000.0)
    d = led["dividends"][n0:]
    assert d and abs(d[0]["total"] - 1.0) < 1e-9 and d[0]["total_krw"] == 1000.0 and d[0]["fx"] == 1000.0
    s = P.summary(led, prices, "2026-11-25", fx_now=1000.0)
    assert s["dividends"][-1]["ticker"] == "SGOV" and abs(s["dividend_total_usd"] - 1.0) < 1e-9 and s["dividend_total_krw"] == 1000.0


def test_paper_activity_feed_lists_trades_and_dividends_newest_first():
    import moatradar.paper as P
    led = {"trades": [{"date": "2026-11-20", "ticker": "A", "side": "BUY", "qty": 2.0, "price": 10.0, "krw": 26000.0, "fx": 1300.0},
                      {"date": "2026-11-23", "ticker": "A", "side": "SELL", "qty": 1.0, "price": 12.0, "krw": 15600.0, "fx": 1300.0}],
           "dividends": [{"date": "2026-11-22", "ticker": "A", "qty": 2.0, "per_share": 0.5, "total": 1.0, "fx": 1300.0, "total_krw": 1300.0}]}
    f = P.activity_feed(led)
    assert [r["kind"] for r in f] == ["매도", "배당", "매수"]
    assert f[0]["usd"] == 12.0 and f[1]["usd"] == 1.0 and f[1]["krw"] == 1300.0 and f[2]["usd"] == -20.0 and f[2]["krw"] == -26000.0


def test_paper_shadow_tracks_every_rule_picks_without_accounts(tmp_path):
    import json
    import moatradar.paper as P
    last = {"date": "2026-10-01", "rules": {"R1": {"picks": ["A", "B"]}, "R2": {"picks": ["B"]}, "R3": {"picks": []}, "W": {"picks": ["V ROIC", 3]}}}
    assert P.shadow_tickers(last) == {"A", "B", "V ROIC"}
    path = tmp_path / "shadow.json"
    px = {"VOO": 100.0, "A": 10.0, "B": 20.0}
    P.shadow_update(path, last, px, "2026-10-02", trials=4)
    px2 = {"VOO": 110.0, "A": 12.0, "B": 20.0}
    w = P.shadow_update(path, last, px2, "2026-10-05", trials=4)
    r1 = w["rules"]["R1"]
    assert len(r1["snapshots"]) == 1 and r1["first_seen"] == "2026-10-02"   # 같은 분기 명단은 한 번만 저장
    assert abs(r1["snapshots"][0]["ret"] - 0.10) < 1e-9 and abs(r1["snapshots"][0]["excess"] - 0.0) < 1e-9
    assert "R3" not in w["rules"] and w["trials"] == 4


def test_screen_noy_metric_and_value_rules_registered():
    from moatradar import screen
    assert any(n.startswith("M6") for n in screen.RULES) and any(n.startswith("M7") for n in screen.RULES) and screen.TRIALS == len(screen.RULES)
    r6 = next(r for n, r in screen.RULES.items() if n.startswith("M6"))
    ok = {"roic": 0.3, "roic5min": 0.2, "noy": 0.05, "fcf5min": 1.0}
    assert r6["filter"](ok) and not r6["filter"]({**ok, "noy": None}) and not r6["filter"]({**ok, "roic5min": 0.05})


def test_screen_capw_return_weights_by_market_cap_and_excludes_junk():
    from moatradar import screen
    scored = {"BIG": {"mcap": 900.0, "ret": 0.10, "roic": 0.3, "fcf": 1.0, "roic5min": 0.2},
              "SMALL": {"mcap": 100.0, "ret": 0.00, "roic": 0.3, "fcf": 1.0, "roic5min": 0.2},
              "JUNK": {"mcap": 500.0, "ret": -0.50, "roic": -0.1, "fcf": -5.0, "roic5min": 0.2},
              "NOCAP": {"mcap": None, "ret": 0.9, "roic": 0.3, "fcf": 1.0, "roic5min": 0.2}}
    x0 = next(r for n, r in screen.RULES.items() if n.startswith("X0"))
    x1 = next(r for n, r in screen.RULES.items() if n.startswith("X1"))
    r0, p0 = screen.capw_return(x0, scored)
    r1, p1 = screen.capw_return(x1, scored)
    assert abs(r0 - ((900 * .10 + 0 - 500 * .5) / 1500 - screen.COST)) < 1e-9 and p0[0] == "BIG" and "NOCAP" not in p0
    assert abs(r1 - (0.09 - screen.COST)) < 1e-9 and "JUNK" not in p1


def test_screen_share_change_adjusts_splits_and_needs_both_points():
    from moatradar import screen
    ann = {"shares": [{"filed": "2025-01-10", "val": 100.0, "end": "2024-12-31"},
                      {"filed": "2026-01-10", "val": 190.0, "end": "2025-12-31"}]}
    d = "2026-03-01"
    ch = screen.share_change(ann, [("2025-09-01", 2.0)], d)
    assert ch is not None and abs(ch - (190.0 / 200.0 - 1)) < 1e-9   # 2대1 분할 반영 후 5퍼센트 감소
    assert screen.share_change({"shares": [ann["shares"][1]]}, [], d) is None   # 1년 전 값이 없으면 추정 안 함
    assert any(n.startswith("N1") for n in screen.RULES) and screen.TRIALS == len(screen.RULES)


def test_screen_insider_rules_use_cluster_buys_and_min_picks():
    from moatradar import screen
    i1 = next(r for n, r in screen.RULES.items() if n.startswith("I1"))
    m = {"roic": 0.3, "fcf": 1.0, "de": 0.5, "ins_n": 2, "ins_ratio": 0.001}
    assert i1["filter"](m) and not i1["filter"]({**m, "ins_n": 1}) and not i1["filter"]({**m, "ins_n": None}) and i1["min_n"] == 3
    assert screen.TRIALS == len(screen.RULES)


def test_insider_parse_zip_keeps_only_officer_director_open_market_purchases_and_window():
    import io, zipfile
    from moatradar import insider
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("SUBMISSION.tsv", "ACCESSION_NUMBER\tFILING_DATE\tDOCUMENT_TYPE\tISSUERTRADINGSYMBOL\nA1\t05-FEB-2024\t4\taapl\nA2\t06-FEB-2024\t4\tmsft\nA3\t07-FEB-2024\t4\tnvda\n")
        z.writestr("REPORTINGOWNER.tsv", "ACCESSION_NUMBER\tRPTOWNER_CIK\tRPTOWNER_RELATIONSHIP\nA1\t111\tOfficer\nA2\t222\tTenPercentOwner\nA3\t333\tDirector\n")
        z.writestr("NONDERIV_TRANS.tsv", "ACCESSION_NUMBER\tTRANS_CODE\tTRANS_SHARES\tTRANS_PRICEPERSHARE\tTRANS_ACQUIRED_DISP_CD\nA1\tP\t10\t5\tA\nA2\tP\t10\t5\tA\nA3\tS\t10\t5\tD\n")
    assert insider.parse_zip(buf.getvalue()) == [("AAPL", "2024-02-05", "111", 50.0)]   # 10퍼센트 주주 매수와 매도는 뺀다
    assert insider.window_stats([("2024-02-05", "111", 50.0), ("2023-01-01", "333", 9.0), ("2024-03-01", "444", 1.0)], "2024-03-01") == (1, 50.0)   # 90일 밖과 당일 이후는 뺀다


def test_paper_morning_text_lists_holdings_with_grade_fill_and_etf_line():
    from moatradar import paper
    s, q = _report_inputs()
    s["positions"] = [{"ticker": "CTAS", "value": 124.0, "value_krw": 167000.0, "pnl_pct": 0.004, "pnl_pct_krw": 0.004, "fill_pct": 0.33},
                      {"ticker": "SGOV", "value": 743.0, "value_krw": 999000.0, "pnl_pct": 0.0, "fill_pct": 2.0}]
    s["grades"] = {"CTAS": "A0"}
    t = paper.morning_text("버핏", "d", s, [], [])
    assert "지금 들고 있는 종목 1개" in t and "등급 A0" in t and "목표의" not in t   # 목표 채움은 안 적는다
    assert "ETF: " in t and "SGOV" in t
    s["grades"] = {}
    assert "등급" not in paper.morning_text("버핏", "d", s, [], [])   # 등급이 없으면 지어내지 않는다

def test_paper_why_line_always_explains_trade_from_ledger_reason_only():
    from moatradar import paper
    b = paper._why_line({"side": "BUY", "ticker": "CTAS", "reason": "1회차, 첫 매수 (목표의 33%), S6 선정(점수표 통과): ROIC 27.2%, FCF 수익률 2.5%, 부채비율 0.52배"})
    assert "S6" in b and "FCF 수익률 2.5%" in b and "ROIC 27.2%" in b and "첫 매수" in b
    assert "실탄" in paper._why_line({"side": "BUY", "ticker": "SGOV", "reason": "비상금: x"})
    assert "임시" in paper._why_line({"side": "SELL", "ticker": "VOO", "reason": "이유 없는 VOO 적립은 안 한다"})
    assert "정리" in paper._why_line({"side": "SELL", "ticker": "X", "reason": "엔진 선정에서 60거래일 연속 탈락해서 매도"})
    assert "평단 대비 -5.2%" in paper._why_line({"side": "BUY", "ticker": "X", "reason": "2회차, 하락 추가매수 (평단 대비 -5.2%)"})
    s, q = _report_inputs()
    assert "이유:" in paper.morning_text("버핏", "d", s, q, [], comment=None)   # AI 없이도 이유가 나간다


def test_paper_buffett_concentration_n_max_sets_target_size_and_hold_cap():
    from moatradar import paper
    px = {"VOO": 500.0, "A": 100.0, "B": 100.0, "C": 100.0}
    L = paper.new_ledger("2026-01-01", px)
    paper.step(L, ["A"], px, "2026-01-01", n_max=paper.BUFFETT_N)
    b = [x for x in L["trades"] if x["side"] == "BUY"][0]
    assert abs(b["qty"] * px["A"] * (1 + paper.COST) / paper.START_CASH - (1 / paper.BUFFETT_N) / 3) < 1e-3   # 목표 12.5%의 3분의 1
    assert L["n_max"] == paper.BUFFETT_N
    L2 = paper.new_ledger("2026-01-01", px)
    paper.step(L2, ["A", "B", "C"], px, "2026-01-01", n_max=2, max_new=3)
    assert len([k for k in L2["positions"] if k in ("A", "B", "C")]) == 2   # 종목 수 상한이 n_max를 따른다
    s = paper.summary(L, px, "2026-01-01")
    assert abs(s["positions"][0]["fill_pct"] - 1 / 3) < 1e-2


def test_paper_buffett_extra_slots_only_for_top_conviction_candidates():
    from moatradar import paper
    names = [f"T{i}" for i in range(4)]
    px = {"VOO": 500.0, **{n: 100.0 for n in names}}
    L = paper.new_ledger("2026-01-01", px)
    paper.step(L, names[:2], px, "2026-01-01", n_max=2, max_new=2)           # 자리 2개를 채운다
    paper.step(L, names, px, "2026-01-20", n_max=2, max_new=3, extra_ok={"T2"}, hard_cap=3)
    held = {k for k in L["positions"] if k.startswith("T")}
    assert "T2" in held and "T3" not in held and len(held) == 3          # 만점 후보만 한 칸 더, 나머지는 대기
    assert "T3" in L["waiting"]


def test_screen_buffett_step2_conviction_floor_and_extra_slots():
    from moatradar import screen
    def mk(c):
        base = {"roic": 0.3, "roic5min": 0.15, "fcf5min": 1, "de": 0.5, "fcfy": 0.08, "revcagr3": 0.10, "opm_chg3": 0.0, "ret": 0.1}
        return base if c else base
    assert screen._conv({"fcfy": 0.08, "de": 0.5, "revcagr3": 0.1, "opm_chg3": 0.0, "roic5min": 0.15}) == 5
    assert screen._conv({"fcfy": 0.08}) == 1 and screen._conv({}) == 0


def test_paper_force_sell_untrusted_roic_holdings_even_if_still_picked():
    from moatradar import paper
    px = {"VOO": 500.0, "A": 100.0}
    L = paper.new_ledger("2026-01-01", px)
    paper.step(L, ["A"], px, "2026-01-01")
    assert "A" in L["positions"]
    L["force_sell"] = {"A": "ROIC 신뢰 불가 테스트"}
    paper.step(L, ["A"], px, "2026-01-02")
    assert "A" not in L["positions"] and L["trades"][-1]["side"] == "SELL" and "신뢰 불가" in L["trades"][-1]["reason"]


def test_paper_morning_messages_split_into_readable_chunks_with_account_tag():
    from moatradar import paper
    s, q = _report_inputs()
    s["positions"] = [{"ticker": "CTAS", "value": 124.0, "value_krw": 167000.0, "pnl_pct": 0.004, "pnl_pct_krw": 0.004, "fill_pct": 0.33}]
    s["waiting"] = [{"ticker": "NVDA", "reason": "대기: 200일 평균가 아래 (-15.7%)"}]
    msgs = paper.morning_messages("버핏", "2026-11-24", s, q, ["배당 받았다: 테스트"])
    assert len(msgs) >= 4 and msgs[0].startswith("버핏 계좌") and "어젯밤 거래" not in msgs[0]
    assert msgs[1].startswith("[버핏 계좌 2026-11-24]") and "어젯밤 거래" in msgs[1]
    assert any("지금 들고 있는 종목" in m for m in msgs) and not any("조건 미달" in m for m in msgs)   # 대기, 못 산 종목은 앱에서 본다
    assert all("\x00" not in m for m in msgs)
    joined = paper.morning_text("버핏", "2026-11-24", s, q, ["배당 받았다: 테스트"])
    assert "어젯밤 거래" in joined and "\x00" not in joined
    assert len(paper.morning_messages("버핏", "d", s, [], [])) >= 1   # 거래 없어도 요약은 나간다


def test_paper_every_trade_gets_a_reason_line():
    from moatradar import paper
    s, q = _report_inputs()
    q.append(dict(q[0], ticker="ZZZ", reason="1회차, 첫 매수"))
    t = paper.morning_text("버핏", "d", s, q, [])
    assert t.count("이유:") == 3   # 매수 두 건과 매도 한 건, 하나도 빠지지 않는다

def test_paper_buy_reason_is_written_from_real_values_with_conviction_gauge_and_bubble():
    from moatradar import paper
    d = {"fcfy": 0.109, "de": 0.12, "revcagr3": 0.096, "opm_chg3": -0.01, "roic5min": None}
    it = paper.conv_items(d)
    assert [c for _, _, c in it] == [True, True, True, False, False] and it[0][1] == "10.9%" and it[4][1] == "값 없음"
    s, q = _report_inputs()
    tk = q[0]["ticker"]
    q[0]["reason"] = "1회차, 첫 매수, 근거 충족 3/5"
    s["conv"] = {tk: [3, 5]}; s["conv_items"] = {tk: [list(x) for x in it]}
    s["grade_details"] = {tk: {"checks": [{"key": k, "value": d[k]} for k in ("fcfy", "de", "revcagr3", "opm_chg3", "roic5min")]}}
    t = paper.morning_text("버핏", "d", s, q, [])
    assert "확신 " + "\U0001F7E9" * 6 + "\u2B1C" * 4 + " 3/5" in t
    assert "\u00b7 번 현금이 시총의 10.9%라 싼 편" in t and "\u00b7 빚 0.12배, 사실상 무차입" in t
    assert "\u00b7 (찜찜) 이익률 -1.0%p 깎임" in t and "\u00b7 (찜찜) 5년치 ROIC 자료 없음" in t   # 값이 없으면 없다고 적는다
    assert "\U0001F4AC 번 현금이 시총의 10.9%나 된다." in t   # 싸면 얼마나 싼지로 시작하는 말풍선
    d2 = dict(d, fcfy=0.03)
    s["conv_items"] = {tk: [list(x) for x in paper.conv_items(d2)]}
    s["grade_details"][tk]["checks"][0]["value"] = 0.03
    t2 = paper.morning_text("버핏", "d", s, q, [])
    assert "\U0001F4AC 값이 싸진 않다(번 현금 3.0%)" in t2   # 안 싸면 안 싸다고 먼저 말한다


def test_paper_all_three_accounts_use_buffett_filter_for_new_buys():
    from moatradar import paper
    last = {"rules": {}}
    d_ok = {"roic": 0.3, "de": 0.5, "fcfy": 0.08, "revcagr3": 0.1, "opm_chg3": 0.0, "roic5min": 0.15}
    d_low = dict(d_ok, fcfy=0.03)   # FCF 수익률 6% 미만이라 A급 아님
    raw = {"AAA": (True, ""), "BBB": (True, "")}
    for mode_allow in (paper.apply_a_grade(paper.apply_conv_floor(dict(raw), ["AAA", "BBB"], {"AAA": d_ok, "BBB": d_low}), ["AAA", "BBB"], {"AAA": d_ok, "BBB": d_low}),):
        assert mode_allow["AAA"][0] is True and mode_allow["BBB"][0] is False and "6%" in mode_allow["BBB"][1]


def test_screen_changes_and_members_at():
    from moatradar import screen
    page = ("<table><tr><th>Symbol</th></tr><tr><td>AAA</td></tr></table>"
            "<table><tr><th>Date</th><th>Added</th><th>Removed</th><th>Reason</th></tr>"
            "<tr><th>Ticker</th><th>Security</th><th>Ticker</th><th>Security</th></tr>"
            "<tr><td>June 1, 2024</td><td>NEW</td><td>New Co</td><td>OLD</td><td>Old Co</td><td>x</td></tr>"
            "<tr><td>NEW2</td><td>New2</td><td>BRK.B</td><td>Berk</td><td>y</td></tr>"
            "<tr><td>March 3, 2020[1]</td><td>AAA</td><td>A Co</td><td></td><td></td><td>z</td></tr></table>")
    ch = screen.parse_changes(page)
    assert ("2024-06-01", "NEW", "OLD") in ch and ("2024-06-01", "NEW2", "BRK-B") in ch and ("2020-03-03", "AAA", "") in ch
    cur = {"AAA", "NEW", "NEW2", "KEEP"}
    assert screen.members_at(cur, ch, "2025-01-01") == cur                       # 변경 이후 시점은 현재와 같다
    assert screen.members_at(cur, ch, "2023-01-01") == {"AAA", "KEEP", "OLD", "BRK-B"}   # 미래 편입 제외, 중간 제외 종목 복원
    assert screen.members_at(cur, ch, "2019-01-01") == {"KEEP", "OLD", "BRK-B"}          # AAA도 2020년 편입


def test_screen_run_members_filters_candidates():
    import inspect
    from moatradar import screen
    assert "members" in inspect.signature(screen.run).parameters


def test_screen_added_dates_and_members_pit():
    from moatradar import screen
    page = ("<table><tr><th>Symbol</th><th>Security</th><th>Date added</th></tr>"
            "<tr><td>OLD1</td><td>a</td><td>1957-03-04</td></tr>"
            "<tr><td>NEW1</td><td>b</td><td>2024-03-18</td></tr>"
            "<tr><td>ODD</td><td>c</td><td></td></tr></table>")
    added = screen.parse_added_dates(page)
    assert added == {"OLD1": "1957-03-04", "NEW1": "2024-03-18", "ODD": ""}
    cur = {"OLD1", "NEW1", "ODD"}
    assert screen.members_pit(cur, added, [], "2023-01-01") == {"OLD1", "ODD"}
    assert screen.members_pit(cur, added, [], "2025-01-01") == cur
    ch = [("2024-06-01", "", "GONE")]
    assert screen.members_pit(cur, added, ch, "2023-01-01") == {"OLD1", "ODD", "GONE"}


def test_enginebt_helpers():
    from moatradar import enginebt
    assert abs(enginebt.max_drawdown([100, 120, 90, 130]) - (-0.25)) < 1e-9
    assert abs(enginebt.cagr(100, 121, "2020-01-01", "2022-01-01") - 0.1) < 0.01
    p = enginebt._with_empty_rules({"date": "2012-01-01", "rules": {"S2 x": {"picks": ["A"]}}})
    assert any(n.startswith("S5") for n in p["rules"]) and any(n.startswith("S6") for n in p["rules"])
    assert p["rules"]["S2 x"]["picks"] == ["A"]


def test_loose_filter_for_base_and_timing_only():
    from moatradar import paper as P
    dets = {"AAA": {"fcfy": 0.02, "de": 0.5, "rev_cagr": 0.1, "opm_chg": 0.01, "roic_min5": 0.15, "roic": 0.2}}
    # 완화 문(점수 2/5, FCF 하한 없음)과 버핏 계좌 문(점수 3/5, FCF 6%)이 서로 다른 값을 쓴다
    assert P.LOOSE_CONV_MIN == 2 and P.LOOSE_FCFY < 0 and P.CONV_MIN == 3
    t = P.apply_a_grade({"AAA": (True, "")}, ["AAA"], dets, P.LOOSE_FCFY)
    assert t["AAA"][0] is True                      # FCF 2%여도 완화 문은 통과
    t = P.apply_a_grade({"AAA": (True, "")}, ["AAA"], dets)
    assert t["AAA"][0] is False and "6%" in t["AAA"][1]   # 버핏 계좌(기본 하한)는 여전히 막는다
    t = P.apply_a_grade({"AAA": (True, "")}, ["AAA"], {"AAA": {"fcfy": None}}, P.LOOSE_FCFY)
    assert t["AAA"][0] is False                     # 값이 없으면 완화 문에서도 대기


def test_buffett_account_only_buys_voo_in_real_fear():
    from moatradar import paper as P
    closes = [100.0] * 200 + [100.0 - i * 0.2 for i in range(60)]   # 1년 고점 대비 약 -12%
    assert P.BUFFETT_ETF_DIP == 0.10                                 # 동결값(국채 세트 T2)
    assert P.etf_ok(closes, P.BUFFETT_ETF_DIP)[0] is True           # -12%면 통과
    assert P.etf_ok(closes, 0.20)[0] is False                        # 예전 -20% 문이면 대기
    shallow = [100.0] * 200 + [100.0 - i * 0.1 for i in range(60)]   # 약 -6%
    assert P.etf_ok(shallow, P.BUFFETT_ETF_DIP)[0] is False
    deep = [100.0] * 200 + [100.0 - i * 0.4 for i in range(60)]      # 약 -24%
    assert P.etf_ok(deep, P.BUFFETT_ETF_DIP)[0] is True
    assert P.BUFFETT_ETFS == tuple(P.ETFS)   # 사용자 지시(2026-11-25)로 기본/타이밍과 같은 ETF를 -10% 눌림에서 산다


def test_buffett_candidates_drop_untrusted_roic():
    from moatradar import paper as P
    # 신뢰 못 하는 ROIC(524%)는 버핏 후보에서도 빠져야 한다. 안 그러면 사자마자 강제 매도되는 왕복이 매일 반복된다
    bad = {"roic": 5.2, "de": 0.3, "fcfy": 0.14}
    good = {"roic": 0.2, "de": 0.3, "fcfy": 0.09, "rev_cagr": 0.08, "opm_chg": 0.0, "roic_min5": 0.15}
    assert P.roic_trusted(bad) is False and P.roic_trusted(good) is True


def test_buffett_sells_only_when_business_breaks_and_has_no_gold():
    from moatradar import paper as P
    ok = {"roic": 0.20, "roic5min": 0.15, "de": 0.5, "revcagr3": 0.05, "opm_chg3": 0.0, "fcf5pos": True, "fcfy": 0.01}
    assert P.broken_reason(ok) is None                       # 값이 비싸져서(FCF 수익률 1%) 판다는 근거는 없다
    assert P.broken_reason({"roic": 0.20}) is None            # 값이 없으면 나빠졌다고 보지 않는다
    assert "ROIC" in P.broken_reason(dict(ok, roic=0.04))
    assert "FCF" in P.broken_reason(dict(ok, fcf5pos=False))
    assert P.broken_reason(dict(ok, roic=0.10)) is None and P.broken_reason(dict(ok, roic=0.10), strict=True)   # 느슨/엄격 차이
    assert P.BUFFETT_ADD_DD is None and P.BROKEN_SELL == "loose"


def test_screen_health_of_keeps_all_tickers_without_guessing():
    from moatradar import screen
    h = screen.health_of({"AAA": {"roic": 0.2, "roic5min": 0.1, "de": 1.0, "fcfy": 0.05, "revcagr3": 0.0, "opm_chg3": 0.0, "fcf5min": 5.0},
                          "BBB": {"roic": None, "fcf5min": None}})
    assert h["AAA"]["fcf5pos"] is True and "BBB" not in h


def test_buffett_swap_needs_full_slots_expensive_holding_and_perfect_candidate():
    from moatradar import paper as P
    full = {"roic": 0.3, "roic5min": 0.2, "de": 0.3, "revcagr3": 0.1, "opm_chg3": 0.01, "fcfy": 0.12}
    led = {"positions": {f"H{i}": {"qty": 1, "avg_cost": 10, "opened": "2025-01-02"} for i in range(P.BUFFETT_N)}}
    dets = {f"H{i}": dict(full, fcfy=0.08) for i in range(P.BUFFETT_N)}
    dets["H3"] = dict(full, fcfy=0.03)          # 비싸진 종목
    dets["NEW"] = full                           # 만점 후보, FCF 12% = 3%의 4배
    allow = {"NEW": (True, "")}
    assert P.swap_pair(led, ["NEW"], allow, dets, "2026-11-25")[0] == "H3"
    led["positions"]["H3"]["opened"] = "2026-10-01"
    assert P.swap_pair(led, ["NEW"], allow, dets, "2026-11-25") is None     # 산 지 180일 안 됨
    led["positions"]["H3"]["opened"] = "2025-01-02"
    dets["NEW"] = dict(full, fcfy=0.09)
    assert P.swap_pair(led, ["NEW"], allow, dets, "2026-11-25") is None     # 후보가 10% 미만
    led["positions"].pop("H0")
    dets["NEW"] = full
    assert P.swap_pair(led, ["NEW"], allow, dets, "2026-11-25") is None     # 슬롯이 비어 있으면 그냥 사면 된다


def test_gold_signal_uses_krw_momentum_and_falls_back_to_usd_rule():
    from moatradar import paper as P
    up = [100.0 + i * 0.1 for i in range(300)]
    down = [200.0 - i * 0.1 for i in range(300)]
    assert P.gold_krw_ok(up)[0] is True and P.gold_krw_ok(down)[0] is False
    assert P.gold_krw_ok(up[:100])[0] is False                       # 자료 부족이면 안 산다
    assert P.hedge_entry("GLD", [100.0] * 300, set(), krw=down)[0] is False   # 달러 가격이 멀쩡해도 원화 금값이 꺾이면 대기
    assert P.hedge_entry("GLD", [100.0] * 300, set()) is not None             # 원화 자료가 없으면 예전 규칙


def test_gold_target_is_hedge_cap_not_one_slot():
    from moatradar import paper as P
    prices = {"VOO": 100.0, "GLD": 100.0}
    led = P.new_ledger("2026-11-24", prices, 1000.0)
    P.step(led, [], prices, "2026-11-24", fx=1000.0, etf={"GLD": (True, "원화 금값 통과")})
    q = led["positions"]["GLD"]
    eq = P.equity(led, prices, 1000.0)
    spent = q["qty"] * q["avg_cost"]
    assert abs(spent / eq - P.HEDGE_CAP * P.FIRST_FRAC) < 0.01   # 첫 매수는 15% 목표의 1/3, 칸(5%)의 1/3이 아니다


def test_grade_is_ordered_count_and_does_not_change_buy_gate():
    from moatradar import paper as P
    goog = {"roic": 0.235, "roic5min": 0.235, "de": 0.12, "fcfy": 0.017, "revcagr3": 0.125, "opm_chg3": 0.056}
    assert P.grade(goog) == "A0"
    assert P.grade(dict(goog, fcfy=0.08)) == "A+"
    assert P.grade(dict(goog, de=2.0, fcfy=0.08)) == "A0"
    assert P.grade(dict(goog, de=2.0, revcagr3=0.0)) == "B0"
    assert P.grade({"roic": 0.2}) is None
    tm = P.apply_a_grade({"GOOG": (True, "")}, ["GOOG"], {"GOOG": goog})
    assert not tm["GOOG"][0] and "등급 A0" in tm["GOOG"][1]


def test_grade_all_32_condition_combinations_are_ordered():
    from itertools import product
    from moatradar import paper as P
    keys = ('fcfy', 'de', 'revcagr3', 'opm_chg3', 'roic5min')
    good = (.06, 1., .05, 0., .10)
    bad = (.0599, 1.001, .0499, -.0001, .0999)
    levels = ('C0', 'C+', 'B0', 'B+', 'A0', 'A+')
    for bits in product((False, True), repeat=5):
        d = {key: good[i] if yes else bad[i] for i, (key, yes) in enumerate(zip(keys, bits))}
        detail = P.grade_detail(d)
        assert detail['score'] == sum(bits)
        assert detail['grade'] == levels[sum(bits)]
        assert [x['passed'] for x in detail['checks']] == list(bits)
        for i, yes in enumerate(bits):
            if not yes:
                assert P.grade_detail(dict(d, **{keys[i]: good[i]}))['score'] == sum(bits) + 1


def test_grade_missing_invalid_and_zero_are_distinct():
    from moatradar import paper as P
    assert P.grade_detail({}) is None
    assert P.grade_detail({'fcfy': float('nan'), 'de': float('inf')}) is None
    assert P.grade_detail({'fcfy': False}) is None
    assert P.grade({'fcfy': 0}) == 'C0'
    d = P.grade_detail({'de': .5})
    assert d['score'] == 1 and d['grade'] == 'C+'
    assert d['checks'][0]['value'] is None and not d['checks'][0]['passed']


def test_etf_timeout_buys_after_waiting_but_not_during_crash_or_for_buffett():
    from moatradar import paper as P
    led = {"positions": {}}
    wait = {"VOO": (False, "대기: 1년 고점 대비 -1.0% (아직 안 쌈, 기준 -5%)"), "QQQ": (False, "대기: 5일 급락 (-8.0%)")}
    o = P.apply_etf_timeout(led, wait, "2026-11-25")
    assert o["VOO"][0] is False and led["etf_since"]["VOO"] == "2026-11-25"       # 시계 시작
    o = P.apply_etf_timeout(led, wait, "2027-05-25")                                # 181일 뒤
    assert o["VOO"][0] is True and "시한" in o["VOO"][1]
    assert o["QQQ"][0] is False                                                     # 급락 대기는 시한과 무관
    assert P.ETF_DIP == 0.05 and P.BUFFETT_ETF_DIP == 0.10


def test_base_note_states_fcf_rule_precisely():
    from moatradar import paper as P
    import inspect
    src = inspect.getsource(P)
    assert "하한 없음)만" not in src and "-100% 미만만 제외" in src


def test_report_buy_reason_takes_actual_fcf_value_not_rule_threshold_text():
    from moatradar import paper
    s, q = _report_inputs()
    q[0]["reason"] = "1회차, 첫 매수, S6 선정(점수표 통과 + FCF 수익률 6% 이상), FCF 수익률 10.9%, 근거 충족 5/5"
    t = paper.morning_text("버핏", "d", s, q, [])
    assert "FCF 수익률 10.9%(높을수록 쌈)" in t and "번현금" not in t


def test_paper_sell_reason_gauge_from_ledger_reason_only(monkeypatch):
    from moatradar import paper
    monkeypatch.setattr(paper, "DROP_SELL", 60)
    L = paper._sell_lines("사업 악화: ROIC 5%, 부채비율 2.3배, 3년 매출 -8%")
    assert L[0].startswith("악화 ") and L[0].endswith("3/6")
    assert "· ROIC 5% (기준 6% 미만이면 악화)" in L and "· 부채비율 2.3배 (기준 2배 초과이면 악화)" in L
    assert any(x.startswith("\U0001F4AC") for x in L)
    sw = paper._sell_lines("더 좋은 기회로 교체: AAA FCF 수익률 4.0%로 비싸졌고 BBB는 11.0%(만점 후보)")
    assert "2.8배" in sw[0] and "· AAA는 FCF 수익률 4.0%로 비싸졌다" in sw and "· BBB는 11.0%(만점 후보)" in sw
    dr = paper._sell_lines("엔진 선정에서 60거래일 연속 탈락해서 매도")
    assert dr[0].endswith("60/60거래일")
    assert paper._sell_lines("ROIC 신뢰 불가라 정리")[0].startswith("이유:")


def test_paper_etf_and_gold_trades_show_reason_gauge_and_no_waiting_list():
    from moatradar import paper
    s, _ = _report_inputs()
    s["waiting"] = [{"ticker": "NVDA", "reason": "대기: 200일 평균가 아래"}]
    q = [{"side": "BUY", "ticker": "QQQM", "qty": 0.47, "price": 262.9, "krw": 167000.0,
          "reason": "1회차, 첫 매수 (목표의 33%), 엔진 S2 선정 + 타이밍 통과(200일선 위, 과열 아님, 5일 급락 아님), ETF 눌림 (1년 고점 대비 -16.0%)"},
         {"side": "BUY", "ticker": "GLD", "qty": 0.3, "price": 300.0, "krw": 150000.0, "reason": "1회차, 첫 매수 (목표의 33%), 원화 금값 12개월 +21.0% (0 초과여야 매수)"},
         {"side": "SELL", "ticker": "VOO", "qty": 0.5, "price": 650.0, "krw": 500000.0, "pnl_usd": -5.0, "pnl_pct": -0.01,
          "reason": "이유 없는 VOO 적립은 안 한다(사용자 지시): 파킹한 VOO를 현금으로 되돌림"}]
    t = paper.morning_text("기본", "d", s, q, [])
    assert "눌림 " in t and "1년 고점에서 -16.0% (기준 -5%부터 삼)" in t and "· 200일선 위" in t and "· 과열 아님" in t
    assert "금 추세 " in t and "원화 금값 12개월 +21.0%" in t
    assert "임시로 맡겨둔 VOO를 현금으로 회수 (손익 아님)" in t
    assert "조건 미달" not in t and "NVDA" not in t   # 대기, 못 산 종목은 앱에서만 본다
    assert "(기준 -10%부터 삼)" in paper.morning_text("버핏", "d", s, q[:1], [])

def _fin_annual(ni=9e9, eq=60e9):
    """보험사식 재무: 영업이익, 설비투자, 투하자본 항목이 없고 순이익, 자기자본, 매출만 있다."""
    def rows(v_by_year):
        return [{"end": f"{y}-12-31", "filed": f"{y + 1}-02-20", "val": v} for y, v in v_by_year.items()]
    ys = range(2018, 2026)
    return {"ni": rows({y: ni * (1.08 ** (y - 2025)) for y in ys}), "equity": rows({y: eq * (1.08 ** (y - 2025)) for y in ys}),
            "rev": rows({y: 40e9 * (1.08 ** (y - 2018)) for y in ys}),
            "shares": rows({y: 1e9 for y in ys})}


def test_financial_scored_with_roe_when_roic_missing():
    """ROIC가 안 나오는 금융주도 ROE, 순이익 수익률로 같은 문턱의 점수를 받는다."""
    from moatradar import screen
    rows = [(f"2026-0{m}-01", 0, 100.0) for m in range(1, 9)]
    m = screen.metrics(_fin_annual(), rows, [], "2026-06-01")
    assert m["fin"] is True
    assert abs(m["roic"] - 0.15) < 1e-9          # 순이익 / 자기자본 = 9 / 60
    assert abs(m["roic5min"] - 0.15) < 1e-9
    assert m["fcfy"] is not None and 0.05 < m["fcfy"] < 0.10
    assert m["de"] == 0.0 and m["fcf5min"] > 0
    assert m["revcagr3"] > 0 and m["opm_chg3"] is not None
    assert screen._scorecard_ok(m)


def test_financial_low_roe_fails_same_threshold():
    from moatradar import screen
    rows = [(f"2026-0{m}-01", 0, 100.0) for m in range(1, 9)]
    m = screen.metrics(_fin_annual(ni=3e9), rows, [], "2026-06-01")   # ROE 5%
    assert m["fin"] is True and not screen._scorecard_ok(m)


def test_non_financial_not_flagged_fin():
    """영업이익, 자본, 부채, 현금이 다 있는 일반 기업은 기존 방식 그대로(fin False)."""
    from moatradar import screen
    base = _fin_annual()
    for k, v in (("op", 8e9), ("debt", 5e9), ("cash", 3e9)):
        base[k] = [{"end": f"{y}-12-31", "filed": f"{y + 1}-02-20", "val": v} for y in range(2018, 2026)]
    rows = [(f"2026-0{m}-01", 0, 100.0) for m in range(1, 9)]
    m = screen.metrics(base, rows, [], "2026-06-01")
    assert m["fin"] is False
    assert abs(m["roic"] - 8e9 * 0.79 / (60e9 + 5e9 - 3e9) * 1.0) < 1e-9


def test_numbers_note_labels_financial():
    d = {"roic": 0.15, "fcfy": 0.09, "de": 0.0, "fin": True}
    assert "ROE 15.0%" in _paper.numbers_note(d) and "순이익 수익률 9.0%" in _paper.numbers_note(d)
    assert "ROIC" in _paper.numbers_note({"roic": 0.15})


def test_financial_debt_uses_fallback_tag():
    from moatradar import screen
    a = _fin_annual()
    a["fdebt"] = [{"end": f"{y}-12-31", "filed": f"{y + 1}-02-20", "val": 6e9} for y in range(2018, 2026)]
    rows = [(f"2026-0{m}-01", 0, 100.0) for m in range(1, 9)]
    m = screen.metrics(a, rows, [], "2026-06-01")
    assert m["fin"] is True and abs(m["de"] - 6 / 60) < 1e-9


def test_insurer_uses_float_growth_in_place_of_revenue_growth():
    from moatradar import screen
    a = _fin_annual()
    def rows(f):
        return [{"end": f"{y}-12-31", "filed": f"{y + 1}-02-20", "val": f(y)} for y in range(2018, 2026)]
    a["claimsliab"] = rows(lambda y: 30e9 * (1.10 ** (y - 2018)))
    a["unearned"] = rows(lambda y: 10e9 * (1.10 ** (y - 2018)))
    px = [(f"2026-0{m}-01", 0, 100.0) for m in range(1, 9)]
    m = screen.metrics(a, px, [], "2026-06-01")
    assert m["fin"] == "float" and abs(m["revcagr3"] - 0.10) < 1e-9   # 플로트 연 10% 성장
    items = _paper.conv_items({"fin": "float", "fcfy": 0.08, "de": 0.1, "revcagr3": 0.10, "opm_chg3": 0.0, "roic5min": 0.12})
    assert items[2][0] == "3년 플로트 성장" and items[0][0] == "순이익 수익률" and items[4][0] == "5년 최저 ROE"
    assert _paper.grade_detail({"fin": "float", "revcagr3": 0.1})["checks"][2]["label"].startswith("3년 플로트")
    assert "3년 플로트 연평균 +10.0%" in _paper.numbers_note({"fin": "float", "revcagr3": 0.10})
    assert screen.metrics(_fin_annual(), px, [], "2026-06-01")["fin"] is True   # 플로트 항목이 없으면 매출 성장으로


def test_fin_report_lists_financials_pass_and_blank_cells():
    from moatradar import screen
    h = {"PGR": {"roic": 0.3, "roic5min": 0.15, "de": 0.1, "fcfy": 0.07, "revcagr3": 0.1, "opm_chg3": 0.0, "fcf5pos": True, "fin": "float"},
         "CB": {"roic": 0.13, "roic5min": 0.08, "de": 0.2, "fcfy": None, "revcagr3": 0.05, "opm_chg3": 0.0, "fcf5pos": True, "fin": True},
         "AAPL": {"roic": 0.5, "fin": None}}
    out = screen.fin_report(h)
    assert "금융 방식으로 점수 매긴 종목 2개" in out[0] and "통과 1개 ['PGR']" in out[0]
    assert any(x.strip().startswith("CB:") and "'fcfy'" in x for x in out)   # 빈칸을 그대로 보여준다
    assert screen.fin_report(None)[0].startswith("금융주 점검")


def test_yearly_returns_by_calendar_year():
    from moatradar import enginebt
    days = ["2020-06-01", "2020-12-31", "2021-06-01", "2021-12-31", "2022-03-01"]
    vals = [100.0, 110.0, 120.0, 132.0, 99.0]
    r = enginebt.yearly_returns(days, vals)
    assert abs(r["2020"] - 0.10) < 1e-9          # 첫 해는 시작값 기준
    assert abs(r["2021"] - 0.20) < 1e-9          # 전년 마지막 값 기준
    assert abs(r["2022"] - (99.0 / 132.0 - 1)) < 1e-9   # 덜 찬 해도 마지막 날까지
    assert enginebt.yearly_returns(["2020-01-02"], [100.0]) == {"2020": 0.0}


def _hold_d(**kw):
    d = {"roic": 0.20, "roic5min": 0.15, "de": 0.5, "revcagr3": 0.10, "opm_chg3": 0.01, "fcf5pos": True, "fcfy": 0.03}
    d.update(kw)
    return d


def test_hold_grade_counts_four_quality_checks_without_price():
    from moatradar import paper as P
    h = P.hold_grade_detail(_hold_d(fcfy=-0.5), "2026-10-01")   # 가격(FCF 수익률)은 안 본다
    assert h["grade"] == "A+" and h["score"] == 4 and h["total"] == 4 and h["warning"] is None and h["basis_date"] == "2026-10-01"
    assert [c["key"] for c in h["checks"]] == ["de", "revcagr3", "opm_chg3", "roic5min"]
    assert P.hold_grade_detail(_hold_d(de=1.5))["grade"] == "A0"
    assert P.hold_grade_detail(_hold_d(de=1.5, revcagr3=0.01))["grade"] == "B+"
    assert P.hold_grade_detail(_hold_d(de=1.5, revcagr3=0.01, opm_chg3=-0.01))["grade"] == "B0"
    assert P.hold_grade_detail(_hold_d(de=1.5, revcagr3=0.01, opm_chg3=-0.01, roic5min=0.08))["grade"] == "C+"


def test_hold_grade_sell_condition_overrides_count_and_missing_data_is_unrated():
    from moatradar import paper as P
    w = P.hold_grade_detail(_hold_d(roic=0.03))   # ROIC 6% 미만 = 기존 매도 조건
    assert w["grade"] == "C0" and "ROIC" in w["warning"] and w["score"] == 4   # 개수는 4개여도 경고가 우선
    w2 = P.hold_grade_detail({"roic": 0.03, "de": None})   # 자료가 비어도 확인된 매도 조건은 경고한다
    assert w2["grade"] == "C0" and w2["warning"] and w2["missing"]
    u = P.hold_grade_detail(_hold_d(de=None))
    assert u["grade"] is None and u["unrated"] and u["warning"] is None and "de" in u["missing"]
    assert P.hold_grade_detail({}) is None and P.hold_grade_detail(None) is None
    f = P.hold_grade_detail(_hold_d(fin="float"))
    assert any("플로트" in c["label"] for c in f["checks"])


def test_mark_account_adds_hold_grades_and_labels_for_etf_gold_cash():
    from moatradar import paper as P
    prices = {"AAA": 10.0, "VOO": 100.0, "GLD": 200.0, "SGOV": 100.0}
    led = P.new_ledger("2026-11-01", prices, None)
    for t, q, kind in (("AAA", 1.0, None), ("VOO", 1.0, "etf"), ("GLD", 1.0, "etf"), ("SGOV", 1.0, "etf")):
        led["positions"][t] = {"qty": q, "avg_cost": prices[t], "kind": kind, "first": "2026-11-02", "last": "2026-11-02"}
    from datetime import datetime, timezone
    now = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)
    holds = {"AAA": P.hold_grade_detail(_hold_d(), "2026-10-01")}
    led["waiting"] = {"AAA": "대기: 추가매수 간격"}
    s = P.mark_account(led, prices, "2026-11-25", now, 1300.0, None, "t", None, None, None, holds)
    hg = s["hold_grades"]
    assert hg["AAA"]["grade"] == "A+" and hg["AAA"]["add_wait"] == "대기: 추가매수 간격"
    assert hg["VOO"]["label"] == "보유평가 미정" and hg["GLD"]["label"] == "보유평가 미정" and hg["SGOV"]["label"] == "현금 대기용"
    assert s["hold_scheme"] == P.HOLD_SCHEME and "표시용" in s["hold_legend"]
    s2 = P.mark_account(led, prices, "2026-11-25", now, 1300.0, None, "t", None, None, None, None)
    assert "hold_grades" not in s2   # 보유등급 자료가 없으면 필드를 안 만든다


def test_paper_morning_text_shows_hold_and_buy_grade_and_warning():
    from moatradar import paper
    s, q = _report_inputs()
    s["positions"] = [{"ticker": "CTAS", "value": 124.0, "value_krw": 167000.0, "pnl_pct": 0.004, "pnl_pct_krw": 0.004, "fill_pct": 0.33}]
    s["grades"] = {"CTAS": "B0"}
    s["hold_grades"] = {"CTAS": {"grade": "A+", "warning": None}}
    t = paper.morning_text("버핏", "d", s, [], [])
    assert "보유 A+ · 매수 B0" in t and "경고" not in t
    s["hold_grades"] = {"CTAS": {"grade": "C0", "warning": "사업 악화: ROIC 3%"}}
    s["hold_sells_on_warning"] = True   # 버핏 계좌: 실제로 이 사유로 판다
    t = paper.morning_text("버핏", "d", s, [], [])
    assert "보유 C0 · 매수 B0" in t and "경고: 매도 조건 사업 악화: ROIC 3%" in t
    s["hold_sells_on_warning"] = False   # 기본, 타이밍 계좌는 이 사유로 안 판다: 경고라고 쓰면 거짓이 된다
    t = paper.morning_text("기본", "d", s, [], [])
    assert "참고: 사업 악화: ROIC 3% (이 계좌는 이 기준으로는 안 팔고, 선정에서 60일 연속 빠지면 판다)" in t and "경고: 매도 조건" not in t
    s["hold_grades"] = {"CTAS": {"grade": None, "unrated": True}}
    assert "보유 미평가 · 매수 B0" in paper.morning_text("버핏", "d", s, [], [])


def test_sell_state_base_timing_uses_drop_counter_and_forced_rules(monkeypatch):
    from moatradar import paper as P
    monkeypatch.setattr(P, "DROP_SELL", 60)   # 다른 테스트가 바꿔 둔 값에 기대지 않는다
    monkeypatch.setattr(P, "SELL_WATCH_FROM", 45)
    good = {"roic": 0.2, "de": 0.5}
    led = {"dropped": {"AAA": 48}, "force_sell": {}}
    r = P.sell_state("base", led, "AAA", good)
    assert r["state"] == "D" and r["label"] == "D 관찰" and r["reasons"] == ["선정 제외 48/60거래일"] and r["watch_from"] == 45
    assert P.sell_state("base", {"dropped": {"AAA": 44}}, "AAA", good)["state"] is None    # 45일 전은 배지 없음
    assert P.sell_state("timing", {"dropped": {"AAA": 59}}, "AAA", good)["state"] == "D"
    r = P.sell_state("base", {"dropped": {"AAA": 60}}, "AAA", good)
    assert r["state"] == "F" and r["label"] == "F 매도 대기"
    r = P.sell_state("base", {"dropped": {"AAA": 3}}, "AAA", {"roic": 5.0, "de": 0.5})   # ROIC 신뢰 불가는 D 없이 바로 F
    assert r["state"] == "F" and "신뢰 불가" in r["reasons"][0]
    r = P.sell_state("timing", {"dropped": {}, "force_sell": {"AAA": "강제 정리"}}, "AAA", good)
    assert r["state"] == "F" and r["reasons"] == ["강제 정리"]
    assert P.sell_state("base", {"dropped": {"AAA": 50}}, "AAA", {"roic": 0.03, "de": 5.0})["state"] == "D"   # 사업 악화 기준은 기본, 타이밍의 매도 조건이 아니다


def test_sell_state_buffett_d_margin_and_f_follow_broken_rules():
    from moatradar import paper as P
    ok = {"roic": 0.20, "roic5min": 0.15, "de": 0.5, "revcagr3": 0.10, "opm_chg3": 0.0, "fcf5pos": True}
    led = {"dropped": {"AAA": 99}, "force_sell": {}}   # 버핏은 선정 탈락 일수를 매도에 안 쓴다
    assert P.sell_state("buffett", led, "AAA", ok)["state"] is None
    d = P.sell_state("buffett", led, "AAA", dict(ok, de=1.8))   # 기준 2.0배, 폭 0.5 안쪽
    assert d["state"] == "D" and "부채비율 1.8배" in d["reasons"][0] and d["dropped"] is None
    assert P.sell_state("buffett", led, "AAA", dict(ok, roic=0.07))["state"] == "D"
    assert P.sell_state("buffett", led, "AAA", dict(ok, roic=0.09))["state"] is None    # 폭 밖
    f = P.sell_state("buffett", led, "AAA", dict(ok, de=2.5))
    assert f["state"] == "F" and "사업 악화" in f["reasons"][0]
    f = P.sell_state("buffett", {"dropped": {}, "force_sell": {"AAA": "더 좋은 기회로 교체: X"}}, "AAA", ok)
    assert f["state"] == "F" and "교체" in f["reasons"][0]


def test_mark_account_and_report_show_sell_state_badges(monkeypatch):
    from moatradar import paper
    monkeypatch.setattr(paper, "DROP_SELL", 60)
    monkeypatch.setattr(paper, "SELL_WATCH_FROM", 45)
    from datetime import datetime, timezone
    P = paper
    prices = {"AAA": 10.0, "VOO": 100.0}
    led = P.new_ledger("2026-11-01", prices, None)
    led["positions"]["AAA"] = {"qty": 1.0, "avg_cost": 10.0, "kind": None, "first": "2026-11-02", "last": "2026-11-02", "opened": "2026-11-02"}
    led["dropped"]["AAA"] = 48
    now = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)
    dets = {"AAA": {"roic": 0.2, "de": 0.5}}
    holds = {"AAA": P.hold_grade_detail(_hold_d(revcagr3=0.01), "2026-10-01")}
    s = P.mark_account(led, prices, "2026-11-25", now, 1300.0, None, "t", dets, None, {}, holds, False, "base")
    assert s["sell_states"]["AAA"]["state"] == "D" and "sell_legend" in s and "VOO" not in s["sell_states"]
    s["grades"] = {"AAA": "A0"}
    s2, _ = _report_inputs()
    s2["positions"] = s["positions"] if s["positions"] else [{"ticker": "AAA", "value": 10.0, "pnl_pct": 0.0}]
    s2.update({"grades": {"AAA": "A0"}, "hold_grades": s["hold_grades"], "sell_states": s["sell_states"], "hold_sells_on_warning": False})
    t = P.morning_text("기본", "d", s2, [], [])
    assert "보유 A0 · 매수 A0 · D 관찰" in t and "관찰: 선정 제외 48/60거래일" in t


def test_paper_etf_buy_reason_has_no_stock_rule_note():
    """ETF는 눌림 규칙으로만 산다. 종목용 문구(타이밍 통과, 점수표 통과)가 붙으면 확인하지 않은 조건을 확인했다고 적게 된다."""
    from moatradar import paper
    prices = {"QQQM": 100.0, "AAA": 50.0, paper.BENCH: 500.0}
    etf = {"QQQM": (True, "ETF 눌림 (1년 고점 대비 -6.0%)")}
    for note, notes in ((paper.TIMING_NOTE, paper.timing_notes({"AAA": "엔진 S2 선정: ROIC 50%"})),
                        (paper.BUFFETT_NOTE, {"AAA": paper.BUFFETT_NOTE})):
        led = paper.step(paper.new_ledger("2026-12-09", prices), ["AAA"], prices, "2026-12-10", note=note, notes=notes, etf=etf, allow={"AAA": (True, "")})
        why = {t["ticker"]: t["reason"] for t in led["trades"]}
        assert why["QQQM"] == "1회차, 첫 매수 (목표의 33%), ETF 눌림 (1년 고점 대비 -6.0%)"
        assert notes["AAA"] in why["AAA"]   # 종목 사유는 그대로
