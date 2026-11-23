"""Forward-only virtual brokerage. No broker connection, model API or real orders."""
import copy
import csv
import hashlib
import html
import inspect
import json
import math
import os
import re
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from . import edgar, fundamentals, screen
from .backtest import UA

VERSION = "quality8_tranches4_v1"
DEFAULTS = {"initial_cash": 10000., "fee_bps": 5., "slippage_bps": 5.,
            "min_order_usd": 10., "max_candidates": 40, "tranches": 4, "max_position_weight": .125}


def rules_hash():
    rules = [VERSION, screen.MIN_FCFY, screen.SLOTS, inspect.getsource(screen._scorecard_ok), inspect.getsource(decide)]
    return hashlib.sha256(json.dumps(rules).encode()).hexdigest()


def positive(value):
    return isinstance(value, (int, float)) and math.isfinite(value) and value > 0


def new_account(config=None):
    config = {**DEFAULTS, **(config or {})}
    if not positive(config["initial_cash"]) or any(not 0 <= config[k] <= 100 for k in ("fee_bps", "slippage_bps")):
        raise ValueError("Invalid paper account parameters")
    if not isinstance(config["tranches"], int) or config["tranches"] < 1 or not 0 < config["max_position_weight"] <= 1:
        raise ValueError("Invalid paper risk limits")
    return {"schema_version": 1, "mode": "PAPER_ONLY", "strategy_version": VERSION, "rules_hash": rules_hash(),
            "config": config, "cash": config["initial_cash"], "positions": {},
            "pending": None, "decisions": [], "orders": [], "sales": [], "curve": [], "actions": [],
            "benchmark": {"cash": config["initial_cash"], "quantity": 0.}, "notes": [], "dividend_income": 0., "last_prices": {}}


def parse_market(payload, now):
    result = payload["chart"]["result"][0]
    quote = result["indicators"]["quote"][0]
    offset = result["meta"].get("gmtoffset", 0)
    bars = []
    for stamp, opening, closing in zip(result.get("timestamp", []), quote["open"], quote["close"]):
        # Regular US sessions last 6.5h; the 7h buffer excludes unfinished bars.
        if stamp + 7 * 3600 > now or not positive(opening) or not positive(closing):
            continue
        day = datetime.fromtimestamp(stamp + offset, timezone.utc).date().isoformat()
        bars.append({"date": day, "open_time": stamp, "open": float(opening), "close": float(closing)})
    actions = []
    for kind in ("splits", "dividends"):
        for event in result.get("events", {}).get(kind, {}).values():
            day = datetime.fromtimestamp(event["date"] + offset, timezone.utc).date().isoformat()
            value = event["numerator"] / event["denominator"] if kind == "splits" else event["amount"]
            if not positive(value):
                raise ValueError("Invalid corporate action")
            actions.append({"date": day, "kind": kind, "value": value})
    return {"bars": sorted(bars, key=lambda b: b["date"]), "actions": sorted(actions, key=lambda e: (e["date"], 0 if e["kind"] == "splits" else 1))}


def fetch_market(ticker, now):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=3mo&interval=1d&events=div%7Csplit"
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as response:
        return parse_market(json.loads(response.read().decode("utf-8")), now)


def latest(market, ticker, day):
    matches = [b for b in market.get(ticker, {}).get("bars", []) if b["date"] == day]
    if not matches:
        raise ValueError(f"Missing same-session price: {ticker} {day}")
    return matches[-1]


def value(account, market, day, field="close"):
    return account["cash"] + sum(p["quantity"] * latest(market, t, day)[field]
                                  for t, p in account["positions"].items())


def queue(account, targets, now, provenance):
    if account["pending"] is not None:
        raise ValueError("A decision is already pending")
    if any(not isinstance(t, str) or not math.isfinite(w) or w < 0 for t, w in targets.items()) or sum(targets.values()) > 1 + 1e-10:
        raise ValueError("Long-only, cash-funded targets required")
    if provenance.get("strategy_version") != account["strategy_version"]:
        raise ValueError("Strategy version change requires a new paper account")
    if any(w > account["config"]["max_position_weight"] + 1e-10 for t, w in targets.items() if t != "SPY"):
        raise ValueError("Single-stock target exceeds the account risk limit")
    text = json.dumps([now, targets, provenance], sort_keys=True)
    account["pending"] = {"id": hashlib.sha256(text.encode()).hexdigest()[:16],
                           "created_at": now, "targets": dict(targets), "provenance": provenance}
    account["decisions"].append(copy.deepcopy(account["pending"]))


