"""승인된 분석에서 결정 파일을 만들고(매수 시점), 분석이 미리 적어둔 청산 규칙으로 매도 결정을 만든다(매도 시점).
LLM을 호출하지 않는다. 판단(종목, 비중, 청산 조건)은 각 AI가 분석 파일에 적고, 이 모듈은 그 판단을 기계적으로 옮기고 검사만 한다.
엔진의 target_weight 매수는 추가 매수라서, 진입 결정은 분석 하나당 한 번만(결정 id 고정) 만든다. 리밸런싱은 아직 없다."""
import json
from datetime import timedelta

from . import analysis as A
from . import decision as D
from . import evidence as E
from . import learning as L
from . import preflight as PF

RULE_TYPES = ("price_below", "loss_from_cost_pct", "horizon_expired", "price_above", "gain_from_cost_pct")     # price_above와 gain_from_cost_pct는 익절(목표가, 평단 대비 이익률)
LIFETIME = timedelta(days=3)
MIN_WEIGHT = 0.005
ENTRY_DAILY_FRAC = 0.03        # 분할 진입: 하루에 새로 사는 총량 상한(시드 대비, 코어와 위성 합계). 목표 비중은 도달할 모양이지 첫날 비중이 아니다.
ENTRY_MIN_KRW = 1000.0         # 엔진이 현금 부족으로 거부하는 하한과 같은 크기 미만의 분할 주문은 만들지 않는다
SWEEP_DAILY_FRAC = 0.05        # 재투자도 하루 상한(자산 대비). 큰 여분 현금은 며칠에 나눠 들어간다


def infer_market(ticker):
    return ("KR", "KRW") if str(ticker).upper().endswith((".KS", ".KQ")) else ("US", "USD")


def _slug(s):
    return "".join(c if c.isalnum() else "-" for c in str(s).lower()).strip("-")


def validate_kill_rules(rules):
    err = []
    if not isinstance(rules, list) or not rules:
        return ["kill_rules는 비어 있지 않은 목록"]
    for n, r in enumerate(rules):
        if not isinstance(r, dict) or r.get("type") not in RULE_TYPES:
            err.append(f"규칙 {n}: type 오류({RULE_TYPES})")
            continue
        if not (D.num(r.get("value")) and r["value"] > 0):
            err.append(f"규칙 {n}: 양수 value 필요")
        if r["type"] == "loss_from_cost_pct" and r.get("value", 0) >= 100:
            err.append(f"규칙 {n}: 손실 퍼센트는 100 미만")
    return err


def _base_decision(a, ticker, action, suffix, now, rationale, src):
    market, cur = infer_market(ticker)
    return {"decision_id": f"{a['account_id']}-{_slug(a['analysis_id'])}-{_slug(ticker)}-{suffix}"[:64], "account_id": a["account_id"], "author": a["author"],
            "model_id": a["model_id"], "strategy_version": a["analysis_id"], "ticker": ticker, "market": market, "currency": cur, "action": action,
            "order_type": "next_open", "observed_at": now.isoformat(), "expires_at": (now + LIFETIME).isoformat(), "rationale": rationale,
            "source_ids": sorted(set(src)), "state": "proposed", "thesis_id": a["analysis_id"]}


