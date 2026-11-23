"""모의투자 엔진. 진짜 주문은 없다. 장부(ledger)에 가상 거래만 적는다.

판단은 코드 규칙이 한다(엔진 선정 종목 -> 분할매수, 탈락하면 매도). 숫자는 전부 장부의 거래에서 계산하고, 추정하지 않는다.
UI는 summary.json만 읽는다. 오르면 빨강, 내리면 파랑 같은 표시는 UI 몫이다.
"""
import json
import os
from datetime import date, datetime, timezone
from pathlib import Path

START_CASH = 100_000.0
N_MAX = 20            # 목표 비중 = 총자산 / N_MAX (5%)
FIRST_FRAC = 1 / 3    # 첫 매수는 목표 금액의 3분의 1
GAP_DAYS = 14         # 추가매수 최소 간격
DIP = 0.05            # 평단보다 5% 이상 내리면 추가매수 후보(눌림목)
RISE = 0.05           # 평단보다 5% 이상 오르면 추가매수 후보(상승 확인)
ADD_FRAC = 0.5        # 추가매수는 남은 목표의 절반, 단 최소 첫 매수 크기
STOP_ADD_DD = 0.20    # 평단보다 20% 넘게 빠지면 더 안 산다(물타기 중단)
MAX_BUYS = 6          # 한 종목 최대 매수 횟수(안전장치)
DROP_SELL = 2         # 연속으로 선정에서 빠지면 매도
COST = 0.001          # 슬리피지 + 수수료 한쪽
BENCH = "VOO"


def new_ledger(today, prices):
    q = START_CASH * (1 - COST) / prices[BENCH]
    return {"start_cash": START_CASH, "cash": START_CASH, "started": today, "trades": [], "closed": [],
            "positions": {}, "plans": {}, "dropped": {}, "bench_qty": q, "bench_start_price": prices[BENCH]}


def _days(a, b):
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def equity(ledger, prices):
    return ledger["cash"] + sum(p["qty"] * prices[t] for t, p in ledger["positions"].items() if t in prices)


def step(ledger, picks, prices, today, strategy="S2"):
    """하루치 판단. prices에 없는 종목은 건드리지 않는다(가격을 모르면 사지도 팔지도 않는다)."""
    picks = [t for t in picks if t in prices]
    for t in list(ledger["positions"]):
        if t not in prices:
            continue
        if t in picks:
            ledger["dropped"][t] = 0
            continue
        ledger["dropped"][t] = ledger["dropped"].get(t, 0) + 1
        if ledger["dropped"][t] >= DROP_SELL:
            pos = ledger["positions"].pop(t)
            px = prices[t] * (1 - COST)
            proceeds = pos["qty"] * px
            ledger["cash"] += proceeds
            pnl = proceeds - pos["qty"] * pos["avg_cost"]
            ledger["closed"].append({"ticker": t, "pnl_usd": pnl, "pnl_pct": px / pos["avg_cost"] - 1,
                                     "days": _days(pos["opened"], today), "closed": today})
            ledger["trades"].append({"date": today, "ticker": t, "side": "SELL", "qty": pos["qty"], "price": px,
                                     "reason": f"선정 탈락 {DROP_SELL}회 연속", "strategy": strategy})
            ledger["plans"].pop(t, None)
            ledger["dropped"].pop(t, None)
    eq = equity(ledger, prices)
    target = eq / N_MAX
    for t in picks:
        plan = ledger["plans"].setdefault(t, {"done": 0, "last": None})
        pos = ledger["positions"].get(t)
        px_now = prices[t]
        if pos is None:
            spend, why = target * FIRST_FRAC, f"첫 매수 (목표의 {FIRST_FRAC * 100:.0f}%)"
        else:
            if plan["done"] >= MAX_BUYS or (plan["last"] and _days(plan["last"], today) < GAP_DAYS):
                continue
            chg = px_now / pos["avg_cost"] - 1
            remaining = target - pos["qty"] * pos["avg_cost"]
            if chg <= -STOP_ADD_DD or remaining < target * 0.05:
                continue
            if chg <= -DIP:
                why = f"하락 추가매수 (평단 대비 {chg * 100:+.1f}%)"
            elif chg >= RISE:
                why = f"상승 확인 추가매수 (평단 대비 {chg * 100:+.1f}%)"
            else:
                continue
            spend = min(max(target * FIRST_FRAC, remaining * ADD_FRAC), remaining)
        spend = min(spend, ledger["cash"])
        if spend < 1:
            continue
        px = px_now * (1 + COST)
        qty = spend / px
        pos = ledger["positions"].setdefault(t, {"qty": 0.0, "avg_cost": 0.0, "opened": today})
        pos["avg_cost"] = (pos["qty"] * pos["avg_cost"] + qty * px) / (pos["qty"] + qty)
        pos["qty"] += qty
        ledger["cash"] -= spend
        plan["done"] += 1
        plan["last"] = today
        ledger["trades"].append({"date": today, "ticker": t, "side": "BUY", "qty": qty, "price": px,
                                 "reason": f"{plan['done']}회차, {why}", "strategy": strategy})
    return ledger