def _corporate_actions(account, market, day):
    previous = account["curve"][-1]["date"] if account["curve"] else day
    for ticker in set(account["positions"]) | {"SPY"}:
        data = market.get(ticker, {})
        bars = data.get("bars", [])
        if bars and bars[0]["date"] > previous:
            raise ValueError("Corporate-action history does not cover the last valuation")
        for event in data.get("actions", []):
            key = f"{ticker}:{event['date']}:{event['kind']}"
            if not previous < event["date"] <= day or key in account["actions"]:
                continue
            p = account["positions"].get(ticker)
            quantity = p["quantity"] if p else 0.
            benchmark = account["benchmark"] if ticker == "SPY" else None
            if event["kind"] == "splits":
                if p:
                    p["quantity"] *= event["value"]  # total cost basis stays unchanged
                if benchmark:
                    benchmark["quantity"] *= event["value"]
            else:
                account["cash"] += quantity * event["value"]
                account["dividend_income"] += quantity * event["value"]
                if benchmark:
                    benchmark["cash"] += benchmark["quantity"] * event["value"]
            account["actions"].append(key)


def _fill(account, market, day, pending):
    cfg = account["config"]
    fee, slip = cfg["fee_bps"] / 10000, cfg["slippage_bps"] / 10000
    targets = pending["targets"]
    involved = set(account["positions"]) | set(targets) | {"SPY"}
    bars = {t: latest(market, t, day) for t in involved}
    nav = value(account, market, day, "open")
    changes = {t: nav * targets.get(t, 0.) - account["positions"].get(t, {}).get("quantity", 0.) * bars[t]["open"] for t in involved if t != "SPY" or t in targets or t in account["positions"]}
    # Sells release cash before buys. Fractional shares avoid hidden leverage.
    for ticker in sorted(changes, key=lambda t: (changes[t] >= 0, t)):
        delta = changes[ticker]
        if abs(delta) < cfg["min_order_usd"]:
            continue
        opening = bars[ticker]["open"]
        p = account["positions"].get(ticker)
        if delta < 0:
            quantity = min(-delta / opening, p["quantity"])
            execution = opening * (1 - slip)
            notional = quantity * execution
            commission = notional * fee
            basis = p["cost"] * quantity / p["quantity"]
            pnl = notional - commission - basis
            account["cash"] += notional - commission
            p["quantity"] -= quantity
            p["cost"] -= basis
            if p["quantity"] < 1e-10:
                del account["positions"][ticker]
            account["sales"].append({"date": day, "ticker": ticker, "quantity": quantity, "basis": basis, "pnl": pnl})
            side = "SELL"
        else:
            if ticker != "SPY":
                delta = min(delta, nav * cfg["max_position_weight"] / cfg["tranches"])
            execution = opening * (1 + slip)
            quantity = min(delta, account["cash"]) / (execution * (1 + fee))
            if quantity * execution < cfg["min_order_usd"]:
                continue
            notional = quantity * execution
            commission = notional * fee
            account["cash"] -= notional + commission
            p = account["positions"].setdefault(ticker, {"quantity": 0., "cost": 0., "buy_steps": 0})
            p["quantity"] += quantity
            p["cost"] += notional + commission
            p["buy_steps"] += 1
            side = "BUY"
        account["orders"].append({"decision_id": pending["id"], "decision_at": pending["created_at"],
                                   "date": day, "open_time": bars[ticker]["open_time"], "ticker": ticker,
                                   "side": side, "quantity": quantity, "price": execution, "fee": commission,
                                   "notional": notional, "buy_step": p.get("buy_steps", 0),
                                   "reason": "분할 진입 또는 목표 비중 조정" if side == "BUY" else "기준 탈락 또는 목표 비중 조정",
                                   "strategy_version": account["strategy_version"]})
    benchmark = account["benchmark"]
    if not benchmark["quantity"]:
        price = bars["SPY"]["open"] * (1 + slip)
        benchmark["quantity"] = benchmark["cash"] / (price * (1 + fee))
        benchmark["cash"] = 0.
    if account["cash"] < -1e-7:
        raise ValueError("Negative cash is not allowed")


