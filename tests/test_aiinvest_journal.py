import json
from datetime import date

from moatradar.aiinvest import journal as J


def entry(**kw):
    e = {"entry_id": "h1", "account_id": "claude", "author": "claude", "kind": "hypothesis", "ticker": "AAA", "made_at": "2026-11-01",
         "baseline": {"ticker": "AAA", "date": "2026-11-01", "close": 100.0, "source_id": "s1"},
         "benchmark": {"ticker": "BBB", "date": "2026-11-01", "close": 200.0, "source_id": "s2"},
         "statement": "30일 안에 BBB보다 수익률이 높다", "expects": "outperform", "horizon_days": 30}
    e.update(kw)
    return e


def test_validate_requires_judgeable_hypothesis_and_baseline_in_evidence():
    assert J.validate_entry(entry()) == []
    assert J.validate_entry(entry(statement="좋아 보임"))
    assert J.validate_entry(entry(expects="maybe"))
    assert J.validate_entry(entry(horizon_days=1))
    assert J.validate_entry(entry(baseline={"ticker": "AAA", "date": "2026-11-01", "close": 0, "source_id": "s1"}))
    assert J.validate_entry(entry(), known={"s1"})                                  # benchmark source 없음
    assert J.validate_entry(entry(), known={"s1", "s2"}) == []
    p = entry(kind="passed", reason="유상증자 공시 확인 필요라 제외")
    del p["expects"], p["horizon_days"]
    assert J.validate_entry(p) == []
    assert J.validate_entry({**p, "reason": "짧음"})


def test_hypothesis_stays_open_until_horizon_then_scored_by_code():
    e = entry()
    a = {"2026-11-01": 100.0, "2026-11-10": 120.0, "2026-12-05": 90.0}
    b = {"2026-11-01": 200.0, "2026-11-10": 204.0, "2026-12-05": 210.0}
    mid = J.score_entry(e, a, b, date(2026, 11, 10))
    assert mid["status"] == "open" and mid["verdict"] == "pending" and mid["excess_pp"] == 18.0
    end = J.score_entry(e, a, b, date(2026, 12, 5))
    assert end["status"] == "scored" and end["verdict"] == "wrong" and end["as_of"] == "2026-12-05"      # 만기에는 만기일까지의 최신 종가
    assert J.score_entry(entry(expects="underperform"), a, b, date(2026, 12, 5))["verdict"] == "right"
    assert J.score_entry(e, {"2026-11-01": 100.0}, b, date(2026, 11, 10))["status"] == "no_data"        # 기준일 이후 데이터 없음
    assert J.score_entry(e, a, b, date(2026, 11, 3))["status"] == "no_data"                               # 5일 미만은 채점 안 함


def test_passed_separates_missed_opportunity_from_avoided_loss():
    p = entry(kind="passed", reason="유상증자 공시 확인 필요라 제외")
    a_up = {"2026-11-01": 100.0, "2026-11-20": 130.0}
    a_dn = {"2026-11-01": 100.0, "2026-11-20": 80.0}
    b = {"2026-11-01": 200.0, "2026-11-20": 202.0}
    assert J.score_entry(p, a_up, b, date(2026, 11, 20))["verdict"] == "missed"
    assert J.score_entry(p, a_dn, b, date(2026, 11, 20))["verdict"] == "avoided"
    assert J.score_entry(p, {"2026-11-01": 100.0, "2026-11-20": 101.0}, b, date(2026, 11, 20))["verdict"] == "neutral"


def test_report_from_files_uses_only_final_bars_and_reports_bad_files(tmp_path):
    ai, data = tmp_path / "ai", tmp_path / "data"
    (ai / "journal" / "claude").mkdir(parents=True)
    (ai / "journal" / "claude" / "h1.json").write_text(json.dumps(entry(horizon_days=10)), encoding="utf-8")
    (ai / "journal" / "claude" / "bad.json").write_text(json.dumps({"entry_id": "x"}), encoding="utf-8")

    def pack(day, tk, rows):
        d = data / "evidence" / day
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{tk}.json").write_text(json.dumps({"ticker": tk, "items": [{"kind": "market", "source_id": "s", "data": r} for r in rows]}), encoding="utf-8")
    pack("2026-11-20", "AAA", [{"last_date": "2026-11-12", "last_close": 150.0, "partial_bar_dropped": True}, {"last_date": "2026-11-20", "last_close": 999.0}])   # 두 번째는 중간 봉
    pack("2026-11-20", "BBB", [{"last_date": "2026-11-12", "last_close": 200.0, "partial_bar_dropped": False}])
    r = J.build_report(str(ai), str(data), date(2026, 11, 20))
    assert [x["entry_id"] for x in r["entries"]] == ["h1"] and r["entries"][0]["status"] == "scored" and r["entries"][0]["verdict"] == "right"
    assert r["entries"][0]["as_of"] == "2026-11-12" and r["rejected_files"][0]["file"].endswith("bad.json")
    assert r["calibration"]["claude"]["hypotheses"] == {"right": 1, "wrong": 0, "n": 1, "hit_rate": 1.0}


def test_tactical_cap_grows_only_with_proven_hit_rate():
    cal = lambda r, w: {"hypotheses": {"right": r, "wrong": w, "n": r + w, "hit_rate": round(r / (r + w), 3) if r + w else None}}
    assert J.tactical_cap(None) == J.CAP_NEW == 0.05                                  # 검증 전은 작게
    assert J.tactical_cap(cal(5, 2)) == 0.05                                          # 표본 7개는 부족
    assert J.tactical_cap(cal(7, 3)) == 0.25
    assert J.tactical_cap(cal(5, 5)) == 0.15
    assert J.tactical_cap(cal(4, 6)) == 0.08
    assert J.tactical_cap(cal(2, 8)) == 0.03                                          # 틀리면 판돈이 줄어든다


def test_entry_decisions_blocks_tactical_weight_above_cap():
    from moatradar.aiinvest import rules as R
    a = {"sleeves": {"tactical_weight": 0.15}, "status": "draft_unverified"}
    errs = R.entry_decisions(a, __import__("datetime").datetime(2026, 11, 27, tzinfo=__import__("datetime").timezone.utc), {}, tactical_cap=0.05)[1]
    assert any("적중률 연동 천장" in e for e in errs)
    errs = R.entry_decisions(a, __import__("datetime").datetime(2026, 11, 27, tzinfo=__import__("datetime").timezone.utc), {}, tactical_cap=0.25)[1]
    assert not any("적중률 연동 천장" in e for e in errs)