def summary(ledger, prices, today):
    pos = []
    for t, p in sorted(ledger["positions"].items()):
        if t not in prices:
            continue
        val = p["qty"] * prices[t]
        cost = p["qty"] * p["avg_cost"]
        pos.append({"ticker": t, "qty": p["qty"], "avg_cost": p["avg_cost"], "price": prices[t], "value": val,
                    "pnl_usd": val - cost, "pnl_pct": val / cost - 1 if cost else None,
                    "tranches": f"{ledger['plans'].get(t, {}).get('done', 0)}회",
                    "fill_pct": cost / (equity(ledger, prices) / N_MAX)})
    eq = equity(ledger, prices)
    bench_eq = ledger["bench_qty"] * prices[BENCH]
    closed = ledger["closed"]
    wins = [c for c in closed if c["pnl_usd"] > 0]
    return {"date": today, "start_cash": ledger["start_cash"], "cash": ledger["cash"], "equity": eq,
            "pnl_usd": eq - ledger["start_cash"], "return_pct": eq / ledger["start_cash"] - 1,
            "bench": BENCH, "bench_equity": bench_eq, "bench_return_pct": bench_eq / ledger["start_cash"] - 1,
            "excess_pct": eq / ledger["start_cash"] - bench_eq / ledger["start_cash"],
            "positions": pos, "closed_trades": len(closed),
            "win_rate": (len(wins) / len(closed)) if closed else None,
            "realized_pnl_usd": sum(c["pnl_usd"] for c in closed),
            "recent_trades": ledger["trades"][-20:], "history": ledger.get("history", [])}


MILESTONE_STEP = 0.05   # 수익률이 5% 단위 새 구간에 처음 들어가면 알림
DAY_MARKS = (30, 90, 180, 365)