def advance(original, market, now):
    """Atomic session processing. Never fill before a decision or backfill missed opens."""
    account = copy.deepcopy(original)
    bars = [b for b in market.get("SPY", {}).get("bars", []) if b["open_time"] + 7 * 3600 <= now]
    if not bars:
        raise ValueError("No completed SPY session")
    day = bars[-1]["date"]
    if now - bars[-1]["open_time"] > 7 * 86400:
        raise ValueError("Benchmark data is stale")
    if account["curve"] and day <= account["curve"][-1]["date"]:
        return account, False
    _corporate_actions(account, market, day)
    pending = account["pending"]
    if pending:
        eligible = [b for b in bars if b["open_time"] > pending["created_at"]]
        if eligible:
            if eligible[0]["date"] != day:
                account["notes"].append({"date": day, "status": "EXPIRED_MISSED_SESSION", "decision_id": pending["id"]})
            else:
                _fill(account, market, day, pending)
            account["pending"] = None
    nav = value(account, market, day)
    bench = account["benchmark"]["cash"] + account["benchmark"]["quantity"] * latest(market, "SPY", day)["close"]
    account["curve"].append({"date": day, "equity": nav, "benchmark": bench, "cash": account["cash"]})
    account["last_prices"] = {t: latest(market, t, day)["close"] for t in account["positions"]}
    return account, True


def summary(account):
    curve, sales = account["curve"], account["sales"]
    initial = account["config"]["initial_cash"]
    peak, drawdown = initial, 0.
    for point in curve:
        peak = max(peak, point["equity"])
        drawdown = min(drawdown, point["equity"] / peak - 1)
    equity = curve[-1]["equity"] if curve else initial
    benchmark = curve[-1]["benchmark"] if curve else initial
    realized = sum(s["pnl"] for s in sales)
    unrealized = equity - account["cash"] - sum(p["cost"] for p in account["positions"].values())
    return {"mode": "PAPER_ONLY", "strategy_version": account["strategy_version"],
            "sessions": len(curve), "equity": equity, "cash": account["cash"],
            "return": equity / initial - 1, "benchmark_return": benchmark / initial - 1,
            "excess": (equity - benchmark) / initial, "max_drawdown": drawdown,
            "sell_fills": len(sales), "win_rate": sum(s["pnl"] > 0 for s in sales) / len(sales) if sales else None,
            "realized_pnl": realized, "unrealized_pnl": unrealized,
            "dividend_income": account["dividend_income"],
            "fees": sum(o["fee"] for o in account["orders"]),
            "traded_notional": sum(o["quantity"] * o["price"] for o in account["orders"]),
            "assessment": "EXPERIMENTAL: prospective sample, no proven edge"}


def candidates(data_dir, account):
    path = Path(data_dir) / "out" / "screen_sp500.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    periods = raw.get("periods", [])
    if not periods:
        raise ValueError("No existing screener watchlist; do not invent candidates")
    pool = set()
    for name, rule in periods[-1]["rules"].items():
        if name.startswith(("S1 ", "S2 ", "S4 ", "S6 ")):
            pool.update(t for t in rule.get("picks", []) if re.fullmatch(r"[A-Z][A-Z0-9.-]{0,9}", t))
    # Existing holdings always remain observable even if the watchlist changes.
    return sorted(pool)[:account["config"]["max_candidates"]]