def entry_decisions(a, now, known, lessons=None, existing_ids=(), tactical_cap=None):
    """승인된 분석 -> 매수 결정 목록. 반환 (decisions, errors). 분석이 승인 상태가 아니거나 해시가 안 맞거나 증거가 없으면 하나도 만들지 않는다."""
    errs = A.validate_analysis(a)
    if a.get("status") != "approved_for_decision":
        errs.append("approved_for_decision 상태가 아니면 결정을 만들지 않는다")
    if a.get("hash") != A.lock_hash(a):
        errs.append("해시 잠금 불일치(잠금 후 수정 의심)")
    errs += L.consult_errors(a, lessons or [])
    for sat in a.get("satellite", []):                                  # 교차검증이 필수가 아니므로 기계가 장중 시세를 확정 종가로 쓴 근거를 막는다
        for e in sat.get("evidence", []):
            if PF.intraday_market(known.get(e.get("source_id"))):
                errs.append(f"{sat.get('ticker')}: {e.get('source_id')}는 장중에 수집한 시세라 확정 종가 근거로 못 씀(마감 후 수집분으로 교체)")
    tw = (a.get("sleeves") or {}).get("tactical_weight")
    if tactical_cap is not None and isinstance(tw, (int, float)) and tw > tactical_cap + 1e-9:
        errs.append(f"전술 칸 {tw}가 적중률 연동 천장 {tactical_cap}를 넘음(가설 채점이 쌓여야 천장이 올라간다)")
    src = [e["source_id"] for s in a.get("satellite", []) for e in s.get("evidence", [])]
    miss = E.missing_sources(src, known)
    if miss:
        errs.append(f"증거 팩에 없는 source_id: {miss[:5]}")
    for n, s in enumerate(a.get("satellite", [])):
        errs += [f"위성 {n}: {e}" for e in validate_kill_rules(s.get("kill_rules"))]
        if not E.has_primary_evidence([e["source_id"] for e in s.get("evidence", [])], known):
            errs.append(f"위성 {n}: 뉴스 제목만으로는 근거가 안 됨(시세, 재무, 공시 중 하나 이상 필요)")
    if errs:
        return [], errs
    out = []
    core = a["core"]
    items = [(core["ticker"], core["weight"], "core", [])] + [(s["ticker"], s["weight"], "sat", [e["source_id"] for e in s["evidence"]]) for s in a["satellite"]]
    for ticker, w, role, ids in items:
        if w < MIN_WEIGHT:
            continue
        d = _base_decision(a, ticker, "buy", "buy", now, f"{a['analysis_id']} {role} 진입", ids)
        d["target_weight"] = w
        lp = next((s.get("entry_limit_price") for s in a["satellite"] if s["ticker"] == ticker), None) if role == "sat" else None
        if lp:                                         # 분석이 정한 진입 가격(지정가): 이 가격 이하로 내려와야 산다. 장중 실행기가 보고, 일일 실행도 개장 시가로 확인한다
            d["order_type"], d["limit_price"] = "limit", lp
        e = D.validate_decision(d, now)
        if e:
            return [], [f"{ticker}: {x}" for x in e]
        if d["decision_id"] in existing_ids:
            continue                                   # 이미 낸 결정은 다시 만들지 않는다(만료 시각이 달라 같은 id의 해시가 변하면 변조로 거부됨)
        out.append(d)
    return out, []


def entry_bought(ledger):
    """진입 목적으로 지금까지 산 금액(원). 재투자(sweep) 체결은 뺀다. 체결 기록 없이 장부에 포지션만 있으면 그 원가를 하한으로 본다."""
    out = {}
    for f in ledger.get("fills", []):
        if f.get("side") == "buy" and "-sweep-" not in str(f.get("decision_id", "")):
            out[f["ticker"]] = out.get(f["ticker"], 0.0) + f.get("amount_krw", 0.0)
    for t, p in ledger.get("positions", {}).items():
        if p["shares"] > 0:
            out[t] = max(out.get(t, 0.0), p["shares"] * p["avg_cost_krw"])
    return out


def entry_remaining(a, ledger):
    """승인된 분석의 목표 금액(비중 x 시드) 중 아직 못 산 몫. 이미 판 종목(청산 규칙으로 나간 위성)은 다시 사지 않는다."""
    seed = ledger["seed_krw"]
    sold = {f["ticker"] for f in ledger.get("fills", []) if f.get("side") == "sell"}
    bought = entry_bought(ledger)
    items = [(a["core"]["ticker"], a["core"]["weight"])] + [(s["ticker"], s["weight"]) for s in a.get("satellite", [])]
    return {t: max(0.0, w * seed - bought.get(t, 0.0)) for t, w in items if w >= MIN_WEIGHT and t not in sold}