def alert_texts(ledger, new_trades, s):
    """울릴 알림 문장. 새 매수/매도, 수익률 새 5% 구간 돌파, 운영 30/90/180/365일 도달. 전부 장부 숫자로만 쓴다."""
    out = []
    for t in new_trades:
        side = "매수" if t["side"] == "BUY" else "매도"
        out.append(f"[모의투자 {side}] {t['ticker']} {t['qty']:.3f}주 @ ${t['price']:,.2f}\n사유: {t['reason']}\n(가상 거래, 진짜 주문 아님)")
    step_no = int(s["return_pct"] // MILESTONE_STEP)
    if step_no > ledger.get("milestone", 0):
        ledger["milestone"] = step_no
        out.append(f"[모의투자 체급 상승] 누적 {s['return_pct'] * 100:+.2f}% (VOO {s['bench_return_pct'] * 100:+.2f}%), 총자산 ${s['equity']:,.0f}")
    days = _days(ledger["started"], s["date"])
    done = ledger.setdefault("day_marks", [])
    for m in DAY_MARKS:
        if days >= m and m not in done:
            done.append(m)
            wr = "아직 없음" if s["win_rate"] is None else f"{s['win_rate'] * 100:.0f}%"
            out.append(f"[모의투자 {m}일 성적] 내 {s['return_pct'] * 100:+.2f}% vs VOO {s['bench_return_pct'] * 100:+.2f}%, 청산 {s['closed_trades']}건 승률 {wr}")
    return out


KEEP_INTRADAY_DAYS = 7


def add_history(hist, now_iso, eq, bench_eq):
    """시각(ts)별 점을 쌓는다. 7일 지난 날은 그날 마지막 점 하나만 남긴다."""
    hist = [dict(h, ts=h.get("ts") or h["date"] + "T00:00Z") for h in hist]   # 예전 기록(ts 없음) 호환
    hist = [h for h in hist if h["ts"] != now_iso]
    hist.append({"ts": now_iso, "date": now_iso[:10], "equity": eq, "bench_equity": bench_eq})
    cut = (date.fromisoformat(now_iso[:10]).toordinal() - KEEP_INTRADAY_DAYS)
    last_of = {}
    for h in hist:
        last_of[h["date"]] = h["ts"]
    return [h for h in hist if date.fromisoformat(h["date"]).toordinal() > cut or last_of[h["date"]] == h["ts"]]


def fx_krw(opener=None, now=None):
    """원달러 기준 환율: 한국시간 오전 9시(00:00 UTC) 시각의 야후 1시간봉 시가를 하루 종일 쓴다.
    아직 오늘 9시 전이면 전날 9시 값. 주말 등으로 그 봉이 없으면 그 이전 가장 가까운 봉. 못 받으면 None(추정 안 함).
    반환: (환율, 기준 봉 시각 ISO) 또는 (None, None)."""
    import urllib.request
    op = opener or urllib.request.urlopen
    now = now or datetime.now(timezone.utc)
    try:
        req = urllib.request.Request("https://query1.finance.yahoo.com/v8/finance/chart/KRW=X?range=5d&interval=1h",
                                     headers={"User-Agent": "Mozilla/5.0"})
        with op(req, timeout=30) as r:
            res = json.loads(r.read().decode("utf-8"))["chart"]["result"][0]
        ts, opens = res["timestamp"], res["indicators"]["quote"][0]["open"]
        ref = now.replace(hour=0, minute=0, second=0, microsecond=0)   # 오늘 09:00 KST
        best = None
        for t, o in zip(ts, opens):
            if o is None or o <= 0:
                continue
            if t <= ref.timestamp() and (best is None or t > best[0]):
                best = (t, float(o))
        if best is None:
            return None, None
        return best[1], datetime.fromtimestamp(best[0], tz=timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    except Exception as ex:
        print(f"[paper] 환율 실패 {type(ex).__name__} (원화 표시 없음)")
        return None, None


def pin_text(s, url=None):
    arrow = "상승" if s["pnl_usd"] > 0 else "하락" if s["pnl_usd"] < 0 else "보합"
    fx = s.get("fx_krw")
    won = f"\n원화 약 {s['equity'] * fx:,.0f}원 (환율 {fx:,.2f})" if fx else ""
    return (f"MoatRadar 모의투자 (가상, 진짜 주문 아님)\n총자산 ${s['equity']:,.2f} {arrow} {s['return_pct'] * 100:+.2f}%{won}\n"
            f"손익 ${s['pnl_usd']:+,.2f}, VOO {s['bench_return_pct'] * 100:+.2f}%, 보유 {len(s['positions'])}종목\n"
            f"갱신 {s.get('updated', s['date'])}")


def main(data_dir, today=None):
    """엔진 선정 종목(스크리너 결과의 최신 분기 S2)으로 하루치 모의투자를 돌린다."""
    from . import screen
    base = Path(data_dir)
    today = today or date.today().isoformat()
    scr = json.loads((base / "out" / "screen_sp500.json").read_text(encoding="utf-8"))
    last = scr["periods"][-1]
    name = next(n for n in last["rules"] if n.startswith("S2"))
    picks = last["rules"][name]["picks"]
    ledger_path = base / "paper" / "ledger.json"
    held = json.loads(ledger_path.read_text(encoding="utf-8"))["positions"].keys() if ledger_path.exists() else []
    prices = {}
    for t in set(picks) | set(held) | {BENCH}:
        try:
            rows, _ = screen.fetch(t)
            prices[t] = rows[-1][2]
        except Exception as ex:
            print(f"[paper] {t} 가격 실패 {type(ex).__name__} (건드리지 않음)")
    if BENCH not in prices:
        raise RuntimeError("VOO 가격을 못 받음")
    ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.exists() else new_ledger(today, prices)
    n0 = len(ledger["trades"])
    now = datetime.now(timezone.utc)
    # 매매 판단은 하루 한 번, 미국 장 마감 후(21시 UTC 이후)에만. 장중 실행은 시세만 반영한다
    if ledger.get("last_step") != today and now.hour >= 21:
        ledger = step(ledger, picks, prices, today)
        ledger["last_step"] = today
    new_trades = ledger["trades"][n0:]
    now_iso = now.strftime("%Y-%m-%dT%H:%MZ")
    ledger["history"] = add_history(ledger.get("history", []), now_iso, equity(ledger, prices), ledger["bench_qty"] * prices[BENCH])
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=1), encoding="utf-8")
    s = summary(ledger, prices, today)
    s["updated"] = now_iso
    s["fx_krw"], s["fx_ref_time"] = fx_krw()
    site = os.environ.get("MOATRADAR_SITE_URL", "").strip() or None
    if os.environ.get("MOATRADAR_TG_TOKEN") and os.environ.get("MOATRADAR_TG_CHAT_ID"):
        try:
            from . import notify
            ledger["pin_id"] = notify.upsert_pinned(pin_text(s, site), ledger.get("pin_id"), site)
        except Exception as ex:
            print(f"[paper] 고정 메시지 실패 {type(ex).__name__}: {ex}")
    alerts = alert_texts(ledger, new_trades, s)
    if alerts:
        try:
            from . import notify
            for a in alerts:
                notify.send(a)
        except Exception as ex:
            print(f"[paper] 알림 전송 실패 {type(ex).__name__}: {ex}")
    ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=1), encoding="utf-8")
    (ledger_path.parent / "summary.json").write_text(json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8")
    return [f"모의투자 {today}: 총자산 ${s['equity']:,.0f} ({s['return_pct'] * 100:+.2f}%), {BENCH} {s['bench_return_pct'] * 100:+.2f}%, "
            f"보유 {len(s['positions'])}종목, 청산 {s['closed_trades']}건"]
