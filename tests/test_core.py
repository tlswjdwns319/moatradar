"""��� �Ƚ�ó�� �׽�Ʈ�� ��¥ ������(SYNTHETIC)��. ���� ��ũ�� ��ġ�� �ƴϴ�."""
import json
from datetime import datetime

from moatradar.notify import KST

import pytest

from moatradar import edgar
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


# ---------- �Ľ� ----------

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
    assert b["put_call"] == "Put"  # ǲ�� ������ Ű�� �и���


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
    assert aggregate(rows, "2022-11-14")[0]["value_usd"] == 7000   # õ �޷� ���� ����
    assert aggregate(rows, "2023-02-14")[0]["value_usd"] == 7      # �޷� ����


def test_totals_mismatch_raises():
    meta = {"accession": "0000000000-24-000001", "form": "13F-HR", "filing_date": "2024-02-14",
            "acceptance": "2024-02-14T21:00:00Z", "report_date": "2023-12-31"}
    tbl = {"infotable.xml": info_xml([("A", "1", 10, 1, "SH", None, None)])}
    with pytest.raises(ParseError):
        parse_filing(meta, cover_xml("12-31-2023", entry=2, value=10), tbl)  # �ټ� ����ġ
    with pytest.raises(ParseError):
        parse_filing(meta, cover_xml("12-31-2023", entry=1, value=11), tbl)  # �򰡾� ����ġ
    ok = parse_filing(meta, cover_xml("12-31-2023", entry=1, value=10), tbl)
    assert ok["checks"] == {"entry_total_ok": True, "value_total_ok": True}


def test_amendment_without_type_raises():
    meta = {"accession": "x", "form": "13F-HR/A", "filing_date": "2024-05-15",
            "acceptance": "2024-05-15T20:00:00Z", "report_date": "2023-12-31"}
    with pytest.raises(ParseError):
        parse_filing(meta, cover_xml("12-31-2023"), {"i.xml": info_xml([("A", "1", 1, 1, "SH", None, None)])})


# ---------- ��ȭ ��� ----------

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
    cur = {pos_key(p): {**p, "first_public_at": "t1"} for p in [pos("A", "ALPHA", 400, 10400)]}  # 4��1 ���� ���
    assert "SPLIT_SUSPECT" in diff_holdings(prev, cur)[0]["flags"]


def test_real_buy_not_flagged_as_split():
    prev = {pos_key(p): {**p, "first_public_at": "t0"} for p in [pos("A", "ALPHA", 100, 10000)]}
    cur = {pos_key(p): {**p, "first_public_at": "t1"} for p in [pos("A", "ALPHA", 200, 20000)]}  # �ְ� �״�� �� �� �ż�
    assert diff_holdings(prev, cur)[0]["flags"] == []


def test_cusip_change_flagged():
    prev = {pos_key(p): {**p, "first_public_at": "t0"} for p in [pos("OLD", "ZETA HOLDINGS INC", 100, 1000)]}
    cur = {pos_key(p): {**p, "first_public_at": "t1"} for p in [pos("NEW", "Zeta Holdings, Inc.", 100, 1000)]}
    rows = diff_holdings(prev, cur)
    assert {r["action"] for r in rows} == {"NEW", "EXITED"}
    assert all("CUSIP_CHANGE_SUSPECT" in r["flags"] for r in rows)


# ---------- ���� ����(������ ����) ----------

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
    assert c[0]["observable_at"] == "2024-05-15T20:00:00Z"  # ������ �ð�(2��)�� �ƴ�
    assert not any(e["cusip"] == "A" for e in events)  # ��ȭ ���� ������ �̺�Ʈ �ƴ�
    assert warnings == []


def test_event_revised_later_when_prev_quarter_late_disclosure():
    # ���� �б⿡ ��� ó���� �ִ� ������ �̹� �б⿣ ���� -> �� ������ �ű�ó�� ����, ���߿� ������ ���� ������ Ȯ��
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
    assert before[pos_key(q4["positions"][0])]["shares"] == 100  # �������� ������ �ջ���� �� ����


def test_new_holdings_identical_line_raises():
    q4 = filing("q4", "2023-12-31", "2024-02-14T21:00:00Z", [pos("A", "ALPHA", 100, 1000)])
    a = filing("a", "2023-12-31", "2024-03-01T20:00:00Z", [pos("A", "ALPHA", 100, 1000)], form="13F-HR/A", amend="NEW_HOLDINGS")
    with pytest.raises(HoldingsError):
        visible_holdings([q4, a], "2024-03-01T20:00:00Z")


def test_gap_quarter_skipped_with_warning():
    q1 = filing("q1", "2023-03-31", "2023-05-15T21:00:00Z", [pos("A", "ALPHA", 100, 1000)])
    q3 = filing("q3", "2023-09-30", "2023-11-14T21:00:00Z", [pos("A", "ALPHA", 200, 2000)])
    events, warnings = build_events([q1, q3])
    assert events == [] and any("����" in w for w in warnings)


# ---------- ���� ��ü �帧(��¥ EDGAR) ----------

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
            raise edgar.FetchError(f"���� URL {url}")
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
        "0000000000-13-000003": ("", ""),  # 2013-06-30 ���� ���غб�� �ƿ� �������� ����
    }
    getter = fake_edgar(listing, docs)
    new = collect(tmp_path, getter=getter)
    assert [r["accession"] for r in new] == ["0000000000-23-000001", "0000000000-24-000002"]
    assert collect(tmp_path, getter=getter) == []  # �� ��° ������ �� ���� ����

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
    assert list(tmp_path.glob("filings/*.json")) == []  # ���� �� �ƹ��͵� ���� �� ��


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


# ---------- AI �ؼ��� ������ ----------

def test_gauge_shape():
    from moatradar.notify import gauge
    assert gauge(0.0) == "[-----" + "-----]"
    assert gauge(1.0) == "[-----#####]"
    assert gauge(-1.0) == "[#####-----]"
    assert gauge(5.0) == "[-----#####]"  # 100�ۼ�Ʈ ������ ���� �� ä�� ����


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
    assert ai.comment(facts, opener_factory("ALPHA 12.0 �ۼ�Ʈ�� �÷ȳ� ���̾� �̰� �� �����ϴ�")) is not None
    assert ai.comment(facts, opener_factory("ALPHA 99 �ۼ�Ʈ�� �÷ȳ� ���̾� �̰� �� �����ϴ�")) is None  # �Է¿� ���� ����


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


# ---------- �˸� ����(SYNTHETIC ������) ----------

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
    assert "13F ��� 2026-11-23" in out and "ALPHA +50.0%" in out and "BETA -90.0%" in out
    assert "DELTA" not in out.split("����")[0]  # �ǽ� ���� �󼼿� �� ����
    assert "�ǽ� 1��" in out
    assert bar(0.5).count("\U0001F7E9") == 5 and bar(-0.9).count("\U0001F7E5") == 9


def test_format_heartbeat_and_silent_flag(monkeypatch):
    from moatradar import notify
    f = {"acceptance": "2026-11-16T21:00:04Z", "period": "2026-09-30"}
    out = notify.format_heartbeat([f], [_ev("A", "NEW", 0, 1, None, flags=["SPLIT_SUSPECT"])],
                                  now=datetime(2026, 11, 23, 8, 0, tzinfo=KST))
    assert "����" in out and "�ǽ� �̺�Ʈ 1��" in out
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
        return R({"candidates": [{"content": {"parts": [{"text": "ALPHA �̰� �� ���� ��� ���̾� �ѹ� ����"}]}}]})
    assert ai.comment("ALPHA NEW", opener) == "ALPHA �̰� �� ���� ��� ���̾� �ѹ� ����"
    assert any("gemini-flash-latest:generateContent" in c for c in calls)
    assert not any("gemini-3.1-pro-preview" in c for c in calls)  # ��Ͽ� ���� ���� �� �θ�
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
        def read(s): return json.dumps({"candidates": [{"content": {"parts": [{"text": "ALPHA �̰� �� ������ ���̳� ���̾�"}]}}]}).encode()

    def opener(req, timeout=0):
        seen.append(req.full_url)
        if "/bad:" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 429, "quota", {}, None)
        return R()
    assert ai.comment("ALPHA", opener) == "ALPHA �̰� �� ������ ���̳� ���̾�"
    assert ai.comment("ALPHA", opener) == "ALPHA �̰� �� ������ ���̳� ���̾�"
    assert sum("/bad:" in u for u in seen) == 1  # �� ��° ȣ����ʹ� bad�� �ǳʶ�
    ai._state["order"] = None


