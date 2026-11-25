"""AI 계좌 장부와 모의 체결(단계 2와 3 최소 구현). 원화 기준 평가, 미국 종목은 환율로 환산한다.
체결 규칙: 신호를 본 시각 이후 첫 거래 가능한 시가에 슬리피지와 수수료를 붙여 체결한다. 같은 결정은 한 번만 체결된다(fill_id).
이 모듈은 가격 데이터를 인자로 받는다. 네트워크를 쓰지 않는다."""
import copy

from . import decision as D

SEED_KRW = 10_000_000
FEE = 0.001          # 한 방향 수수료 (기존 3계좌와 같음)
SLIPPAGE = 0.0005    # 불리한 쪽으로 붙는 체결 오차


def new_ledger(account_id, seed=SEED_KRW):
    return {"account_id": account_id, "seed_krw": seed, "cash_krw": float(seed), "positions": {}, "fills": [], "rejects": []}


def equity_krw(ledger, marks):
    """marks: {ticker: 현재가 원화 환산}. 시세가 없는 종목은 평단으로 평가하고 missing에 알려준다."""
    total, missing = ledger["cash_krw"], []
    for t, p in ledger["positions"].items():
        px = marks.get(t)
        if px is None:
            px = p["avg_cost_krw"]
            missing.append(t)
        total += p["shares"] * px
    return total, missing


def _px_krw(d, bar, fx):
    """bar 시가를 원화로. 미국은 환율(원/달러)을 곱한다."""
    px = float(bar["open"])
    return px * fx if d["currency"] == "USD" else px


def _reject(ledger, d, why):
    ledger["rejects"].append({"decision_id": d.get("decision_id"), "reason": why})
    return None


def execute(ledger, d, bar, fx, equity, now):
    """결정 하나를 체결한다. 반환: 체결 기록(dict) 또는 None. ledger는 제자리에서 바뀐다.
    bar: {"date": 체결일, "open": 시가(현지 통화)}. fx: 원/달러(원화 종목이면 무시). equity: 체결 직전 계좌 평가액(원)."""
    errs = D.validate_decision(d, now)
    if errs:
        return _reject(ledger, d, "; ".join(errs))
    if d["account_id"] != ledger["account_id"]:
        return _reject(ledger, d, "다른 계좌의 결정")
    if d["state"] not in ("proposed", "approved"):
        return _reject(ledger, d, f"체결 가능한 상태가 아님: {d['state']}")
    if d["account_id"] == "joint" and d["state"] != "approved":
        return _reject(ledger, d, "공동 계좌는 approved만 체결")
    fid = D.fill_id(d["decision_id"])
    dh = D.decision_hash(d)
    prev = next((f for f in ledger["fills"] if f["fill_id"] == fid), None)
    if prev:
        if prev.get("decision_hash") != dh:
            return _reject(ledger, d, "같은 decision_id에 다른 주문 내용(체결 후 수정 시도)")
        return None                                  # 이미 체결됨. 재시도해도 중복 안 됨
    if d["action"] == "hold":
        return None
    if d["currency"] == "USD" and not fx:
        return _reject(ledger, d, "환율 없음")
    if D.parse_time(bar["date"] + "T00:00:00+00:00") < D.parse_time(d["observed_at"]).replace(hour=0, minute=0, second=0, microsecond=0):
        return _reject(ledger, d, "체결 봉이 관찰 시각보다 이전")
    if not (isinstance(bar.get("open"), (int, float)) and bar["open"] > 0) or (d["currency"] == "USD" and not (isinstance(fx, (int, float)) and fx > 0)):
        return _reject(ledger, d, "시가 또는 환율이 비정상")
    open_px = _px_krw(d, bar, fx)
    if d["order_type"] == "limit":
        lim = d["limit_price"] * (fx if d["currency"] == "USD" else 1)
        if (d["action"] == "buy" and open_px > lim) or (d["action"] == "sell" and open_px < lim):
            return _reject(ledger, d, "지정가 조건 불충족")
    t = d["ticker"]
    if d["action"] == "buy":
        px = open_px * (1 + SLIPPAGE)
        want = d["target_amount"] if d.get("target_amount") is not None else d["target_weight"] * equity
        amount = min(want, ledger["cash_krw"] / (1 + FEE))
        if amount < 1000:
            return _reject(ledger, d, "현금 부족")
        shares = amount / px
        cost = amount * (1 + FEE)
        ledger["cash_krw"] -= cost
        p = ledger["positions"].setdefault(t, {"shares": 0.0, "avg_cost_krw": 0.0, "market": d["market"], "currency": d["currency"]})
        tot = p["shares"] * p["avg_cost_krw"] + amount
        p["shares"] += shares
        p["avg_cost_krw"] = tot / p["shares"]
        rec = {"fill_id": fid, "decision_hash": dh, "decision_id": d["decision_id"], "date": bar["date"], "ticker": t, "side": "buy", "shares": shares,
               "price_krw": px, "fee_krw": amount * FEE, "amount_krw": amount}
    else:
        p = ledger["positions"].get(t)
        if not p or p["shares"] <= 0:
            return _reject(ledger, d, "보유 없음")
        px = open_px * (1 - SLIPPAGE)
        gross = p["shares"] * px
        fee = gross * FEE
        ledger["cash_krw"] += gross - fee
        rec = {"fill_id": fid, "decision_hash": dh, "decision_id": d["decision_id"], "date": bar["date"], "ticker": t, "side": "sell", "shares": p["shares"],
               "price_krw": px, "fee_krw": fee, "amount_krw": gross, "realized_krw": gross - fee - p["shares"] * p["avg_cost_krw"]}
        del ledger["positions"][t]
    ledger["fills"].append(rec)
    return rec


def run_decisions(ledger, decisions, bars, fx_by_date, marks, now):
    """결정 목록을 순서대로 체결한다. bars: {ticker: {"date","open"}}. 원본 ledger는 복사해서 돌려준다."""
    out = copy.deepcopy(ledger)
    done = []
    for d in sorted(decisions, key=lambda x: (x.get("observed_at", ""), x.get("decision_id", ""))):
        bar = bars.get(d.get("ticker"))
        if not bar:
            _reject(out, d, "체결 봉 없음")
            continue
        eq, _ = equity_krw(out, marks)
        rec = execute(out, d, bar, fx_by_date.get(bar["date"]), eq, now)
        if rec:
            done.append(rec)
    return out, done