def stage_entries(plan, ledger, now, outstanding=None, blocked=(), existing_ids=(), tilt=None):
    """entry_decisions가 만든 목표 전량 결정(plan)을 오늘 사도 되는 만큼의 분할 주문(target_amount, 원)으로 바꾼다. 반환 (결정 목록, 오류 목록).
    하루 총량 = 시드 x ENTRY_DAILY_FRAC - 오늘 이미 체결된 진입 매수 - 아직 체결 안 된 살아 있는 분할 주문. 남은 목표 금액에 비례해 나눠서 모든 종목이 같은 속도로 목표에 다가간다.
    휴장이나 거부로 못 산 날은 다음 날 총량 안에서 다시 계산하므로 몰아서 사지 않는다. 이미 판 종목, 청산 중인 종목(blocked)은 만들지 않는다.
    tilt: 활성 학습 버전이 낸 종목별 배분 배수(0.7~1.3, strategy.tilt). 남은 목표에 곱해 배분만 기울이고 하루 총량과 종목별 남은 목표 상한은 그대로다. 없으면 기존 동작."""
    outstanding = outstanding or {}
    tilt = tilt or {}
    seed = ledger["seed_krw"]
    today = now.strftime("%Y-%m-%d")
    filled_today = sum(f.get("amount_krw", 0.0) for f in ledger.get("fills", [])
                       if f.get("side") == "buy" and str(f.get("recorded_at", ""))[:10] == today and "-sweep-" not in str(f.get("decision_id", "")))
    budget = ENTRY_DAILY_FRAC * seed - filled_today - sum(outstanding.values())
    if budget < ENTRY_MIN_KRW:
        return [], []
    sold = {f["ticker"] for f in ledger.get("fills", []) if f.get("side") == "sell"}
    bought = entry_bought(ledger)
    rem = {}
    for d in plan:
        t = d["ticker"]
        if t in sold or t in blocked or d.get("target_weight") is None:
            continue
        r = d["target_weight"] * seed - bought.get(t, 0.0) - outstanding.get(t, 0.0)
        if r >= ENTRY_MIN_KRW:
            rem[t] = r
    wts = {t: r * min(1.3, max(0.7, tilt.get(t, 1.0))) for t, r in rem.items()}
    total = sum(wts.values())
    out = []
    for d in plan:
        t = d["ticker"]
        if t not in rem:
            continue
        amt = float(int(min(rem[t], budget * wts[t] / total)))
        if amt < ENTRY_MIN_KRW:
            continue
        nd = {k: v for k, v in d.items() if k != "target_weight"}
        stem = d["decision_id"][:55]
        nd["decision_id"] = f"{stem}-{now.strftime('%Y%m%d')}"
        nd["target_amount"] = amt
        nd["rationale"] = f"{d['rationale']} 분할 진입 {today}: 목표 {int(d['target_weight'] * seed)}원 중 남은 {int(rem[t])}원에서 오늘 {int(amt)}원"
        if nd["decision_id"] in existing_ids:
            continue
        e = D.validate_decision(nd, now)
        if e:
            return [], [f"{t}: {x}" for x in e]
        out.append(nd)
    return out, []


def triggered_exits(a, ledger, last_close, value_krw, today):
    """보유 중인 위성이 분석의 청산 규칙에 걸렸는지. last_close: {ticker: 현지통화 최신 종가}, value_krw: {ticker: 원화 평가액}, today: YYYY-MM-DD.
    반환: [(ticker, rule, 사유)]. 시세가 없으면 가격 규칙은 판단하지 않고 사유에 남긴다(조용히 통과시키지 않는다)."""
    from datetime import date
    out = []
    for s in a.get("satellite", []):
        pos = ledger["positions"].get(s["ticker"])
        if not pos or pos["shares"] <= 0:
            continue
        for r in s.get("kill_rules", []):
            t, v = r["type"], r["value"]
            if t == "price_below":
                px = last_close.get(s["ticker"])
                if px is None:
                    out.append((s["ticker"], r, "시세 없음, 가격 규칙 판단 불가"))
                elif px < v:
                    out.append((s["ticker"], r, f"종가 {px} < {v}"))
            elif t == "loss_from_cost_pct":
                mark = value_krw.get(s["ticker"])
                cost = pos["shares"] * pos["avg_cost_krw"]
                if mark is None:
                    out.append((s["ticker"], r, "평가액 없음, 손실 규칙 판단 불가"))
                elif cost > 0 and (1 - mark / cost) * 100 >= v:
                    out.append((s["ticker"], r, f"평단 대비 손실 {round((1 - mark / cost) * 100, 1)}% >= {v}%"))
            elif t == "price_above":
                px = last_close.get(s["ticker"])
                if px is None:
                    out.append((s["ticker"], r, "시세 없음, 가격 규칙 판단 불가"))
                elif px >= v:
                    out.append((s["ticker"], r, f"가격 {px} >= 목표 {v}"))
            elif t == "gain_from_cost_pct":
                mark = value_krw.get(s["ticker"])
                cost = pos["shares"] * pos["avg_cost_krw"]
                if mark is None:
                    out.append((s["ticker"], r, "평가액 없음, 이익 규칙 판단 불가"))
                elif cost > 0 and (mark / cost - 1) * 100 >= v:
                    out.append((s["ticker"], r, f"평단 대비 이익 {round((mark / cost - 1) * 100, 1)}% >= {v}%"))
            elif t == "horizon_expired":
                held = (date.fromisoformat(today) - date.fromisoformat(pos["opened"])).days
                if held >= v:
                    out.append((s["ticker"], r, f"보유 {held}일 >= {v}일"))
    return out


