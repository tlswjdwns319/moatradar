import json
from datetime import datetime, timezone
from moatradar.aiinvest import stock_history, store


def test_display_history_uses_real_prices_and_excludes_open_session(tmp_path):
    root = str(tmp_path)
    led = store.load_ledger(root, "claude")
    led["positions"]["267260.KS"] = {"shares": 1}
    store.save_ledger(root, led)
    before = (tmp_path / "ledgers" / "claude.json").read_bytes()
    now = datetime(2026, 11, 27, 1, tzinfo=timezone.utc)
    def fetch(ticker):
        return {"2026-11-25": (100, 101), "2026-11-26": (101, 102), "2026-11-27": (102, 103)}
    result = stock_history.update(root, now, fetch)
    assert [q["price"] for q in result["267260.KS"]["rows"]] == [101, 102]
    assert (tmp_path / "ledgers" / "claude.json").read_bytes() == before
    def failed(ticker):
        raise OSError("offline")
    assert stock_history.update(root, now, failed) == result
    assert json.loads((tmp_path / "stock_history.json").read_text())["version"] == 1
