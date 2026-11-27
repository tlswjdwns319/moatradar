"""공동투자 정량 심사 shadow. 증거 팩 숫자만으로 결정적으로 계산하고 주문 권한은 없다(authorizes_order 항상 False).
결측은 보간하지 않고 unknown으로 남긴다(0점 처리, 재정규화 통과 금지). coverage가 MIN_COVERAGE 미만이면 score는 None.
가중치와 구간은 실증 전 임시값이다(VERSION으로 고정)."""
VERSION = "screen-shadow-v1"
MIN_COVERAGE = 0.6
WEIGHTS = {"op_margin": 25, "fcf_conversion": 25, "leverage": 20, "fcf_consistency": 15, "price_position": 15}


def _clip(x):
    return max(0.0, min(100.0, x))


def _items(pack, kind):
    return [i for i in (pack or {}).get("items", []) if i.get("kind") == kind]


def _us_fin(pack):
    best = None
    for i in _items(pack, "financial"):
        d = i.get("data") or {}
        if d.get("capex") is not None and d.get("cfo") is not None and d.get("revenue") is not None and not d.get("mixed_periods"):
            if best is None or d.get("period_end", "") > best.get("period_end", ""):
                best = d
    return best


def _kr_years(pack):
    for i in _items(pack, "financial"):
        y = (i.get("data") or {}).get("years")
        if y:
            return y
    return None


def _scale(x, lo, hi):
    return _clip((x - lo) / (hi - lo) * 100)


def evaluate(pack):
    """pack: data/ai/evidence/<date>/<TICKER>.json 내용. 반환: 항목별 0에서 100 또는 None, 가중 점수와 coverage."""
    comp = {k: None for k in WEIGHTS}
    us, kr = _us_fin(pack), _kr_years(pack)
    if us:
        rev, op, cfo, cap, ni = us.get("revenue"), us.get("operating_income"), us.get("cfo"), us.get("capex"), us.get("net_income")
        if rev and op is not None:
            comp["op_margin"] = _scale(op / rev, 0.0, 0.25)
        if ni and ni > 0 and cfo is not None and cap is not None:
            comp["fcf_conversion"] = _scale((cfo - cap) / ni, 0.0, 1.2)
        if us.get("equity") and us.get("liabilities") is not None and us["equity"] > 0:
            comp["leverage"] = _scale(3.0 - us["liabilities"] / us["equity"], 0.0, 3.0)
    elif kr:
        ys = sorted(kr)
        last = kr[ys[-1]]
        if last.get("rev") and last.get("op") is not None:
            comp["op_margin"] = _scale(last["op"] / last["rev"], 0.0, 0.25)
        if last.get("cfo") is not None and last.get("capex") is not None and last.get("op"):
            comp["fcf_conversion"] = _scale((last["cfo"] - last["capex"]) / last["op"], 0.0, 1.2)
        if last.get("equity") and last.get("debt") is not None and last.get("cash") is not None and last["equity"] > 0:
            comp["leverage"] = _scale(2.0 - (last["debt"] - last["cash"]) / last["equity"], 0.0, 2.0)
        fcfs = [kr[y]["cfo"] - kr[y]["capex"] for y in ys if kr[y].get("cfo") is not None and kr[y].get("capex") is not None]
        if len(fcfs) >= 3:
            comp["fcf_consistency"] = _scale(sum(1 for f in fcfs if f > 0) / len(fcfs), 0.0, 1.0)
    for i in _items(pack, "market"):
        d = i.get("data") or {}
        if d.get("last_close") and d.get("high52") and d.get("low52") is not None and d["high52"] > d["low52"]:
            pos = (d["last_close"] - d["low52"]) / (d["high52"] - d["low52"])
            comp["price_position"] = _clip(100 - abs(pos - 0.3) / 0.7 * 100)      # 저점 근처는 좋지만 바닥 확인 전 칼날은 아니도록 하단 30퍼센트 부근이 최고점
            break
    known = {k: v for k, v in comp.items() if v is not None}
    cov = sum(WEIGHTS[k] for k in known) / sum(WEIGHTS.values())
    score = None
    if cov >= MIN_COVERAGE:
        score = round(sum(WEIGHTS[k] * v for k, v in known.items()) / sum(WEIGHTS[k] for k in known), 1)
    return {"version": VERSION, "mode": "shadow", "ticker": (pack or {}).get("ticker"), "components": {k: (round(v, 1) if v is not None else "unknown") for k, v in comp.items()},
            "coverage": round(cov, 3), "score": score, "authorizes_order": False}


def combined(quant, gpt_grade, claude_grade):
    """40/30/30 임시 배점. 등급 환산은 표시용 참고이고 기계 승인에 쓰지 않는다. 하나라도 없으면 None."""
    G = {"A+": 95, "A0": 90, "B+": 85, "B0": 78, "C+": 70, "C0": 60, "D": 40, "F": 0}
    if quant is None or gpt_grade not in G or claude_grade not in G:
        return {"score": None, "authorizes_order": False}
    s = 0.4 * quant + 0.3 * G[gpt_grade] + 0.3 * G[claude_grade]
    return {"score": round(s, 1), "reference_only": True, "authorizes_order": False}
