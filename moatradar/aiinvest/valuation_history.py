"""Read-only ledger valuation snapshots, separate from orders and daily history."""
import json
import math
import os
from datetime import datetime, timedelta, timezone

from . import execute, store, ledger

REFERENCE_KRW = 10_000_000
REFERENCE_VOO = 662.419921875
REFERENCE_FX = 1343.02001953125
REFERENCE_TS = datetime(2026, 11, 23, 15, 9, tzinfo=timezone.utc)


def positive(v):
    return type(v) in (int, float) and math.isfinite(v) and v > 0


def snapshot(root, now, quote=execute.yahoo_quote):
    """Record observed values, never reconstruct past holdings or mutate ledgers.

    Closed-market marks use last observed quote with its original timestamp.
    Open-market marks must be fresh; incomplete accounts are not plotted.
    """
    path = os.path.join(root, "account_valuations.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            out = json.load(f)
        if out.get("version") != 1 or not isinstance(out.get("accounts"), dict):
            raise ValueError("unsupported valuation history")
    else:
        out = {"version": 1, "accounts": {}}
    if not any(execute.session_open(m, now) for m in ("KR", "US")):
        return out
    ledgers = {a: store.load_ledger(root, a) for a in store.ACCOUNTS
               if os.path.isfile(os.path.join(root, "ledgers", a + ".json"))}
    if not ledgers:
        return out
    markets = {"VOO": "US", "KRW=X": None, "069500.KS": "KR"}
    for led in ledgers.values():
        for t, p in led["positions"].items():
            markets[t] = p["market"]
    quotes = {}
    for t, market in sorted(markets.items()):
        try:
            q = quote(t)
            stamp = q["time"]
            age = now - stamp
            if not positive(q["price"]) or not timedelta(0) <= age <= timedelta(days=7):
                continue
            if market and execute.session_open(market, now) and not execute.quote_usable(market, now, q):
                continue
            if t == "KRW=X" and age > timedelta(hours=24):
                continue
            quotes[t] = q
        except Exception as exc:
            print("[valuation]", t, type(exc).__name__)
    # Do not generate holiday snapshots when none of the open-market quotes is fresh.
    if not any(m and execute.session_open(m, now) and t in quotes
               for t, m in markets.items()):
        return out
    fx = quotes.get("KRW=X", {}).get("price")
    voo = quotes.get("VOO")
    ts = now.isoformat()
    changed = False
    for a, led in ledgers.items():
        marks = {}
        for t, p in led["positions"].items():
            q = quotes.get(t)
            if q and (p["currency"] != "USD" or positive(fx)):
                marks[t] = q["price"] * (fx if p["currency"] == "USD" else 1)
        eq, missing = ledger.equity_krw(led, marks)
        if missing or not math.isfinite(eq) or eq < 0:
            print("[valuation] incomplete", a, missing)
            continue
        rec = {"ts": ts, "equity_krw": round(eq), "valuation_complete": True,
               "return_pct": round((eq / led["seed_krw"] - 1) * 100, 4),
               "quote_times": {t: quotes[t]["time"].isoformat() for t in marks}}
        if positive(fx):
            rec["equity_usd"] = round(eq / fx, 2)
            rec["fx_krw"] = fx
            rec["fx_quote_ts"] = quotes["KRW=X"]["time"].isoformat()
        if voo and now >= REFERENCE_TS and voo["time"] >= REFERENCE_TS:
            v = REFERENCE_KRW * voo["price"] / REFERENCE_VOO
            rec.update(voo_equity_krw=round(v), voo_equity_usd=round(v / REFERENCE_FX, 2),
                       voo_quote_ts=voo["time"].isoformat())
        rows = out["accounts"].setdefault(a, [])
        if rows and datetime.fromisoformat(rows[-1]["ts"]) >= now:
            continue
        rows.append(rec)
        changed = True
    if changed:
        os.makedirs(root, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        os.replace(tmp, path)
    return out


if __name__ == "__main__":
    snapshot(os.environ.get("AIROOT", "data/ai"), datetime.now(timezone.utc))