def exit_decisions(a, hits, now, existing_ids=()):
    """청산 규칙에 걸린 종목 -> 전량 매도 결정. 판단 불가 사유(시세 없음)는 매도 결정을 만들지 않는다."""
    out, seen = [], set()
    for ticker, rule, why in hits:
        if "판단 불가" in why or ticker in seen:
            continue
        seen.add(ticker)
        d = _base_decision(a, ticker, "sell", f"exit-{rule['type'][:12]}", now, f"청산 규칙 {rule['type']}: {why}", [])
        d["order_type"] = "now"                       # 장중 실행기가 있으면 지금 시세로, 없으면 다음 개장 시가로 체결
        if any(x.startswith(d["decision_id"].rsplit("-exit-", 1)[0] + "-exit-") for x in existing_ids):
            continue                                   # 이 종목의 청산 결정이 이미 나갔으면(어느 규칙이든) 다시 내지 않는다
        out.append(d)
    return out


SWEEP_MIN_FRAC = 0.01          # 자산의 1퍼센트 미만 잔돈은 재투자하지 않는다(수수료 낭비)
SWEEP_MIN_KRW = 100000
SWEEP_CUSHION = 0.005          # 수수료와 슬리피지 여유


def sweep_decisions(a, ledger, value_krw, now, existing_ids=(), exclude=(), committed_weight=0.0):
    """배당, 매도 대금, 청산 수익으로 생긴 여분 현금의 재투자 결정들. 어디에 쓸지는 분석의 reinvest 정책(AI가 정함)을 따른다: 기본은 코어, hold_cash는 현금 유지, split은 비율 분할.
    계획한 현금 비중, 진입 대기 중인 위성 몫, 아직 체결 안 된 재투자 주문(committed_weight), 수수료 여유는 건드리지 않고 잔돈은 무시한다. exclude 종목(대기 중인 매수나 청산 주문이 있는 종목)에는 만들지 않는다. 코어를 아직 안 샀거나 보유 종목 평가액을 모르면 만들지 않는다. 종목당 하루 한 건. 반환 (결정 목록, 사유 목록)."""
    if A.validate_analysis(a) or a.get("status") != "approved_for_decision" or a.get("hash") != A.lock_hash(a):
        return [], ["분석 검증 실패"]
    core = a["core"]
    pos = ledger["positions"]
    pol = a.get("reinvest") or {"mode": "core"}
    if pol["mode"] in ("hold_cash", "discretionary"):
        return [], []
    if not pos.get(core["ticker"]) or pos[core["ticker"]]["shares"] <= 0:
        return [], ["코어 미보유(첫 진입 전)"]
    if any(p["shares"] > 0 and t not in value_krw for t, p in pos.items()):
        return [], ["평가액 없는 보유 종목 있음"]
    equity = ledger["cash_krw"] + sum(r["amount_krw"] for r in ledger.get("receivables", [])) + sum(value_krw.get(t, 0) for t, p in pos.items() if p["shares"] > 0)
    sats = a.get("satellite", [])
    pending = sum(entry_remaining(a, ledger).values())                                                          # 분할 진입으로 아직 못 산 코어와 위성 몫은 진입용으로 남겨둔다(재투자가 새치기하지 않게)
    plan_cash = max(0.0, 1 - core["weight"] - sum(s["weight"] for s in sats)) * equity + pending                # 처음부터 계획한 현금 비중 + 진입 대기분
    excess = ledger["cash_krw"] - plan_cash - committed_weight * equity - SWEEP_CUSHION * equity
    if equity <= 0 or excess < max(SWEEP_MIN_FRAC * equity, SWEEP_MIN_KRW):
        return [], []
    excess = min(excess, max(0.0, SWEEP_DAILY_FRAC - committed_weight) * equity)                               # 하루 재투자 총량 상한: 큰 여분은 며칠에 나눠 들어간다
    if excess < SWEEP_MIN_KRW:
        return [], []
    targets = pol["targets"] if pol["mode"] == "split" else [{"ticker": core["ticker"], "share": 1.0}]
    out = []
    for t in targets:
        held = pos.get(t["ticker"])
        if t["ticker"] in exclude:
            continue
        if t["ticker"] != core["ticker"] and not (held and held["shares"] > 0):
            continue                                   # 위성은 이미 보유 중일 때만 추가 매수(새 진입은 분석 승인 절차로만)
        w = int(excess * t["share"] / equity * 10000) / 10000
        if t["ticker"] in A.BENCH:                      # 비교 기준 ETF(VOO, VT) 합계가 자산의 20퍼센트 미만을 유지하게 상한을 건다
            held_bench = sum(value_krw.get(b, 0) for b in A.BENCH if (pos.get(b) or {}).get("shares", 0) > 0) / equity
            w = min(w, int(max(0.0, A.BENCH_CAP - 0.005 - held_bench) * 10000) / 10000)
        if w * equity < SWEEP_MIN_KRW:
            continue
        d = _base_decision(a, t["ticker"], "buy", "sweep-" + now.strftime("%Y%m%d"), now, f"{a['analysis_id']} 여분 현금 재투자(정책 {pol['mode']})", [])
        d["target_weight"] = w
        if d["decision_id"] in existing_ids:
            continue
        e = D.validate_decision(d, now)
        if e:
            return [], e
        out.append(d)
    return out, []