def test_ai_number_check_ignores_leading_zero_and_commas():
    from moatradar import ai
    assert ai._nums("2026-09-30 1,000��") >= {"9", "30", "1000"}
    assert ai._nums("9��") <= ai._nums("���غб� 2026-09-30")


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

    good = "ALPHA �̰� �� ���� ��� ���̾� �ѹ� ����"
    leak = {"candidates": [{"content": {"parts": [{"text": "�� ���̾� �̰� �� ���� ��� Let's stick strictly"}]}}]}
    cut = {"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": good}]}}]}
    thought = {"candidates": [{"content": {"parts": [{"text": "thinking in english here", "thought": True}, {"text": good}]}}]}
    assert ai.comment("ALPHA NEW", op(leak)) is None
    ai._state["order"] = ["m1"]
    assert ai.comment("ALPHA NEW", op(cut)) is None
    ai._state["order"] = ["m1"]
    assert ai.comment("ALPHA NEW", op(thought)) == good
    ai._state["order"] = None


def test_korean_names_and_fallback():
    from moatradar.names import ko_name
    assert ko_name("LENNAR CORP") == "����"
    assert ko_name("CAPITAL ONE FINL CORP") == "ĳ��Ż�� ���̳���"
    assert ko_name("BENDING SPOONS SPA") == "������Ǭ��"
    assert ko_name("ZZZ UNKNOWN INC") == "ZZZ UNKNOWN INC"  # ��Ͽ� ������ ���� ����


def test_fallback_comment_always_present_and_numberless():
    from moatradar.notify import fallback_comment
    for act, pct in (("INCREASED", 0.9), ("INCREASED", 0.1), ("DECREASED", -0.7), ("DECREASED", -0.1), ("NEW", None), ("EXITED", None)):
        for r in range(3):
            t = fallback_comment(_ev("LENNAR CORP", act, 10, 20, pct), r)
            assert "����" in t and not any(ch.isdigit() for ch in t)


# ---------- ���׽�Ʈ(SYNTHETIC ������) ----------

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
    # 2026-01-08(��) 21:00Z ���� -> ������ ���� ����, ���� �ŷ���(01-09)����
    i = entry_index(dates, "2026-01-08T21:00:04Z")
    assert dates[i] == "2026-01-09"
    # �ݿ��� ���� ������ ������ ����
    i = entry_index(dates, "2026-01-09T21:00:04Z")
    assert dates[i] == "2026-01-12"
    # UTC ���� ������ �̱� ���� �����̶� ������ ����
    assert et_date("2026-01-09T01:30:00Z").isoformat() == "2026-01-08"


def test_backtest_forward_return_and_not_yet():
    from moatradar.backtest import forward_return
    s = _series(n=40)
    st, r, entry = forward_return(s, "2026-01-08T21:00:04Z", 21)
    assert st == "OK" and entry == "2026-01-09"
    i = [d for d, _ in s].index(entry)
    assert abs(r - (s[i + 21][1] / s[i][1] - 1)) < 1e-12
    st, r, _ = forward_return(s, "2026-01-08T21:00:04Z", 126)
    assert st == "NOT_YET" and r is None  # ���� �� ���� ������ �������� ����


def test_backtest_run_counts_skips_and_excess():
    from moatradar.backtest import run_backtest, summarize
    ev = lambda cusip, act, flags="": {"observable_at": "2026-01-08T21:00:04Z", "cusip": cusip, "name": "X", "action": act, "flags": flags, "put_call": ""}
    events = [ev("A", "INCREASED"), ev("B", "INCREASED"), ev("C", "DECREASED", "SPLIT_SUSPECT"), ev("D", "NEW")]
    tickers = {"A": "AAA", "B": None, "D": "DDD"}
    prices = {"SPY": _series(step=0.5), "AAA": _series(step=1.0)}  # DDD ���� ����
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
    # ���� ������ �̺�Ʈ�� �� ǥ������ ���δ�
    rows = [{"observable_at": f"2024-0{m}-10T21:00:00Z", "excess": 0.05 + 0.01 * k} for m in range(1, 9) for k in range(3)]
    st = cluster_stats(rows)
    assert st["clusters"] == 8 and st["events"] == 24 and st["mean"] > 0
    assert cluster_stats(rows[:6])["mean"] is None  # ������ ���ڶ�� �����Ұ�
    ev = [{"observable_at": r["observable_at"], "action": "NEW", "horizon": 21, "excess": r["excess"],
           "pct_change": None, "dd252": None, "weight": 0.02} for r in rows]
    res = {x["rule"][:2]: x for x in evaluate(ev)}
    assert res["R3"]["verdict"] in ("PASS", "FAIL")


