"""Display-only quote history, never modifies decisions or ledgers."""
import json
import math
import os
from datetime import date, timedelta

from . import store


def update(root, now, fetch):
    path = os.path.join(root, "stock_history.json")
    try:
        with open(path, encoding="utf-8") as f:
            old = json.load(f)
        symbols = old["symbols"] if old.get("version") == 1 and isinstance(old.get("symbols"), dict) else {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        symbols = {}
    wanted = {"VOO"}
    for account in store.ACCOUNTS:
        wanted.update(store.load_ledger(root, account)["positions"])
    # Keep the previous good data on failure. Bound requests to held symbols.
    symbols = {k: v for k, v in symbols.items() if k in wanted}
    for ticker in sorted(wanted):
        try:
            rows = fetch(ticker)
            market = "KR" if ticker.endswith((".KS", ".KQ")) else "US"
            from .execute import session_open
            cutoff = now.date()
            if session_open(market, now):
                cutoff -= timedelta(days=1)
            valid = []
            for day, bar in sorted(rows.items()):
                dt = date.fromisoformat(day)
                px = bar[1]
                if dt <= cutoff and type(px) in (int, float) and math.isfinite(px) and px > 0:
                    valid.append({"date": day, "price": px})
            if valid:
                symbols[ticker] = {"currency": "KRW" if market == "KR" else "USD", "rows": valid[-1300:]}
        except Exception as exc:
            print("[stock_history]", ticker, type(exc).__name__)
    os.makedirs(root, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "symbols": symbols}, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)
    return symbols
