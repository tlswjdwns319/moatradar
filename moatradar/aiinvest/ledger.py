"""AI 계좌 장부와 모의 체결(단계 2와 3 최소 구현). 원화 기준 평가, 미국 종목은 환율로 환산한다.
체결 규칙: 신호를 본 시각 이후 첫 거래 가능한 시가에 슬리피지와 수수료를 붙여 체결한다. 같은 결정은 한 번만 체결된다(fill_id).
이 모듈은 가격 데이터를 인자로 받는다. 네트워크를 쓰지 않는다."""
import copy

from . import decision as D

SEED_KRW = 10_000_000
FEE = 0.001          # 한 방향 수수료 (기존 3계좌와 같음)
SLIPPAGE = 0.0005    # 불리한 쪽으로 붙는 체결 오차


def new_ledger(account_id, seed=SEED_KRW):
    return {"account_id": account_id, "seed_krw": seed, "cash_krw": float(seed), "positions": {}, "fills": [], "rejects": [], "receivables": [], "dividends": [], "splits": [], "received": {}}


def equity_krw(ledger, marks):
    """marks: {ticker: 현재가 원화 환산}. 시세가 없는 종목은 평단으로 평가하고 missing에 알려준다."""
    total, missing = ledger["cash_krw"] + sum(r["amount_krw"] for r in ledger.get("receivables", [])), []   # 받을 배당도 자산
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
    rec = {"decision_id": d.get("decision_id"), "reason": why}
    if rec not in ledger["rejects"]:                      # 같은 거부는 한 번만 남긴다(실행마다 쌓이지 않게)
        ledger["rejects"].append(rec)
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
    eff = bar.get("effective_at")                        # 모의 체결 기준 시각(거래소 개장 시각, 시간대 포함)
    if eff:
        floor = max([D.parse_time(d["observed_at"])] + ([D.parse_time(bar["received_at"])] if bar.get("received_at") else []))
        if D.parse_time(eff) < floor:
            return _reject(ledger, d, "체결 시각이 관찰 또는 접수 시각보다 이전")
    elif D.parse_time(bar["date"] + "T00:00:00+00:00") < D.parse_time(d["observed_at"]).replace(hour=0, minute=0, second=0, microsecond=0):
        return _reject(ledger, d, "체결 봉이 관찰 시각보다 이전")
    if bar.get("volume") == 0:
        return None                                      # 거래정지 의심: 체결하지 않고 다음 실행에서 다시 본다
    if not (D.num(bar.get("open")) and bar["open"] > 0) or (d["currency"] == "USD" and not (D.num(fx) and fx > 0)):
        return _reject(ledger, d, "시가 또는 환율이 비정상")
    open_px = _px_krw(d, bar, fx)
    lim = None
    if d["order_type"] == "limit":
        lim = d["limit_price"] * (fx if d["currency"] == "USD" else 1)
        if (d["action"] == "buy" and open_px > lim) or (d["action"] == "sell" and open_px < lim):
            return _reject(ledger, d, "지정가 조건 불충족")
    t = d["ticker"]
    if d["action"] == "buy":
        px = open_px * (1 + SLIPPAGE)
        if lim is not None:
            px = min(px, lim)                            # 슬리피지를 붙여도 지정가 한도를 넘지 않는다
        want = d["target_amount"] if d.get("target_amount") is not None else d["target_weight"] * equity
        amount = min(want, ledger["cash_krw"] / (1 + FEE))
        if amount < 1000:
            return _reject(ledger, d, "현금 부족")
        shares = amount / px
        cost = amount * (1 + FEE)
        ledger["cash_krw"] -= cost
        p = ledger["positions"].setdefault(t, {"shares": 0.0, "avg_cost_krw": 0.0, "market": d["market"], "currency": d["currency"], "opened": bar["date"]})
        tot = p["shares"] * p["avg_cost_krw"] + amount
        p["shares"] += shares
        p["avg_cost_krw"] = tot / p["shares"]
        rec = {"fill_id": fid, "decision_hash": dh, "observed_at": d["observed_at"], "received_at": bar.get("received_at"), "effective_at": bar.get("effective_at"), "recorded_at": now.isoformat(), "market": d["market"], "currency": d["currency"],  "decision_id": d["decision_id"], "date": bar["date"], "ticker": t, "side": "buy", "shares": shares,
               "price_krw": px, "fee_krw": amount * FEE, "amount_krw": amount}
    else:
        p = ledger["positions"].get(t)
        if not p or p["shares"] <= 0:
            return _reject(ledger, d, "보유 없음")
        px = open_px * (1 - SLIPPAGE)
        if lim is not None:
            px = max(px, lim)
        frac = d.get("sell_fraction") or 1.0                 # AI가 판단으로 일부만 파는 경우(없으면 전량)
        sold = p["shares"] * frac
        gross = sold * px
        fee = gross * FEE
        ledger["cash_krw"] += gross - fee
        rec = {"fill_id": fid, "decision_hash": dh, "observed_at": d["observed_at"], "received_at": bar.get("received_at"), "effective_at": bar.get("effective_at"), "recorded_at": now.isoformat(), "market": d["market"], "currency": d["currency"],  "decision_id": d["decision_id"], "date": bar["date"], "ticker": t, "side": "sell", "shares": p["shares"],
               "price_krw": px, "fee_krw": fee, "amount_krw": gross, "realized_krw": gross - fee - sold * p["avg_cost_krw"]}
        if frac >= 1.0 - 1e-12:
            del ledger["positions"][t]
        else:
            p["shares"] -= sold
    ledger["fills"].append(rec)
    return rec