def test_backtest_drawdown_uses_only_past_prices():
    from moatradar.backtest import drawdown_252
    s = _series(n=200, p0=100.0, step=1.0)
    d = drawdown_252(s, "2026-06-01T21:00:00Z")
    assert d == 0.0  # ��� ������ �ð迭�̸� ���� 0
    s2 = [(dt, p) for dt, p in s]
    s2[-1] = (s2[-1][0], 1.0)  # �� �� �޶��� ������ ���Ķ� ���� ����� ��
    assert drawdown_252(s2, "2026-06-01T21:00:00Z") == d


# ---------- �繫 ��ǥ(SYNTHETIC ������) ----------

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
    # 2024-06 �������� 2024�� ���(2025-02 ����)�� ���� �� ����
    f = features(annual, "2024-06-10T21:00:00Z")
    assert abs(f["roic"] - 100 * 0.79 / (400 + 200 - 100)) < 1e-12 and abs(f["de"] - 0.5) < 1e-12
    assert f["fcf"] is None  # �������� ���� ������ �������� ����
    f2 = features(annual, "2025-06-10T21:00:00Z")
    assert abs(f2["roic"] - 500 * 0.79 / (900 + 100 - 50)) < 1e-12
    assert pick(annual["op"], "2024-02-20") is None  # ���� ������ �� ����(������ ������)


def test_fundamentals_extract_annual_filters_form_and_period():
    from moatradar.fundamentals import extract_annual
    j = {"facts": {"us-gaap": {"OperatingIncomeLoss": {"units": {"USD": [
        {"start": "2024-01-01", "end": "2024-12-31", "filed": "2025-02-20", "val": 5, "form": "10-K", "fp": "FY"},
        {"end": "2024-09-30", "filed": "2024-11-01", "val": 3, "form": "10-Q", "fp": "Q3"}]}}}}}
    out = extract_annual(j)
    assert len(out["op"]) == 1 and out["op"][0]["val"] == 5


# ---- ��ũ���� ----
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
    # 2020-04-01 ���� 4��1 ����: ���� ��� �ֽ� 10�� -> ���� ���� 40��, ���� 25 -> ���� 1000, FCF 50 -> 5%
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
    name = "S1 ǰ��(ROIC 12%+, FCF ����, ��ä���� 1�� ����) �� FCF ���ͷ� ���� 20"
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
    assert screen.history(ann, "2021-01-01")["revcagr3"] is None  # 2021-02 ���ô� ���� ��


def test_screen_buffett_holds_until_fail_and_fills_with_bench():
    from moatradar import screen
    good = {"roic": 0.2, "roic5min": 0.15, "fcf5min": 1.0, "de": 0.5, "revcagr3": 0.05, "opm_chg3": 0.0, "fcfy": 0.08}
    scored = {"A": {**good, "ret": 0.10}, "B": {**good, "fcfy": 0.03, "ret": 0.50}}  # B�� �� �μ� �� ���
    hold, ret = screen.buffett_step([], scored, 0.02)
    assert set(hold) == {"A", "__SPY__"}
    expect = 0.125 * 1.10 + (0.875 - screen.COST / 2 / 8) * 1.02 - 1
    assert abs(ret - expect) < 1e-12
    # A�� ����ǥ���� Ż���ϸ� �Ǵ�. ���� �ʾ��� ��(0.03) Ż�� ������ �ƴ϶� ��� ����
    scored2 = {"A": {**good, "fcfy": 0.03, "ret": 0.0}}
    assert "A" in screen.buffett_step(hold, scored2, 0.0)[0]
    scored3 = {"A": {**good, "roic": 0.05, "ret": 0.0}}
    assert set(screen.buffett_step(hold, scored3, 0.0)[0]) == {"__SPY__"}

