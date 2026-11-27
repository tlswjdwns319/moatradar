"""Display-only quote history, never modifies decisions or ledgers."""
import json
import math
import os
from datetime import date, timedelta, datetime, timezone
from zoneinfo import ZoneInfo
import urllib.request

from . import store


def intraday(ticker, opener=urllib.request.urlopen):
    from .execute import UA, SESSION
    market = "KR" if ticker.endswith((".KS", ".KQ")) else "US"
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=1d&interval=5m"
    with opener(urllib.request.Request(url, headers=UA), timeout=12) as response:
        r = json.load(response)["chart"]["result"][0]
    out = []
    for ts, px in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]):
        if type(px) in (float, int) and math.isfinite(px) and px > 0:
            t = datetime.fromtimestamp(ts, timezone.utc)
            out.append({"date": t.isoformat(), "price": px})
    return out[-100:]


def update(root, now, fetch, intraday_fetch=None):
    path = os.path.join(root, "stock_history.json")
    try:
        with open(path, encoding="utf-8") as f:
            old = json.load(f)
        symbols = old["symbols"] if old.get("version") == 1 and isinstance(old.get("symbols"), dict) else {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        symbols = {}
    previous = json.dumps(symbols, sort_keys=True)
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
            from .execute import SESSION
            local = now.astimezone(ZoneInfo(SESSION[market][0]))
            cutoff = local.date()
            if (local.hour, local.minute) < SESSION[market][2]:
                cutoff -= timedelta(days=1)
            valid = []
            for day, bar in sorted(rows.items()):
                dt = date.fromisoformat(day)
                px = bar[1]
                if dt <= cutoff and type(px) in (int, float) and math.isfinite(px) and px > 0:
                    valid.append({"date": day, "price": px})
            if valid:
                symbols[ticker] = {**symbols.get(ticker, {}), "currency": "KRW" if market == "KR" else "USD", "rows": valid[-1300:]}
        except Exception as exc:
            print("[stock_history]", ticker, type(exc).__name__)
        if intraday_fetch is not None and ticker in symbols:
            try:
                rows = intraday_fetch(ticker)
                good = [q for q in rows if datetime.fromisoformat(q["date"]) <= now and type(q["price"]) in (int, float) and math.isfinite(q["price"]) and q["price"] > 0]
                if good:
                    symbols[ticker]["intraday"] = good[-100:]
            except Exception as exc:
                print("[stock_intraday]", ticker, type(exc).__name__)
    if os.path.exists(path) and json.dumps(symbols, sort_keys=True) == previous:
        return symbols
    os.makedirs(root, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "symbols": symbols}, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)
    return symbols


if __name__ == "__main__":
    from .execute import yahoo_daily
    update(os.environ.get("AIROOT", "data/ai"), datetime.now(timezone.utc), lambda t: yahoo_daily(t, rng="5y"), intraday)
