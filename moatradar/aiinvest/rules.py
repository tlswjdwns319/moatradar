"""승인된 분석에서 결정 파일을 만들고(매수 시점), 분석이 미리 적어둔 청산 규칙으로 매도 결정을 만든다(매도 시점).
LLM을 호출하지 않는다. 판단(종목, 비중, 청산 조건)은 각 AI가 분석 파일에 적고, 이 모듈은 그 판단을 기계적으로 옮기고 검사만 한다.
엔진의 target_weight 매수는 추가 매수라서, 진입 결정은 분석 하나당 한 번만(결정 id 고정) 만든다. 리밸런싱은 아직 없다."""
from datetime import timedelta

from . import analysis as A
from . import decision as D
from . import evidence as E
from . import learning as L

RULE_TYPES = ("price_below", "loss_from_cost_pct", "horizon_expired")
LIFETIME = timedelta(days=3)
MIN_WEIGHT = 0.005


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


def entry_decisions(a, now, known, lessons=None, existing_ids=()):
    """승인된 분석 -> 매수 결정 목록. 반환 (decisions, errors). 분석이 승인 상태가 아니거나 해시가 안 맞거나 증거가 없으면 하나도 만들지 않는다."""
    errs = A.validate_analysis(a)
    if a.get("status") != "approved_for_decision":
        errs.append("approved_for_decision 상태가 아니면 결정을 만들지 않는다")
    if a.get("hash") != A.lock_hash(a):
        errs.append("해시 잠금 불일치(잠금 후 수정 의심)")
    errs += L.consult_errors(a, lessons or [])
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
        e = D.validate_decision(d, now)
        if e:
            return [], [f"{ticker}: {x}" for x in e]
        if d["decision_id"] in existing_ids:
            continue                                   # 이미 낸 결정은 다시 만들지 않는다(만료 시각이 달라 같은 id의 해시가 변하면 변조로 거부됨)
        out.append(d)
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
    if pol["mode"] == "hold_cash":
        return [], []
    if not pos.get(core["ticker"]) or pos[core["ticker"]]["shares"] <= 0:
        return [], ["코어 미보유(첫 진입 전)"]
    if any(p["shares"] > 0 and t not in value_krw for t, p in pos.items()):
        return [], ["평가액 없는 보유 종목 있음"]
    equity = ledger["cash_krw"] + sum(r["amount_krw"] for r in ledger.get("receivables", [])) + sum(value_krw.get(t, 0) for t, p in pos.items() if p["shares"] > 0)
    sold = {f["ticker"] for f in ledger["fills"] if f["side"] == "sell"}
    sats = a.get("satellite", [])
    pending = sum(s["weight"] for s in sats if s["ticker"] not in sold and not (pos.get(s["ticker"]) and pos[s["ticker"]]["shares"] > 0))   # 아직 안 산 위성 몫은 진입용으로 남겨둔다
    plan_cash = max(0.0, 1 - core["weight"] - sum(s["weight"] for s in sats) + pending) * equity               # 처음부터 계획한 현금 비중 + 진입 대기분
    excess = ledger["cash_krw"] - plan_cash - committed_weight * equity - SWEEP_CUSHION * equity
    if equity <= 0 or excess < max(SWEEP_MIN_FRAC * equity, SWEEP_MIN_KRW):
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
