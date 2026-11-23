import copy
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from moatradar import paper as P


def quote(ts, price=100.0, bench=200.0):
    return {"ts": ts, "price": price, "bench_price": bench}


def test_every_held_quote_is_persisted_without_a_browser_and_sold_history_is_retained():
    old = {"SOLD": [quote("2026-11-23T16:00Z")]}
    snapshot = copy.deepcopy(old)
    out = P.record_position_history(old, {"AZO": {}, "MCK": {}},
                                    {"AZO": 3300.0, "MCK": 1050.0, "SOLD": 101.0, "VOO": 660.0},
                                    "2026-11-24T16:00Z")
    assert old == snapshot
    assert set(out) == {"AZO", "MCK", "VOO", "SOLD"}
    assert out["AZO"] == [quote("2026-11-24T16:00Z", 3300.0, 660.0)]
    assert out["MCK"] == [quote("2026-11-24T16:00Z", 1050.0, 660.0)]
    assert out["SOLD"] == old["SOLD"]


@pytest.mark.parametrize("bad", [None, 0, -1, float("nan"), float("inf"), True])
def test_missing_or_invalid_prices_never_stamp_held_fallbacks_as_new(bad):
    out = P.record_position_history({}, {"AZO": {"last_price": 3300.0}},
                                    {"AZO": bad, "VOO": 660.0}, "2026-11-24T16:00Z")
    assert "AZO" not in out
    assert out["VOO"][-1]["price"] == 660.0
    assert P.record_position_history({}, {"AZO": {}}, {"AZO": 3300.0}, "2026-11-24T16:00Z") == {}


def test_recovery_deduplicates_normalizes_time_and_never_replaces_persisted_or_future_quotes():
    seed = {"AZO": [quote("2026-11-24T01:00+09:00", 1), quote("2026-11-25T16:00Z", 9),
                    quote("bad", 5), quote("2026-11-23T16:01", 5)]}
    current = {"AZO": [quote("2026-11-23T16:00Z", 2)]}
    out = P.record_position_history(current, {"AZO": {}}, {"AZO": 3, "VOO": 200},
                                    "2026-11-23T17:00Z", seed)
    assert [q["price"] for q in out["AZO"]] == [2, 3]
    assert out["AZO"][0]["ts"] == "2026-11-23T16:00Z"
    repeat = P.record_position_history(out, {"AZO": {}}, {"AZO": 4, "VOO": 200}, "2026-11-23T17:00Z", seed)
    assert [q["price"] for q in repeat["AZO"]] == [2, 4]


def test_compaction_keeps_fixed_baseline_daily_close_and_recent_intraday_points():
    old = {"AZO": [quote("2026-11-01T15:09Z", 1), quote("2026-11-01T16:00Z", 2),
                   quote("2026-11-01T20:00Z", 3), quote("2026-11-23T16:00Z", 4),
                   quote("2026-11-23T17:00Z", 5)]}
    out = P.record_position_history(old, {}, {}, "2026-11-24T16:00Z")
    assert [q["price"] for q in out["AZO"]] == [1, 3, 4, 5]


def test_run_account_exports_persistent_series_and_raw_benchmark_metadata(tmp_path):
    prices = {"VOO": 660.0, "AZO": 3300.0, "MCK": 1050.0}
    today = "2026-11-24"
    ledger = P.step(P.new_ledger(today, prices, 1300.0), ["AZO", "MCK"], prices, today, fx=1300.0)
    paper = tmp_path / "paper"
    paper.mkdir()
    (paper / "l.json").write_text(json.dumps(ledger), encoding="utf-8")
    seed = {"version": 1, "position_history": {"AZO": [quote("2026-11-23T16:00Z", 3200.0, 650.0)]}}
    (paper / "position_history_seed.json").write_text(json.dumps(seed), encoding="utf-8")
    before = copy.deepcopy(ledger)
    for day in (24, 25):
        P._run_account(tmp_path, "test", "l.json", "s.json", "base", [], prices, {},
                       f"2026-11-{day}", datetime(2026, 11, day, 16, 0, tzinfo=timezone.utc),
                       1300.0, None, None, False, False)
    saved = json.loads((paper / "l.json").read_text())
    summary = json.loads((paper / "s.json").read_text())
    assert saved["position_history"] == summary["position_history"]
    assert [q["ts"] for q in summary["position_history"]["AZO"]] == [
        "2026-11-23T16:00Z", "2026-11-24T16:00Z", "2026-11-25T16:00Z"]
    assert len(summary["position_history"]["MCK"]) == 2
    assert saved["trades"] == before["trades"] and saved["cash_krw"] == before["cash_krw"]
    assert {t: p["qty"] for t, p in saved["positions"].items()} == {t: p["qty"] for t, p in before["positions"].items()}
    last = summary["history"][-1]
    assert last["bench_price"] == prices["VOO"] and last["bench_qty"] == P.bench_qty(saved)
    assert last["bench_div"] == 0.0


def test_recovery_file_contains_all_current_tickers_through_the_last_saved_run():
    path = Path(__file__).parents[1] / "data/paper/position_history_seed.json"
    payload = json.loads(path.read_text())
    assert len(payload["sources"]) == 12
    for ticker in ("AZO", "MCK", "PM", "CTAS", "TSCO", "SGOV", "VOO"):
        rows = payload["position_history"][ticker]
        assert len(rows) == 12 and rows[-1]["ts"] == "2026-11-23T22:20Z"
        assert all(P._positive_quote(row["price"]) and P._positive_quote(row["bench_price"]) for row in rows)


@pytest.mark.parametrize("success_after,pull_fails,expected", [(1, False, 0), (3, False, 0), (99, False, 1), (1, True, 1)])
def test_workflow_publish_retries_and_fails_visibly(tmp_path, success_after, pull_fails, expected):
    binary = tmp_path / "bin"
    binary.mkdir()
    git = binary / "git"
    git.write_text('''#!/usr/bin/env bash
if [ "$1" = pull ]; then [ "$PULL_FAIL" = 0 ]; exit $?; fi
if [ "$1" = push ]; then
 n=0; [ ! -f "$PUSH_COUNT" ] || n=$(cat "$PUSH_COUNT")
 n=$((n + 1)); echo "$n" > "$PUSH_COUNT"
 [ "$n" -ge "$SUCCESS_AFTER" ]; exit $?
fi
exit 0
''')
    git.chmod(0o755)
    sleep = binary / "sleep"
    sleep.write_text("#!/usr/bin/env bash\nexit 0\n")
    sleep.chmod(0o755)
    count = tmp_path / "count"
    env = {**os.environ, "PATH": str(binary) + os.pathsep + os.environ["PATH"], "PUSH_COUNT": str(count),
           "SUCCESS_AFTER": str(success_after), "PULL_FAIL": str(int(pull_fails))}
    script = Path(__file__).parents[1] / ".github/scripts/push-data.sh"
    result = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True, timeout=5)
    assert result.returncode == expected
    attempts = int(count.read_text()) if count.exists() else 0
    assert attempts == (0 if pull_fails else min(success_after, 4))
    if expected:
        assert "::error::Data push failed" in result.stderr
    else:
        assert int(count.read_text()) == success_after
