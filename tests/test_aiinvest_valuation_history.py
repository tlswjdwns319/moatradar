from datetime import datetime, timedelta, timezone
import json

from moatradar.aiinvest import ledger, store, valuation_history as V

NOW = datetime(2026, 11, 27, 3, 0, tzinfo=timezone.utc)


def seed(root):
    for a in ("gpt", "claude", "joint"):
        l = ledger.new_ledger(a)
        if a == "claude":
            l["cash_krw"] = 9_000_000
            l["positions"]["005930.KS"] = {
                "shares": 10, "avg_cost_krw": 100_000, "currency": "KRW", "market": "KR"
            }
        store.save_ledger(str(root), l)


def quote(now, missing=(), stale=False):
    def get(t):
        if t in missing:
            raise ValueError("missing")
        p = {"005930.KS": 110_000, "069500.KS": 50_000, "KRW=X": 1400, "VOO": 660}[t]
        if t == "VOO":
            ts = now - timedelta(days=2)
        elif stale and t.endswith(".KS"):
            ts = now - timedelta(days=1)
        else:
            ts = now - timedelta(minutes=2)
        return {"price": p, "time": ts}
    return get


def test_independent_snapshots_and_benchmark(tmp_path):
    seed(tmp_path)
    before = {p.name: p.read_bytes() for p in (tmp_path / "ledgers").glob("*.json")}
    first = V.snapshot(str(tmp_path), NOW, quote(NOW))
    assert first["accounts"]["claude"][0]["equity_krw"] == 10_100_000
    assert first["accounts"]["gpt"][0]["equity_krw"] == 10_000_000
    assert first["accounts"]["joint"][0]["voo_equity_krw"] == round(10_000_000 * 660 / V.REFERENCE_VOO)
    next_time = NOW + timedelta(minutes=15)
    second = V.snapshot(str(tmp_path), next_time, quote(next_time))
    assert len(second["accounts"]["claude"]) == 2
    assert second["accounts"]["claude"][1]["ts"] == next_time.isoformat()
    assert len(V.snapshot(str(tmp_path), next_time, quote(next_time))["accounts"]["claude"]) == 2
    assert before == {p.name: p.read_bytes() for p in (tmp_path / "ledgers").glob("*.json")}
    assert not (tmp_path / "summary.json").exists()
    assert not (tmp_path / "history.json").exists()


def test_missing_and_stale_quotes_are_not_fabricated(tmp_path):
    seed(tmp_path)
    result = V.snapshot(str(tmp_path), NOW, quote(NOW, missing=("005930.KS", "VOO", "KRW=X")))
    assert "claude" not in result["accounts"]
    assert "voo_equity_krw" not in result["accounts"]["gpt"][0]
    assert "equity_usd" not in result["accounts"]["gpt"][0]
    later = NOW + timedelta(minutes=15)
    result = V.snapshot(str(tmp_path), later, quote(later, stale=True))
    assert len(result["accounts"]["gpt"]) == 1