ORDER_FIELDS = ("order_id", "account_id", "author", "ticker", "action", "rationale", "created_at", "hash")


def order_hash(o):
    import hashlib
    body = {k: v for k, v in o.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def discretionary_decisions(acct, orders, ledger, known, now, existing_ids=()):
    """AI가 분석 규칙과 별개로 직접 내는 매수, 매도 판단(2026-11-27 사용자 지시: 팔고 싶으면 팔고 사고 싶으면 산다).
    ai/orders/<계좌>/*.json 한 건 = 결정 한 건. 형식과 증거만 검증하고 판단 자체는 AI의 몫이다. 한도, 등급 게이트, 체결 규칙은 일반 결정과 같다.
    반환 (결정 목록, 오류 목록). 오류가 있는 주문은 결정을 만들지 않고 이유를 남긴다."""
    out, errs = [], []
    for o in orders:
        oid = o.get("order_id") if isinstance(o, dict) else None
        e = []
        if not isinstance(o, dict) or any(o.get(k) in (None, "") for k in ORDER_FIELDS):
            errs.append(f"{oid}: 필수 필드 없음"); continue
        if o["account_id"] != acct or o["author"] != acct:
            e.append("자기 계좌의 주문만 낼 수 있음")
        if o["action"] not in ("buy", "sell"):
            e.append("action은 buy 또는 sell")
        if len(str(o["rationale"]).strip()) < 40:
            e.append("rationale은 40자 이상(왜 지금 이 판단인지)")
        if o.get("hash") != order_hash(o):
            e.append("해시 불일치")
        market, cur = infer_market(o["ticker"])
        d_id = f"{acct}-ord-{_slug(o['order_id'])}"[:64]
        if d_id in existing_ids:
            continue
        if o["action"] == "sell":
            pos = ledger.get("positions", {}).get(o["ticker"])
            if not pos or pos.get("shares", 0) <= 0:
                e.append("보유하지 않은 종목은 팔 수 없음")
            fr = o.get("sell_fraction", 1.0)
            if not (isinstance(fr, (int, float)) and 0 < fr <= 1):
                e.append("sell_fraction은 0 초과 1 이하")
        else:
            w = o.get("target_weight")
            if not (isinstance(w, (int, float)) and 0 < w <= 0.1):
                e.append("buy는 target_weight 0 초과 0.1 이하")
            src = o.get("source_ids") or []
            if not src or any(s not in known for s in src):
                e.append("buy는 증거 팩에 있는 source_ids 필요")
        order_type = o.get("order_type", "now")
        limit_price = o.get("limit_price")
        if order_type not in ("now", "limit"):
            e.append("재량 주문 order_type은 now 또는 limit")
        if order_type == "limit" and not (D.num(limit_price) and limit_price > 0):
            e.append("지정가 주문에는 유한한 양수 limit_price 필요")
        if order_type == "now" and limit_price is not None:
            e.append("시장가 주문에 limit_price 지정 불가")
        if e:
            errs.append(f"{oid}: " + "; ".join(e)); continue
        d = {"decision_id": d_id, "account_id": acct, "author": acct, "model_id": o.get("model_id", "claude-sonnet-5-5" if acct == "claude" else "gpt-session-model-unverified"),
             "strategy_version": f"{acct}-discretionary", "ticker": o["ticker"], "market": market, "currency": cur, "action": o["action"], "order_type": order_type,
             "observed_at": now.isoformat(), "expires_at": (now + LIFETIME).isoformat(), "rationale": o["rationale"].strip(),
             "source_ids": sorted(set(o.get("source_ids") or [])), "state": "proposed", "thesis_id": f"{acct}-discretionary", "source_order_hash": o["hash"]}
        if order_type == "limit":
            d["limit_price"] = limit_price
        if o["action"] == "sell":
            if o.get("sell_fraction", 1.0) < 1.0:
                d["sell_fraction"] = o["sell_fraction"]
        else:
            d["target_weight"] = o["target_weight"]
        validation = D.validate_decision(d, now)
        if validation:
            errs.append(f"{oid}: " + "; ".join(validation))
            continue
        out.append(d)
    return out, errs