def decide(account, pool, market, now, failures):
    ciks = fundamentals.load_cik_map()
    date = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    ranked, details = [], {}
    for ticker in sorted(set(pool) | (set(account["positions"]) - {"SPY"})):
        if ticker not in market or ticker not in ciks:
            failures.append(ticker)
            continue
        try:
            cik = ciks[ticker]
            annual = screen._cached("f", ticker, lambda cik=cik: fundamentals.extract_annual(json.loads(
                edgar.http_get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"))))
            # Current valuation uses the close already downloaded for the ledger;
            # these triples are not a historical total-return series.
            rows = [(b["date"], b["close"], b["close"]) for b in market[ticker]["bars"]]
            splits = [(e["date"], e["value"]) for e in market[ticker]["actions"] if e["kind"] == "splits"]
            metrics = screen.metrics(annual, rows, splits, screen._plus(date, 1))
            details[ticker] = {k: metrics[k] for k in ("roic", "fcfy", "de")}
            if screen._scorecard_ok(metrics) and metrics["fcfy"] >= screen.MIN_FCFY:
                ranked.append((ticker, metrics["fcfy"]))
        except Exception:
            failures.append(ticker)
    if any(t in failures for t in account["positions"] if t != "SPY"):
        return None, {"reason": "HOLDING_DATA_MISSING", "failures": sorted(set(failures))}
    picks = [t for t, _ in sorted(ranked, key=lambda p: (-p[1], p[0]))[:screen.SLOTS]]
    targets = {ticker: 1 / screen.SLOTS for ticker in picks}
    targets["SPY"] = (screen.SLOTS - len(picks)) / screen.SLOTS
    targets = {t: w for t, w in targets.items() if w > 0}
    return targets, {"strategy_version": VERSION, "source_sha": os.environ.get("GITHUB_SHA", "local"),
                     "observed_at": now, "candidate_pool": pool, "metrics": details,
                     "failures": sorted(set(failures)), "scope": "observed_watchlist_not_full_index",
                     "rule": "S4 scorecard, FCF yield >= 6%, max 8, 12.5% target, 4-step entries, daily review; remainder SPY"}


def write_report(base, account):
    s = summary(account)
    (base / "summary.json").write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    for filename, rows in (("orders.csv", account["orders"]), ("equity.csv", account["curve"])):
        with (base / filename).open("w", newline="", encoding="utf-8") as handle:
            if rows:
                writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)

    def color(v):
        return "up" if v > 1e-9 else "down" if v < -1e-9 else "neutral"

    def money(v, signed=False):
        sign = ("+" if v > 0 else "-") if signed and v else ""
        return f"{sign}$" + f"{abs(v):,.2f}"

    def empty(title, detail):
        return f'<div class="empty"><b>{title}</b>{detail}</div>'

    positions = []
    for ticker, p in sorted(account["positions"].items()):
        price = account["last_prices"].get(ticker)
        if price is None:
            raise ValueError("Position has no recorded valuation price")
        marked = price * p["quantity"]
        pnl = marked - p["cost"]
        rate = pnl / p["cost"] if p["cost"] else 0.
        steps = min(p.get("buy_steps", 0), account["config"]["tranches"])
        dots = "".join('<i class="on"></i>' if i < steps else "<i></i>" for i in range(account["config"]["tranches"]))
        stage = "SPY 대기 자금" if ticker == "SPY" else f'{steps}/{account["config"]["tranches"]}회 매수'
        positions.append(f'<article class="stock"><div class="row"><div class="identity"><span class="ticker-icon">{html.escape(ticker[:2])}</span><div><div class="stock-name">{html.escape(ticker)}</div><div class="small muted">{p["quantity"]:.6f}주</div></div></div><div class="right"><strong>{money(marked)}</strong><div class="{color(pnl)} small">{money(pnl, True)} ({rate:+.2%})</div></div></div><div class="facts"><div><span>투자 원금</span><strong>{money(p["cost"])}</strong></div><div><span>평균 취득 단가</span><strong>{money(p["cost"] / p["quantity"])}</strong></div></div><div class="stage">{dots}<span>{stage}</span></div></article>')

    orders = []
    for o in reversed(account["orders"][-50:]):
        side = "매수" if o["side"] == "BUY" else "매도"
        step = f'{min(o["buy_step"], account["config"]["tranches"])}/{account["config"]["tranches"]}회' if o["side"] == "BUY" and o["ticker"] != "SPY" else "비중 조정"
        orders.append(f'<article class="order"><div class="row"><strong>{html.escape(o["ticker"])} <span class="{o["side"].lower()}">{side}</span></strong><strong>{money(o["notional"])}</strong></div><div class="small muted">{o["date"]} 미국 거래일 | {o["quantity"]:.6f}주 | {step}</div><div class="facts"><div><span>체결가</span><strong>{money(o["price"])}</strong></div><div><span>수수료</span><strong>{money(o["fee"])}</strong></div></div><div class="notice">{html.escape(o["reason"])}</div></article>')

    decisions = []
    for d in reversed(account["decisions"][-12:]):
        provenance = d["provenance"]
        when = datetime.fromtimestamp(d["created_at"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        targets = ", ".join(f"{html.escape(t)} {w:.1%}" for t, w in d["targets"].items()) or "현금 보유"
        code = html.escape(provenance.get("source_sha", "local")[:10])
        decisions.append(f'<article class="decision"><strong>{when}</strong><p>{targets}</p><div class="small muted">기준 확인 후 분할 진입 | 코드 {code} | 누락 {len(provenance.get("failures", []))}개</div></article>')

    history = "".join(f'<tr><td>{p["date"]}</td><td>{money(p["equity"])}</td><td class="{color(p["equity"]-account["config"]["initial_cash"])}">{money(p["equity"]-account["config"]["initial_cash"], True)}</td></tr>' for p in reversed(account["curve"][-90:]))
    performance = '<table><tr><th>날짜</th><th>총자산</th><th>누적 손익</th></tr>' + history + '</table>' if history else empty("아직 관측 기록이 없어요", "첫 정규장 마감 후 기록이 쌓여요")
    initial = account["config"]["initial_cash"]
    tokens = {
        "EQUITY": money(s["equity"]), "PNL": money(s["equity"]-initial, True),
        "PNL_CLASS": color(s["equity"]-initial), "RETURN": f'{s["return"]:+.2%}',
        "CASH": money(s["cash"]), "EXCESS": f'{s["excess"]*100:+.2f}%p',
        "EXCESS_CLASS": color(s["excess"]), "SESSIONS": str(s["sessions"]),
        "POSITIONS": "".join(positions) or empty("아직 보유 종목이 없어요", "엔진이 조건을 확인한 뒤 수량을 계산해요"),
        "ORDERS": "".join(orders) or empty("아직 체결 내역이 없어요", "판단 시각 이후 다음 시가부터 모의 체결해요"),
        "DECISIONS": "".join(decisions) or empty("첫 판단을 기다리고 있어요", "매수 이유와 코드 버전을 여기에 기록해요"),
        "PERFORMANCE": performance,
        "WIN_RATE": f'{s["win_rate"]:.1%}' if s["win_rate"] is not None else "표본 없음",
        "REALIZED": money(s["realized_pnl"], True), "REALIZED_CLASS": color(s["realized_pnl"]),
        "UNREALIZED": money(s["unrealized_pnl"], True), "UNREALIZED_CLASS": color(s["unrealized_pnl"]),
        "DRAWDOWN": f'{s["max_drawdown"]:.2%}', "DIVIDENDS": money(s["dividend_income"]), "FEES": money(s["fees"]),
        "MAX_WEIGHT": f'{account["config"]["max_position_weight"]:.1%}', "TRANCHES": str(account["config"]["tranches"]),
        "STATUS": ("마지막 기록: " + account["curve"][-1]["date"]) if account["curve"] else "UI 미리보기 | 모의계좌 시작 전",
        "VERSION": html.escape(account["strategy_version"]), "SELLS": str(s["sell_fills"]),
    }
    page = Path(__file__).with_name("paper_dashboard.html").read_text(encoding="utf-8")
    for key, text in tokens.items():
        page = page.replace("@@" + key + "@@", text)
    if "@@" in page:
        raise ValueError("Unresolved dashboard field")
    (base / "dashboard.html").write_text(page, encoding="utf-8")


def main(data_dir="data", now=None):
    now = time.time() if now is None else now
    base = Path(data_dir) / "paper" / VERSION
    base.mkdir(parents=True, exist_ok=True)
    path = base / "account.json"
    original = json.loads(path.read_text(encoding="utf-8")) if path.exists() else new_account()
    if original["strategy_version"] != VERSION or original["mode"] != "PAPER_ONLY" or original.get("rules_hash") != rules_hash():
        raise ValueError("Account version/mode mismatch")
    pool = candidates(data_dir, original)
    tickers = set(pool) | set(original["positions"]) | {"SPY"}
    market, failures = {}, []
    for ticker in sorted(tickers):
        try:
            market[ticker] = fetch_market(ticker, now)
        except Exception:
            failures.append(ticker)
        time.sleep(.15)
    account, changed = advance(original, market, now)
    if changed and account["pending"] is None:
        targets, provenance = decide(account, pool, market, now, failures)
        if targets is not None:
            queue(account, targets, now, provenance)
        else:
            account["notes"].append({"date": account["curve"][-1]["date"], **provenance})
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(account, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)
    write_report(base, account)
    print(json.dumps(summary(account), ensure_ascii=True))


if __name__ == "__main__":
    main()