def run_decisions(ledger, decisions, plan, marks, now):
    """결정 목록을 순서대로 체결한다. plan: {decision_id: (bar, fx)}. 원본 ledger는 복사해서 돌려준다.
    체결 봉이 아직 없는 결정(다음 개장 전, 휴장)은 기록 없이 다음 실행으로 넘어간다."""
    out = copy.deepcopy(ledger)
    done = []
    for d in sorted(decisions, key=lambda x: (x.get("observed_at", ""), x.get("decision_id", ""))):
        errs = D.validate_decision(d, now) if isinstance(d, dict) else ["객체 아님"]
        item = plan.get(d.get("decision_id")) if isinstance(d, dict) else None
        if not item:
            if errs and not any(f["decision_id"] == d.get("decision_id") for f in out["fills"]):
                _reject(out, d if isinstance(d, dict) else {}, "; ".join(errs))      # 만료, 형식 오류는 한 번만 기록
            continue
        bar, fx = item
        eq, _ = equity_krw(out, marks)
        rec = execute(out, d, bar, fx, eq, now)
        if rec:
            done.append(rec)
    return out, done

DIV_PAY_LAG_DAYS = 21     # 가정: 야후에는 지급일이 없다. 배당락일 + 21일에 현금이 들어온다고 보고, 장부에 가정이라고 표시한다.


def _shares_at(ledger, ticker, ex_day):
    """배당락일 전날 마감 기준 보유 수량(현재 분할 기준으로 환산). 체결 기록을 날짜순으로 재구성한다.
    야후 배당은 이후 분할로 소급 조정되므로 각 체결 수량에 그 체결 이후의 모든 분할 배수를 곱한다."""
    total = 0.0
    for f in ledger["fills"]:
        if f["ticker"] != ticker or f["date"] >= ex_day:
            continue
        mult = 1.0
        for sp in ledger["splits"]:
            if sp["ticker"] == ticker and sp["date"] > f["date"]:
                mult *= sp["ratio"]
        total += (f["shares"] if f["side"] == "buy" else -f["shares"]) * mult
    return total


def apply_corporate_actions(ledger, ticker, splits, dividends, fx_by_date, today):
    """분할과 배당을 장부에 반영한다. splits: {날짜: 배수}, dividends: {배당락일: 주당 금액(현지통화, 현재 분할 기준)}.
    분할: 현재 보유분에 대해 매수일 이후 분할만 수량을 늘리고 평단을 낮춘다(한 번만).
    배당: 배당락일 전날까지의 체결로 권리 당시 수량을 재구성해서 받을 돈(receivable)으로 기록하고, 지급 가정일이 지나면 현금으로 넣는다.
    오늘 이후 날짜의 이벤트는 무시한다. 세금과 환전 수수료는 반영하지 않는다(한계)."""
    from datetime import date as _d, timedelta
    p = ledger["positions"].get(ticker)
    done = {x["date"] for x in ledger["splits"] if x["ticker"] == ticker}
    if p:
        opened = p.get("opened", "0000-00-00")
        for day, ratio in sorted(splits.items()):
            if day <= today and day > opened and day not in done and D.num(ratio) and ratio > 0:
                p["shares"] *= ratio
                p["avg_cost_krw"] /= ratio
                ledger["splits"].append({"ticker": ticker, "date": day, "ratio": ratio})
    cur = ledger["positions"].get(ticker, {}).get("currency") or next((f.get("currency") for f in ledger["fills"] if f["ticker"] == ticker), None)
    seen = {x["ex_date"] for x in ledger["receivables"] + ledger["dividends"] if x["ticker"] == ticker}
    for day, per_share in sorted(dividends.items()):
        if day > today or day in seen or not (D.num(per_share) and per_share > 0):
            continue
        sh = _shares_at(ledger, ticker, day)
        if sh <= 1e-12:
            continue
        fx = 1.0 if (cur == "KRW" or ticker.endswith((".KS", ".KQ"))) else fx_by_date.get(day)
        if not fx:
            continue
        pay = (_d.fromisoformat(day) + timedelta(days=DIV_PAY_LAG_DAYS)).isoformat()
        ledger["receivables"].append({"ticker": ticker, "ex_date": day, "pay_date_assumed": pay, "amount_krw": per_share * sh * fx})


def settle_receivables(ledger, today):
    """지급 가정일이 지난 받을 돈을 현금으로 옮긴다."""
    keep = []
    for r in ledger["receivables"]:
        if r["pay_date_assumed"] <= today:
            ledger["cash_krw"] += r["amount_krw"]
            ledger["dividends"].append(dict(r, paid_date=today, pay_date_is_assumed=True))
        else:
            keep.append(r)
    ledger["receivables"] = keep
