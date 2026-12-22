"""거장 심사(moatradar/panel.py): 답 검증, 기권, 기록 중복 방지, 채점, 매매와의 분리."""
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from moatradar import panel as N

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 26, 3, tzinfo=timezone.utc)
OK = {"signal": "bullish", "confidence": 80, "reason": "돈을 꾸준히 잘 버는 튼튼한 회사다"}


def _ans(*rows):
    return json.dumps([{**OK, **r} for r in rows], ensure_ascii=False)


def test_parse_keeps_valid_and_drops_unsafe_answers():
    text = _ans({"ticker": "AAA"}, {"ticker": "BBB", "reason": "이익이 30퍼센트나 늘어난 회사다"}, {"ticker": "CCC", "signal": "buy"},
                {"ticker": "DDD", "confidence": 140}, {"ticker": "ZZZ"}, {"ticker": "EEE", "reason": "<b>돈을 꾸준히 버는 회사다</b>"},
                {"ticker": "FFF"}, {"ticker": "FFF", "signal": "bearish"})
    assert N.parse("```json\n" + text + "\n```", {"AAA", "BBB", "CCC", "DDD", "EEE", "FFF"}) == {"AAA": OK}
    with pytest.raises(ValueError):
        N.parse("모르겠다", {"AAA"})


def test_one_investor_failing_is_abstain_not_neutral():
    def asker(prompt, tickers):
        return ({}, None) if "멍거" in prompt else ({"AAA": OK}, "m")
    s = N.run({"AAA": "[AAA] 표"}, ["BBB"], {}, NOW, asker)["symbols"]["AAA"]
    assert "munger" not in s["views"] and s["tally"] == {"bullish": 4, "neutral": 0, "bearish": 0, "abstain": 1, "split": False}


def test_all_failing_raises_so_previous_file_is_kept():
    with pytest.raises(RuntimeError):
        N.run({"AAA": "표"}, [], {}, NOW, lambda p, t: ({}, None))


def test_views_logged_once_per_month():
    a = lambda p, t: ({"AAA": OK}, "m")
    one = N.run({"AAA": "표"}, [], {}, NOW, a)
    assert len(one["log"]) == 5
    assert len(N.run({"AAA": "표"}, [], one, NOW.replace(day=30), a)["log"]) == 5
    assert len(N.run({"AAA": "표"}, [], one, datetime(2027, 1, 2, tzinfo=timezone.utc), a)["log"]) == 10


def test_grading_waits_for_horizon_and_compares_with_voo():
    log = [{"date": "2026-01-05", "who": w, "ticker": "AAA", "signal": s, "confidence": 80, "excess": None}
           for w, s in (("druckenmiller", "bullish"), ("graham", "bearish"))]
    px = {"AAA": [("2026-01-05", 100.0, 1), ("2026-07-07", 120.0, 1), ("2026-12-26", 300.0, 1)], "VOO": [("2026-01-05", 100.0, 1), ("2026-07-07", 110.0, 1), ("2026-12-26", 111.0, 1)]}
    N.grade(log, "2026-12-26", px.get)
    assert log[0]["excess"] == pytest.approx(0.10) and log[1]["excess"] is None   # 만기일 가격으로 채점하고, 일 년 안 된 건 안 건드린다
    c = N.scorecard(log)
    assert c["druckenmiller"] == {"graded": 1, "hits": 1, "pending": 0} and c["graham"]["pending"] == 1
    log2 = [{**log[0], "excess": None}]
    assert N.grade(log2, "2026-12-26", lambda t: None)[0]["excess"] is None


def test_yearly_never_uses_filings_after_the_date():
    a = {"rev": [{"end": "2024-12-31", "filed": "2025-02-01", "val": 1e9}, {"end": "2025-12-31", "filed": "2026-02-01", "val": 2e9}]}
    assert [y["rev"] for y in N.yearly(a, "2025-06-01")] == [1e9]
    assert N.yearly(a, "2026-06-01")[-1]["fcf"] is None


def test_render_marks_missing_values_instead_of_guessing():
    t = N.render("AAA", {"mcap": 30e9, "roic": None}, [{"end": "2025-12-31", "rev": 1e9, "op": None, "ni": 2e9, "fcf": None}])
    assert "15.0배" in t and "자료 없음" in t and "None" not in t


def test_held_tickers_are_companies_only():
    got = N.held_tickers(ROOT / "data" / "paper")
    assert not {"VOO", "QQQM", "SGOV", "BRK-B", "GLD"} & set(got)


def test_trading_code_never_reads_the_panel():
    files = [p for p in (ROOT / "moatradar").rglob("*.py") if p.name not in ("panel.py", "__main__.py")]
    assert not [p.name for p in files if re.search(r"import .*\bpanel\b|panel\.json", p.read_text(encoding="utf-8"))]


def test_rerun_asks_only_the_missing_investor_and_keeps_others():
    first = N.run({"AAA": "표"}, [], {}, NOW, lambda p, t: ({}, None) if "멍거" in p else ({"AAA": OK}, "m"))
    asked = []

    def again(prompt, tickers):
        asked.append(prompt)
        return {"AAA": OK}, "m"
    out = N.run({"AAA": "표"}, [], first, NOW, again)
    assert len(asked) == 1 and "멍거" in asked[0]
    assert out["symbols"]["AAA"]["tally"]["abstain"] == 0 and len(out["log"]) == 5


def test_old_view_expires_and_kept_view_is_not_logged_as_new():
    first = N.run({"AAA": "표"}, [], {}, NOW, lambda p, t: ({"AAA": OK}, "m"))
    fail = lambda p, t: ({}, None)
    kept = N.run({"AAA": "표"}, [], first, datetime(2027, 1, 9, tzinfo=timezone.utc), fail)
    assert len(kept["symbols"]["AAA"]["views"]) == 5 and len(kept["log"]) == 5
    with pytest.raises(RuntimeError):
        N.run({"AAA": "표"}, [], first, datetime(2027, 3, 1, tzinfo=timezone.utc), fail)


def test_ask_drops_models_without_quota_and_retries_busy_ones(monkeypatch):
    import io
    import urllib.error
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setitem(N.ai._state, "order", ["pro", "flash"])
    calls = []

    class R(io.BytesIO):
        pass

    def opener(req, timeout):
        m = req.full_url.split("/")[-1].split(":")[0]
        calls.append(m)
        if m == "pro" or calls.count("flash") < 3:
            raise urllib.error.HTTPError(req.full_url, 429 if m == "pro" else 503, "", {}, None)
        return R(json.dumps({"candidates": [{"content": {"parts": [{"text": _ans({"ticker": "AAA"})}]}}]}).encode())
    assert N.ask("p", {"AAA"}, opener, lambda s: None) == ({"AAA": OK}, "flash")
    assert calls == ["pro", "flash", "flash", "flash"] and N.ai._state["order"] == ["flash"]
